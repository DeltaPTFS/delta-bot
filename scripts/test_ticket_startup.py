"""Exercise ticket commands and the ready-to-announcement path without Discord I/O."""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))

import discord
from discord import app_commands
import main
import deployment_update_guard
import runtime_ticket_controls
import sitecustomize


async def history(messages=(), failure=None):
    if failure is not None:
        raise failure
    for message in messages:
        yield message


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing permissions")


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = main.DeltaBot()
        self.bot._connection.user = SimpleNamespace(id=123)
        main.register_commands(self.bot.tree)
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = 456
        self.channel.name = "general-support-example"
        self.channel.mention = "<#456>"
        self.channel.category_id = main.TICKET_CATEGORY_ID
        self.channel.guild = MagicMock(spec=discord.Guild)
        self.channel.guild.id = main.GUILD_ID
        self.channel.topic = f"{main.DM_TICKET_OWNER_MARKER} 789\n{main.DM_TICKET_CATEGORY_MARKER} general_inquiries"
        self.channel.guild.fetch_channel = AsyncMock(return_value=self.channel)
        self.channel.edit = AsyncMock(side_effect=self.edit_topic)
        self.channel.send = AsyncMock(return_value=SimpleNamespace(id=1000))
        self.channel.history.side_effect = lambda **kwargs: history()
        self.member = MagicMock(spec=discord.Member)
        self.member.id = 321
        self.member.mention = "<@321>"
        self.member.roles = [SimpleNamespace(id=main.STAFF_ROLE_ID)]
        self.interaction = MagicMock(spec=discord.Interaction)
        self.interaction.user = self.member
        self.interaction.channel = self.channel
        self.interaction.guild = self.channel.guild
        self.interaction.guild_id = main.GUILD_ID
        self.interaction.client = self.bot
        self.interaction.response.is_done.return_value = False
        self.interaction.response.defer = AsyncMock(side_effect=self.defer)
        self.interaction.response.send_modal = AsyncMock()
        self.interaction.response.send_message = AsyncMock()
        self.interaction.followup.send = AsyncMock()
        self.bot._send_server_log = AsyncMock()
        sitecustomize.CLAIM_LOCKS.clear()

    async def asyncTearDown(self):
        await self.bot.close()

    async def defer(self, **kwargs):
        self.interaction.response.is_done.return_value = True

    async def edit_topic(self, *, topic, reason):
        self.channel.topic = topic
        return self.channel

    async def test_ticket_create_audit_is_suppressed_without_skipping_security(self):
        self.bot.raid_guard.on_audit = AsyncMock()
        entry = SimpleNamespace(
            guild=self.channel.guild,
            action=discord.AuditLogAction.channel_create,
            user=self.bot.user, user_id=self.bot.user.id,
            target=SimpleNamespace(id=456),
            reason="DM HelpDesk ticket opened by example (789)",
            after=SimpleNamespace(),
        )
        await self.bot.on_audit_log_entry_create(entry)
        self.bot.raid_guard.on_audit.assert_awaited_once_with(entry)
        self.bot._send_server_log.assert_not_awaited()

    async def test_ticket_create_audit_reads_topic_even_without_reason(self):
        self.bot.raid_guard.on_audit = AsyncMock()
        entry = SimpleNamespace(
            guild=self.channel.guild,
            action=discord.AuditLogAction.channel_create,
            user=None, user_id=self.bot.user.id,
            target=SimpleNamespace(id=456),
            reason=None,
            after=SimpleNamespace(topic=self.channel.topic),
        )
        await self.bot.on_audit_log_entry_create(entry)
        self.bot._send_server_log.assert_not_awaited()

    async def test_regular_channel_creation_still_logged(self):
        self.bot.raid_guard.on_audit = AsyncMock()
        for actor_id in (self.bot.user.id, 321):
            entry = SimpleNamespace(
                guild=self.channel.guild,
                action=discord.AuditLogAction.channel_create,
                user=SimpleNamespace(id=actor_id), user_id=actor_id,
                target=SimpleNamespace(id=456, topic="Ordinary channel"),
                reason="Created a channel", id=42,
                before=[], after=[],
            )
            await self.bot.on_audit_log_entry_create(entry)
        self.assertEqual(self.bot._send_server_log.await_count, 2)
        self.assertEqual(self.bot._send_server_log.call_args.args[0], "Audit — Channel Create")

    async def test_customer_dm_typing_relays_only_to_matching_ticket(self):
        guild = self.channel.guild
        category = MagicMock(spec=discord.CategoryChannel)
        unrelated = MagicMock(spec=discord.TextChannel)
        unrelated.topic = f"{main.DM_TICKET_OWNER_MARKER} 555"
        unrelated.typing = AsyncMock()
        category.channels = [unrelated, self.channel]
        guild.get_channel.return_value = category
        self.bot.get_guild = MagicMock(return_value=guild)
        self.channel.permissions_for.return_value.view_channel = False
        self.channel.typing = AsyncMock()
        payload = SimpleNamespace(guild_id=None, user_id=789, user=None)

        await self.bot.on_raw_typing(payload)
        await self.bot.on_raw_typing(payload)
        self.channel.typing.assert_awaited_once()
        unrelated.typing.assert_not_awaited()
        self.channel.send.assert_not_awaited()

        # A subsequent real event can refresh the native indicator.
        self.bot._ticket_typing_cooldown.clear()
        await self.bot.on_raw_typing(payload)
        self.assertEqual(self.channel.typing.await_count, 2)

    async def test_typing_ignores_guild_events_bots_missing_tickets_and_restrictions(self):
        guild = self.channel.guild
        category = MagicMock(spec=discord.CategoryChannel)
        category.channels = [self.channel]
        guild.get_channel.return_value = category
        self.bot.get_guild = MagicMock(return_value=guild)
        self.channel.permissions_for.return_value.view_channel = False
        self.channel.typing = AsyncMock()

        for payload in (
            SimpleNamespace(guild_id=main.GUILD_ID, user_id=789, user=None),
            SimpleNamespace(guild_id=None, user_id=self.bot.user.id, user=None),
            SimpleNamespace(guild_id=None, user_id=789, user=SimpleNamespace(bot=True)),
            SimpleNamespace(guild_id=None, user_id=555, user=None),
        ):
            await self.bot.on_raw_typing(payload)
        self.bot.ticket_restrictions[789] = ("blocked", None)
        await self.bot.on_raw_typing(SimpleNamespace(guild_id=None, user_id=789, user=None))
        self.channel.typing.assert_not_awaited()

    async def test_typing_does_not_relay_to_closing_or_public_ticket(self):
        guild = self.channel.guild
        category = MagicMock(spec=discord.CategoryChannel)
        category.channels = [self.channel]
        guild.get_channel.return_value = category
        self.bot.get_guild = MagicMock(return_value=guild)
        self.channel.typing = AsyncMock()
        payload = SimpleNamespace(guild_id=None, user_id=789, user=None)
        self.bot._active_ticket_closes.add(self.channel.id)
        await self.bot.on_raw_typing(payload)
        self.bot._active_ticket_closes.clear()
        self.channel.permissions_for.return_value.view_channel = True
        await self.bot.on_raw_typing(payload)
        self.channel.typing.assert_not_awaited()

    async def test_setup_syncs_all_commands_only_to_authorized_guild(self):
        synced = []

        async def remote_sync(tree, *, guild=None):
            names = {command.name for command in tree.get_commands(guild=guild)}
            synced.append((getattr(guild, "id", None), names))
            return tree.get_commands(guild=guild)

        with patch.object(app_commands.CommandTree, "sync", remote_sync):
            await self.bot.setup_hook()
        self.assertEqual(synced[0], (None, set()))
        self.assertEqual(synced[1], (main.GUILD_ID, {
            "ad", "panel", "version", "reply", "format", "ticket",
            "claim", "unclaim", "close", "ping", "message", "msg",
        }))
        self.assertEqual(self.bot.tree.get_commands(), [])
        admin = self.bot.tree.get_command("ticket", guild=discord.Object(id=main.GUILD_ID)).get_command("admin")
        choices = next(parameter.choices for parameter in admin.parameters if parameter.name == "command")
        self.assertTrue({"ban_support", "unban_support"}.issubset({choice.value for choice in choices}))

    async def test_ad_posts_plain_text_without_embeds(self):
        await self.bot.tree.get_command("ad").callback(self.interaction)
        self.channel.send.assert_awaited_once()
        sent = self.channel.send.call_args
        self.assertEqual(sent.args, (main.DELTA_AD_MESSAGE,))
        self.assertNotIn("embed", sent.kwargs)
        self.assertNotIn("embeds", sent.kwargs)
        self.assertTrue(sent.kwargs["suppress_embeds"])
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True)

    async def test_customer_dm_reply_has_no_redundant_delta_support_author(self):
        embed = main.anonymous_support_reply_embed("We received your message.")
        self.assertIsNone(getattr(embed.author, "name", None))
        self.assertIn("Delta Support Reply", embed.description)
        self.assertIn("We received your message.", embed.description)
        self.assertEqual(embed.footer.text, main.FOOTER_TEXT)

    async def test_relayed_customer_message_gets_checkmark_reaction(self):
        message = MagicMock(spec=discord.Message)
        message.id = 987654
        message.content = "Can you help with my ticket?"
        message.attachments = []
        message.created_at = main.datetime.now().astimezone()
        message.author.id = 789
        message.author.display_avatar.url = "https://cdn.discordapp.com/embed/avatars/0.png"
        message.add_reaction = AsyncMock()

        delivered = await main.relay_customer_message(message, self.channel)

        self.assertTrue(delivered)
        self.channel.send.assert_awaited_once()
        self.assertIn(message.content, self.channel.send.call_args.kwargs["embed"].description)
        message.add_reaction.assert_awaited_once_with(main.CHECKMARK_EMOJI)

    async def test_reaction_failure_does_not_duplicate_delivered_dm(self):
        message = MagicMock(spec=discord.Message)
        message.id = 987655
        message.content = "Another question"
        message.attachments = []
        message.created_at = main.datetime.now().astimezone()
        message.author.id = 789
        message.author.display_avatar.url = "https://cdn.discordapp.com/embed/avatars/0.png"
        message.add_reaction = AsyncMock(side_effect=forbidden())

        delivered = await main.relay_customer_message(message, self.channel)

        self.assertTrue(delivered)
        self.channel.send.assert_awaited_once()
        message.add_reaction.assert_awaited_once_with(main.CHECKMARK_EMOJI)

    async def test_ticket_channel_messages_do_not_get_checkmark_reactions(self):
        # Only a customer's original DM should be acknowledged. Staff messages
        # within the ticket channel remain untouched.
        ticket_message = MagicMock(spec=discord.Message)
        ticket_message.author.bot = False
        ticket_message.channel = self.channel
        ticket_message.guild = self.channel.guild
        ticket_message.add_reaction = AsyncMock()
        self.bot._moderate_lounge_message = AsyncMock(return_value=False)

        await self.bot.on_message(ticket_message)

        ticket_message.add_reaction.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_release_notes_specify_dm_only_reactions(self):
        update = main.build_release_update_message()
        self.assertIn("Delta HelpDesk — Update", update)
        self.assertIn("CheckMark", update)
        self.assertIn("original DM", update)
        self.assertIn("do **not** receive automatic checkmark reactions", update)
        self.assertIn("Delta Support Reply", update)

    async def test_ticket_closure_archive_resolves_server_logs_by_name(self):
        log_channel = MagicMock(spec=discord.TextChannel)
        log_channel.name = "server-logs"
        log_channel.id = 555123
        self.channel.guild.text_channels = [log_channel]
        with patch.object(main, "SERVER_LOG_CHANNEL_ID", 0):
            target = await main._resolve_ticket_close_logs(self.channel.guild)
        self.assertIs(target, log_channel)

    async def test_ticket_close_report_includes_reason_rating_and_transcript(self):
        log_channel = MagicMock(spec=discord.TextChannel)
        log_channel.name = "server-logs"
        log_channel.id = 555123
        log_channel.send = AsyncMock(return_value=SimpleNamespace(id=1234))
        self.channel.guild.text_channels = [log_channel]
        self.channel.guild.get_member.return_value = SimpleNamespace(mention="<@789>")
        self.channel.history.side_effect = lambda **kwargs: history()
        record = {}
        with patch.object(main, "SERVER_LOG_CHANNEL_ID", 0):
            archive = await main._archive_ticket(
                self.channel, self.member, "Issue resolved after assistance", 4, record
            )
        self.assertEqual(archive.id, 1234)
        log_channel.send.assert_awaited_once()
        sent = log_channel.send.call_args.kwargs
        self.assertIn("Ticket Closed", sent["embed"].title)
        self.assertIn("Issue resolved after assistance", sent["embed"].description)
        self.assertIn("**Rating:**", sent["embed"].description)
        self.assertIn("4 / 5", sent["embed"].description)
        self.assertIn("transcript-", sent["file"].filename)
        transcript = sent["file"].fp.getvalue().decode("utf-8")
        self.assertIn("CLOSE REASON : Issue resolved after assistance", transcript)
        self.assertIn("RATING       : 4 / 5", transcript)
        self.assertEqual(record["text"], transcript)
        self.assertEqual(sent["allowed_mentions"].everyone, False)

    async def test_late_customer_rating_updates_report_and_transcript(self):
        view = main.RatingView(owner_id=789)
        report = discord.Embed(description=(
            "**Closure Reason:** Issue resolved\n"
            "**Rating:** — (Awaiting customer rating (up to 15 days))"
        ))
        record_message = SimpleNamespace(embeds=[report], edit=AsyncMock())
        view.archive_message = record_message
        view.archive_transcript = {
            "text": "  CLOSE REASON : Issue resolved\n"
                    "  RATING       : Awaiting customer rating (up to 15 days)\n",
            "filename": "transcript-test.txt",
        }
        await view._update_archived_rating(5)
        record_message.edit.assert_awaited_once()
        sent = record_message.edit.call_args.kwargs
        self.assertIn("5 / 5", sent["embed"].description)
        updated_text = sent["attachments"][0].fp.getvalue().decode("utf-8")
        self.assertIn("RATING       : 5 / 5", updated_text)
        self.assertIn("CLOSE REASON : Issue resolved", updated_text)

    async def test_registration_is_repeatable(self):
        main.register_commands(self.bot.tree)
        runtime_ticket_controls.register_extra_commands(self.bot.tree)
        runtime_ticket_controls.register_extra_commands(self.bot.tree)
        names = [command.name for command in self.bot.tree.get_commands()]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue({"claim", "unclaim", "close"}.issubset(names))

    async def test_claim_defers_and_persists_owner(self):
        await self.bot.tree.get_command("claim").callback(self.interaction)
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        self.assertEqual(main.get_topic_value(self.channel.topic, main.DM_TICKET_CLAIM_MARKER), "321")
        self.bot._send_server_log.assert_awaited_once()

    async def test_claim_does_not_unclaim_on_repeat(self):
        self.channel.topic += f"\n{main.DM_TICKET_CLAIM_MARKER} 321"
        await self.bot.tree.get_command("claim").callback(self.interaction)
        self.channel.edit.assert_not_awaited()
        self.assertIn("already claimed", self.interaction.followup.send.call_args.args[0])

    async def test_claim_cannot_take_another_agent_ticket(self):
        self.channel.topic += f"\n{main.DM_TICKET_CLAIM_MARKER} 999"
        await self.bot.tree.get_command("claim").callback(self.interaction)
        self.channel.edit.assert_not_awaited()
        self.assertEqual(main.get_topic_value(self.channel.topic, main.DM_TICKET_CLAIM_MARKER), "999")

    async def test_claim_rejects_non_ticket_channel(self):
        self.channel.category_id = 0
        await self.bot.tree.get_command("claim").callback(self.interaction)
        self.channel.edit.assert_not_awaited()

    async def test_unclaim_removes_own_claim(self):
        self.channel.topic += f"\n{main.DM_TICKET_CLAIM_MARKER} 321"
        await self.bot.tree.get_command("unclaim").callback(self.interaction)
        self.assertIsNone(main.get_topic_value(self.channel.topic, main.DM_TICKET_CLAIM_MARKER))

    async def test_unclaim_rejects_other_agent(self):
        self.channel.topic += f"\n{main.DM_TICKET_CLAIM_MARKER} 999"
        await self.bot.tree.get_command("unclaim").callback(self.interaction)
        self.channel.edit.assert_not_awaited()

    async def test_non_staff_and_restricted_staff_fail_command_checks(self):
        for name in ("claim", "unclaim", "close"):
            command = self.bot.tree.get_command(name)
            self.member.roles = []
            self.assertFalse(await command._check_can_run(self.interaction))
            self.member.roles = [SimpleNamespace(id=main.STAFF_ROLE_ID)]
            self.bot.ticket_restrictions[self.member.id] = ("banned", None)
            self.assertFalse(await command._check_can_run(self.interaction))
            self.bot.ticket_restrictions.clear()

    async def test_close_opens_existing_modal_before_audit(self):
        command = self.bot.tree.get_command("close")
        self.interaction.command = command

        async def audit(*args):
            self.interaction.response.send_modal.assert_awaited_once()

        with patch.object(sitecustomize, "_log_slash_command", audit):
            await command._invoke_with_namespace(self.interaction, SimpleNamespace())
        modal = self.interaction.response.send_modal.call_args.args[0]
        self.assertIsInstance(modal, main.CloseReasonModal)
        self.interaction.response.defer.assert_not_awaited()

    async def test_close_rejects_non_ticket_channel(self):
        self.channel.topic = ""
        await self.bot.tree.get_command("close").callback(self.interaction)
        self.interaction.response.send_modal.assert_not_awaited()
        self.interaction.response.send_message.assert_awaited_once()

    async def test_presence_reaches_real_discord_client_method(self):
        self.bot.ws = SimpleNamespace(change_presence=AsyncMock())
        activity = discord.Activity(type=discord.ActivityType.watching, name="Tickets are boarding ✈️")
        await self.bot.change_presence(activity=activity)
        self.bot.ws.change_presence.assert_awaited_once_with(activity=activity, status="online")
        self.bot.ws = None

    async def test_release_flag_requires_explicit_finalization_and_matching_version(self):
        import json
        from unittest.mock import mock_open

        incomplete = json.dumps({
            "release_version": main.BOT_VERSION,
            "announce_on_final_deployment": False,
        })
        with patch.object(
            main, "DEPLOYMENT_NOTES_PATH",
            SimpleNamespace(open=mock_open(read_data=incomplete)),
        ):
            self.assertFalse(main.release_announcement_ready())

        stale = json.dumps({
            "release_version": "0.0.0",
            "announce_on_final_deployment": True,
        })
        with patch.object(
            main, "DEPLOYMENT_NOTES_PATH",
            SimpleNamespace(open=mock_open(read_data=stale)),
        ):
            self.assertFalse(main.release_announcement_ready())

        finalized = json.dumps({
            "release_version": main.BOT_VERSION,
            "announce_on_final_deployment": True,
        })
        with patch.object(
            main, "DEPLOYMENT_NOTES_PATH",
            SimpleNamespace(open=mock_open(read_data=finalized)),
        ):
            self.assertTrue(main.release_announcement_ready())

    async def test_unfinalized_deployment_never_announces_or_dms_founder(self):
        self.bot.change_presence = AsyncMock(side_effect=TypeError("presence failed"))
        self.bot.get_channel = MagicMock(return_value=self.channel)
        self.bot.fetch_user = AsyncMock()
        with patch.object(main, "release_announcement_ready", return_value=False):
            await self.bot.on_ready()
            self.assertFalse(await self.bot._post_release_update())
        self.channel.send.assert_not_awaited()
        self.bot.fetch_user.assert_not_awaited()
        self.assertFalse(hasattr(self.bot, "_release_announcement_task"))

    async def test_finalized_release_waits_and_announces_once_even_on_reconnect(self):
        self.bot.change_presence = AsyncMock(side_effect=TypeError("presence failed"))
        self.bot.get_channel = MagicMock(return_value=self.channel)
        self.bot.fetch_user = AsyncMock(return_value=SimpleNamespace(send=AsyncMock()))
        with patch.object(main, "release_announcement_ready", return_value=True), patch.object(
            main, "RELEASE_ANNOUNCEMENT_DELAY_SECONDS", 0
        ):
            await self.bot.on_ready()
            await self.bot._release_announcement_task
            await self.bot.on_ready()
        self.channel.send.assert_awaited_once()
        self.assertIn(f"Update {main.BOT_VERSION}", self.channel.send.call_args.args[0])
        self.bot.fetch_user.assert_awaited_once()
        self.bot.fetch_user.return_value.send.assert_awaited_once()

    async def test_release_skips_existing_version_even_with_another_commit_sha(self):
        old_message = main.build_release_update_message().replace(
            f"Deployment ID: `{main.deployed_source()}`", "Deployment ID: `older-sha12`"
        )
        existing = SimpleNamespace(author=self.bot.user, content=old_message)
        self.channel.history.side_effect = lambda **kwargs: history([existing])
        self.bot.get_channel = MagicMock(return_value=self.channel)
        with patch.object(main, "release_announcement_ready", return_value=True):
            self.assertFalse(await self.bot._post_release_update())
        self.channel.send.assert_not_awaited()

    async def test_release_fails_closed_when_history_cannot_be_read(self):
        self.channel.history.side_effect = lambda **kwargs: history(failure=forbidden())
        self.bot.get_channel = MagicMock(return_value=self.channel)
        with patch.object(main, "release_announcement_ready", return_value=True):
            self.assertFalse(await self.bot._post_release_update())
        self.channel.send.assert_not_awaited()

    async def test_release_keeps_message_limit_and_final_deployment_marker(self):
        self.bot.get_channel = MagicMock(return_value=self.channel)
        with patch.object(main, "release_announcement_ready", return_value=True), patch.object(
            main, "build_release_update_message", return_value="x" * 5000
        ):
            self.assertTrue(await self.bot._post_release_update())
        content = self.channel.send.call_args.args[0]
        self.assertLessEqual(len(content), 2000)
        self.assertIn(f"Deployment ID: `{main.deployed_source()}`", content)

    async def test_release_text_passes_real_ticket_log_filters(self):
        self.channel.id = main.UPDATE_CHANNEL_ID
        text = main.build_release_update_message()
        raw_send = AsyncMock(return_value=SimpleNamespace(id=1000))
        with patch.object(deployment_update_guard, "_previous_send", raw_send):
            await discord.TextChannel.send(self.channel, text)
            raw_send.assert_awaited_once_with(self.channel, text)
            await discord.TextChannel.send(self.channel, embed=discord.Embed(title="Member Joined"))
            self.assertEqual(raw_send.await_count, 1)


if __name__ == "__main__":
    unittest.main()
