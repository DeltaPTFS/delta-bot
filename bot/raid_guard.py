"""Strict Delta Main raid protection; never permanently ban without human approval."""
from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections import deque
from datetime import timedelta

import discord

log = logging.getLogger(__name__)
FOUNDER_IDS = frozenset({1263248306264608871, 874702650845843466})
MASS_PING = re.compile(r"(?i)@(?:everyone|here)\b|<@&[0-9]+>")
INVITE = re.compile(r"(?i)(?:discord(?:app)?\.com/invite/|discord\.gg/)")
LINK = re.compile(r"(?i)https?://|www\.")
RULE_PREFIX = "Delta Raid Guard — "
WINDOW = 60
TIMEOUT = timedelta(hours=1)


def normalized(content):
    return " ".join(unicodedata.normalize("NFKC", content).casefold().split())


class RaidReview(discord.ui.View):
    """One shared decision, with a distinct affirmative vote from each founder."""
    def __init__(self, guard, guild, suspect, reason, reviewers, case_key=None):
        super().__init__(timeout=86400)
        self.guard, self.guild, self.suspect = guard, guild, suspect
        self.reason, self.reviewers = reason, frozenset(reviewers)
        self.messages = []
        self.approvals = set()
        self.approval_names = {}
        self.case_key = suspect.id if case_key is None else case_key
        self.lock = asyncio.Lock()
        self.resolved = False
        self.status = None

    async def interaction_check(self, interaction):
        if interaction.user.id not in self.reviewers or interaction.user.id not in self.guard.reviewers(self.guild):
            await interaction.response.send_message("You are not authorized to decide this case.", ephemeral=True)
            return False
        return True

    async def sync_messages(self, status):
        self.status = status
        for message in list(self.messages):
            try:
                await message.edit(content=status, view=self)
            except discord.HTTPException as exc:
                log.warning("Could not update raid review DM %s: %s", message.id, exc)

    async def decide(self, interaction, ban):
        await interaction.response.defer()
        async with self.lock:
            if interaction.user.id not in self.reviewers or interaction.user.id not in self.guard.reviewers(self.guild):
                await interaction.followup.send("You are not authorized to decide this case.")
                return
            if self.resolved:
                await interaction.followup.send("This case has already been decided.")
                return
            if ban:
                if self.suspect.id == self.guild.owner_id or self.suspect.id in self.guard.reviewers(self.guild):
                    await interaction.followup.send("Protected leadership account; manual review required.")
                    return
                first_vote = interaction.user.id not in self.approvals
                self.approvals.add(interaction.user.id)
                self.approval_names[interaction.user.id] = f"{interaction.user} ({interaction.user.id})"
                if first_vote:
                    await self.guard.report("Raid Guard — approval recorded", f"Case: {self.case_key}\nSuspect: {self.suspect.id}\nReason: {self.reason}\nApproved by: {self.approval_names[interaction.user.id]}\nVotes: {len(self.approvals)}/2")
                count = len(self.approvals)
                self.approve.label = f"Approved ({count}/2)"
                if not FOUNDER_IDS.issubset(self.approvals):
                    await self.sync_messages(f"Approved ({count}/2). Waiting for the other founder. No ban has been issued.")
                    await interaction.followup.send(f"Your approval is recorded ({count}/2). Both founders must approve.")
                    return
                try:
                    await self.guild.ban(discord.Object(id=self.suspect.id), delete_message_seconds=604800,
                                         reason="Delta Raid Guard: unanimously approved by both verified founders")
                except discord.HTTPException as exc:
                    log.warning("Raid ban failed: %s", exc)
                    self.approve.label = "Approved (2/2) — Retry Ban"
                    await self.sync_messages("Approved (2/2), but the ban failed. Check permissions and retry.")
                    await interaction.followup.send("Ban failed. Check Ban Members permission and role hierarchy, then retry.")
                    return
            self.resolved = True
            result = "Approved (2/2). Banned; Discord requested deletion of the past 7 days of messages." if ban else "Ban declined by a founder; existing protective timeout remains."
            if not ban:
                self.decline.label = "Declined"
            for child in self.children:
                child.disabled = True
            await self.sync_messages(result)
            await interaction.followup.send(result)
            voters = ", ".join(self.approval_names[uid] for uid in sorted(self.approvals)) or "None"
            await self.guard.report("Raid review decision", f"Case: {self.case_key}\nUser ID: {self.suspect.id}\nReason: {self.reason}\nApprovals: {voters}\nFinal reviewer: {interaction.user} ({interaction.user.id})\n{result}")
            if self.guard.pending.get(self.case_key) is self:
                self.guard.pending.pop(self.case_key, None)
            self.stop()

    @discord.ui.button(label="Approve (0/2)", style=discord.ButtonStyle.success)
    async def approve(self, interaction, button):
        await self.decide(interaction, True)

    @discord.ui.button(label="No — Do Not Ban", style=discord.ButtonStyle.danger)
    async def decline(self, interaction, button):
        await self.decide(interaction, False)

    async def on_timeout(self):
        async with self.lock:
            if self.resolved:
                return
            self.resolved = True
            if self.guard.pending.get(self.case_key) is self:
                self.guard.pending.pop(self.case_key, None)
            for child in self.children:
                child.disabled = True
            await self.sync_messages(f"Review expired ({len(self.approvals)}/2). No ban was issued.")


class RaidGuard:
    def __init__(self, bot, guild_id):
        self.bot, self.guild_id = bot, guild_id
        self.activity = {}
        self.audit_activity = {}
        self.webhook_seen = {}
        self.started_at = discord.utils.utcnow()
        self.webhook_scan_at = 0
        self.joins = deque()
        self.pending = {}
        self.alerted = {}
        self.raid_until = 0
        self.native_ids = set()
        self.native_lock = asyncio.Lock()
        self.last_prune = 0

    def reviewers(self, guild):
        # Both verified Delta founders (Cookie and GRAH), as configured in crew-operations.
        return FOUNDER_IDS

    async def report(self, title, description):
        log.info("%s: %s", title, description)
        await self.bot._send_server_log(title, description, color=0xC8102E)

    async def install_native(self, guild):
        if guild.id != self.guild_id:
            return
        async with self.native_lock:
            if not guild.me or not guild.me.guild_permissions.manage_guild:
                log.warning("Raid Guard native protection needs Manage Server")
                return
            try:
                existing = await guild.fetch_automod_rules()
            except discord.HTTPException as exc:
                log.warning("Could not fetch AutoMod rules: %s", exc)
                return
            kinds = discord.AutoModRuleTriggerType
            rules = [
                ("Mass pings", discord.AutoModTrigger(type=kinds.keyword, regex_patterns=[r"(?i)@(?:everyone|here)\b", r"<@&[0-9]+>"])),
                ("Mention spam", discord.AutoModTrigger(type=kinds.mention_spam, mention_limit=3, mention_raid_protection=True)),
                ("Spam", discord.AutoModTrigger(type=kinds.spam)),
            ]
            for name, trigger in rules:
                name = RULE_PREFIX + name
                match = next((r for r in existing if r.name == name and r.trigger.type == trigger.type), None)
                # Discord permits only one spam and mention rule. Preserve any
                # unrelated existing rule rather than overwriting it.
                actions = [discord.AutoModRuleAction(custom_message="Delta Raid Guard blocked this message.")]
                try:
                    if match:
                        self.native_ids.add(match.id)
                        if not match.enabled:
                            await match.edit(enabled=True, reason="Enable Delta raid protection")
                    else:
                        rule = await guild.create_automod_rule(name=name, event_type=discord.AutoModRuleEventType.message_send,
                                                             trigger=trigger, actions=actions, enabled=True,
                                                             reason="Delta maximum raid protection")
                        self.native_ids.add(rule.id)
                except discord.HTTPException as exc:
                    log.warning("Native raid rule %s unavailable: %s", name, exc)
            log.info("Raid Guard native rules active: %s/3 (runtime checks also enabled)", len(self.native_ids))

    async def review(self, guild, suspect, reason, *, case_key=None):
        key = suspect.id if case_key is None else case_key
        if key in self.pending or (case_key is None and suspect.id in self.reviewers(guild)):
            return
        if case_key is None:
            if time.monotonic() - self.alerted.get(suspect.id, -1e9) < 300:
                return
            self.alerted[suspect.id] = time.monotonic()
        reviewers = self.reviewers(guild)
        view = RaidReview(self, guild, suspect, reason, reviewers, case_key=key)
        self.pending[key] = view
        embed = discord.Embed(title="Delta Main | Webhook violation" if case_key is not None else "Delta Raid Guard | Ban approval", color=0xC8102E,
                              description=f"Username: {discord.utils.escape_markdown(str(suspect))}\nUser ID: {suspect.id}\nReason: {reason}\nBoth Cookie and GRAH must approve before the bot bans and purges recent messages.")
        for uid in reviewers:
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                message = await user.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                async with view.lock:
                    view.messages.append(message)
                    if view.status is not None:
                        await view.sync_messages(view.status)
            except discord.HTTPException as exc:
                log.warning("Could not DM raid reviewer %s: %s", uid, exc)
        if not view.messages:
            self.pending.pop(key, None)
            view.stop()
        await self.report("Raid Guard — review requested", f"User: {suspect.id}\nReason: {reason}\nDMs delivered: {len(view.messages)}/{len(reviewers)}")

    async def contain(self, guild, member, reason):
        if not isinstance(member, discord.Member) or member.id == guild.owner_id or member.id in self.reviewers(guild):
            return
        me = guild.me
        if me and me.guild_permissions.moderate_members and member.top_role < me.top_role and not member.guild_permissions.administrator and not member.bot:
            try:
                if not member.is_timed_out() or member.timed_out_until < discord.utils.utcnow() + TIMEOUT:
                    await member.timeout(TIMEOUT, reason=f"Delta Raid Guard: {reason}")
            except discord.HTTPException as exc:
                log.warning("Raid timeout failed for %s: %s", member.id, exc)
        await self.review(guild, member, reason)

    async def on_native(self, execution):
        if execution.guild_id != self.guild_id or execution.rule_id not in self.native_ids:
            return
        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            return
        try:
            member = guild.get_member(execution.user_id) or await guild.fetch_member(execution.user_id)
        except discord.HTTPException:
            return
        await self.contain(guild, member, "Discord AutoMod blocked a raid-pattern message")

    async def on_join(self, member):
        if member.guild.id != self.guild_id or member.bot:
            return
        now = time.monotonic()
        while self.joins and now - self.joins[0][0] >= WINDOW:
            self.joins.popleft()
        self.joins.append((now, member))
        recent = list(self.joins)
        if len(recent) >= 5:
            new_raid = now >= self.raid_until
            self.raid_until = now + 600
            if new_raid:
                await self.report("Raid Guard — join surge", f"{len(recent)} members joined in 60 seconds. Enhanced restrictions for 10 minutes.")
            targets = [item[1] for item in recent] if new_raid else [member]
            await asyncio.gather(*(self.contain(member.guild, target, "Rapid join surge") for target in targets))
        elif now < self.raid_until or (discord.utils.utcnow() - member.created_at) < timedelta(days=1):
            await self.contain(member.guild, member, "New account or active join raid")

    async def webhook_alert(self, guild, text):
        await self.report("Raid Guard — unauthorized webhook", text)
        for uid in self.reviewers(guild):
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                await user.send(text, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as exc:
                log.warning("Webhook security notice to %s failed: %s", uid, exc)

    async def on_webhooks_update(self, channel):
        """Fallback to authoritative audit entries if the live audit event is missed."""
        guild = channel.guild
        if guild.id != self.guild_id:
            return
        now = time.monotonic()
        if now - self.webhook_scan_at < 2:
            return
        self.webhook_scan_at = now
        try:
            async for entry in guild.audit_logs(limit=25, action=discord.AuditLogAction.webhook_create, after=max(self.started_at, discord.utils.utcnow() - timedelta(seconds=120))):
                if (discord.utils.utcnow() - entry.created_at).total_seconds() <= 120:
                    await self.on_webhook_create(entry)
        except discord.HTTPException as exc:
            log.warning("Webhook audit fallback failed: %s", exc)

    async def on_webhook_create(self, entry):
        """Contain the prohibited webhook; request both founders’ approval before any ban."""
        guild = entry.guild
        if guild.id != self.guild_id or entry.action != discord.AuditLogAction.webhook_create:
            return
        now = time.monotonic()
        self.webhook_seen = {k: v for k, v in self.webhook_seen.items() if now - v < 600}
        if entry.id in self.webhook_seen:
            return
        self.webhook_seen[entry.id] = now
        target_id = getattr(entry.target, "id", None)
        actor_id = getattr(entry.user, "id", None) or getattr(entry, "user_id", None)
        removed = False
        channel = None
        if target_id:
            try:
                hook = next((h for h in await guild.webhooks() if h.id == target_id), None)
                if hook is not None:
                    channel = hook.channel
                    await hook.delete(reason="Delta Raid Guard: webhooks are prohibited")
                removed = True  # Already deleted or successfully removed.
            except discord.HTTPException as exc:
                log.warning("Webhook %s removal failed: %s", target_id, exc)
        # Webhook-authored messages aren't removed by banning the creator.
        # Delete recent matching messages in the source channel as well.
        if channel is not None and hasattr(channel, "history"):
            try:
                async for message in channel.history(limit=100):
                    if message.webhook_id == target_id:
                        try:
                            await message.delete()
                        except discord.NotFound:
                            pass
                        except discord.HTTPException as exc:
                            log.warning("Webhook message cleanup failed: %s", exc)
            except discord.HTTPException as exc:
                log.warning("Webhook history unavailable: %s", exc)
        details = f"Unauthorized webhook creation (audit {entry.id}, webhook {target_id or 'unknown'}, removed: {removed})"
        if actor_id:
            suspect = entry.user
            if suspect is None:
                try:
                    suspect = self.bot.get_user(actor_id) or await self.bot.fetch_user(actor_id)
                except discord.HTTPException:
                    suspect = discord.Object(id=actor_id)
            await self.review(guild, suspect, details, case_key=f"webhook:{entry.id}")
        else:
            await self.webhook_alert(guild, f"**Delta Main — Webhook violation**\nCreator not attributable; {details}. No automatic ban was issued.")

    async def on_audit(self, entry):
        """Flag bursts of destructive admin changes; never undo legitimate changes blindly."""
        if entry.action == discord.AuditLogAction.webhook_create:
            await self.on_webhook_create(entry)
            return
        actor = entry.user
        if actor is None or actor.id == getattr(self.bot.user, "id", None) or actor.id in self.reviewers(entry.guild):
            return
        if entry.action.name not in {"channel_delete", "role_delete", "ban", "kick", "member_prune", "webhook_create", "bot_add"}:
            return
        now = time.monotonic()
        if len(self.audit_activity) >= 1000:
            self.audit_activity = {k: v for k, v in self.audit_activity.items() if v and now - v[-1] < WINDOW}
        actions = self.audit_activity.setdefault(actor.id, deque(maxlen=20))
        while actions and now - actions[0] >= WINDOW:
            actions.popleft()
        actions.append(now)
        if len(actions) == 4:
            try:
                member = entry.guild.get_member(actor.id) or await entry.guild.fetch_member(actor.id)
            except discord.HTTPException:
                return
            await self.contain(entry.guild, member, "Repeated destructive administrative actions in 60 seconds")

    async def inspect(self, message):
        guild = message.guild
        if guild is None or guild.id != self.guild_id or message.author.id == getattr(self.bot.user, "id", None):
            return False
        # Native interaction responses are application-generated, not user-created webhooks.
        if message.webhook_id and not (getattr(message, "interaction_metadata", None) or getattr(message, "interaction", None)):
            self.bot._automod_deletions.add(message.id)
            if len(self.bot._automod_deletions) > 10000:
                self.bot._automod_deletions.pop()
            try:
                await message.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                self.bot._automod_deletions.discard(message.id)
                log.warning("Prohibited webhook message deletion failed: %s", exc)
            return True
        now = time.monotonic()
        if now - self.last_prune > WINDOW:
            self.last_prune = now
            self.activity = {k: v for k, v in self.activity.items() if v and now - v[-1][0] < WINDOW}
            self.alerted = {k: v for k, v in self.alerted.items() if now - v < 600}
        author = message.author
        text = normalized(message.content or "")
        ping = bool(MASS_PING.search(text) or message.mention_everyone or message.role_mentions)
        entries = self.activity.setdefault(author.id, deque(maxlen=60))
        while entries and now - entries[0][0] >= WINDOW:
            entries.popleft()
        prior_pings = sum(row[2] for row in entries)
        fingerprint = text or "|".join(a.filename for a in message.attachments)
        entries.append((now, fingerprint, ping))
        ratelimit = sum(now - row[0] < 5 for row in entries)
        duplicates = sum(bool(fingerprint) and row[1] == fingerprint for row in entries)
        permissions = getattr(author, "guild_permissions", None)
        trusted = bool(permissions and permissions.manage_guild)
        reason = None
        if ping and (not trusted or prior_pings or len(message.role_mentions) > 1):
            reason = "Unauthorized or repeated mass/role ping within 60 seconds"
        elif len(message.mentions) + len(message.role_mentions) > 3:
            reason = "Excessive mentions"
        elif duplicates >= 3 or ratelimit >= 5 or len(entries) >= 12:
            reason = "Rapid or repeated message spam"
        elif message.attachments and len(message.attachments) >= 4:
            reason = "Attachment flooding"
        elif len(LINK.findall(text)) >= 3 or (INVITE.search(text) and not trusted):
            reason = "Invite/link spam"
        elif now < self.raid_until and (ping or LINK.search(text) or duplicates >= 2):
            reason = "Suspicious message during active raid"
        if reason is None:
            return False
        self.bot._automod_deletions.add(message.id)
        if len(self.bot._automod_deletions) > 10000:
            self.bot._automod_deletions.pop()
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as exc:
            self.bot._automod_deletions.discard(message.id)
            log.warning("Raid message deletion failed: %s", exc)
        if isinstance(author, discord.Member):
            await self.contain(guild, author, reason)
        else:
            # Webhook authors cannot be timed out or banned as guild members.
            await self.report("Raid Guard — webhook message", f"Deleted/attempted removal: {message.id}\nReason: {reason}")
        return True
