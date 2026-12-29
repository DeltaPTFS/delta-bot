"""Delta raid protection: audit-confirmed webhooks are automatic bans; ordinary bans require one verified founder."""
from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections import Counter, deque
from datetime import timedelta
from pathlib import Path

import discord

log = logging.getLogger(__name__)
FOUNDER_IDS = frozenset({1263248306264608871, 874702650845843466})
# Ownership-approved account-specific exemption; does not grant Discord permissions.
FULL_ENFORCEMENT_EXEMPT_IDS = frozenset({1263248306264608871, 874702650845843466})
MASS_PING = re.compile(r"(?i)@(?:everyone|here)\b|<@&[0-9]+>")
INVITE = re.compile(r"(?i)(?:discord(?:app)?\.com/invite/|discord\.gg/)")
LINK = re.compile(r"(?i)https?://|www\.")
RULE_PREFIX = "Delta Raid Guard — "
WINDOW = 60
TIMEOUT = timedelta(days=1)


def normalized(content):
    value = unicodedata.normalize("NFKC", content).casefold()
    return " ".join("".join(ch for ch in value if unicodedata.category(ch) != "Cf").split())


def content_flood(content):
    """Require substantial repeated content, not casual emojis or short reactions."""
    raw = content or ""
    text = normalized(raw)
    if len(text) < 80:
        return None
    chars = [ch for ch in raw if not ch.isspace()]
    symbols = sum(unicodedata.category(ch) in {"So", "Sk"} for ch in chars)
    punctuation = sum(ch in "!?⚠‼" for ch in chars)
    if symbols >= 30 and symbols >= len(chars) * .35:
        return "Excessive emoji/symbol flooding inside one message"
    if punctuation >= 55 and punctuation >= len(chars) * .35:
        return "Excessive punctuation flooding inside one message"
    words = re.findall(r"\w+", text)
    if len(words) >= 20:
        grams = Counter(tuple(words[i:i+5]) for i in range(len(words)-4))
        if any(n >= 4 and 5*n >= len(words)*.4 for n in grams.values()):
            return "Repeated phrase flooding inside one message"
    if re.search(r"([!?\w])\1{39,}", text):
        return "Excessive repeated-character flooding"
    return None

RISKY_PERMISSIONS = ("administrator", "manage_guild", "manage_roles", "manage_channels",
                     "manage_webhooks", "ban_members", "kick_members", "mention_everyone")


def privilege_changes(entry):
    """Report privilege expansions without silently reverting legitimate promotions."""
    action = entry.action.name
    if action in {"role_create", "role_update", "overwrite_create", "overwrite_update"}:
        before = getattr(entry.before, "permissions", None) or getattr(entry.before, "allow", None)
        after = getattr(entry.after, "permissions", None) or getattr(entry.after, "allow", None)
        return [name for name in RISKY_PERMISSIONS if getattr(after, name, False) and not getattr(before, name, False)]
    if action == "member_role_update":
        before = {role.id for role in (getattr(entry.before, "roles", None) or [])}
        return sorted({name for role in (getattr(entry.after, "roles", None) or []) if role.id not in before
                       for name in RISKY_PERMISSIONS if getattr(getattr(role, "permissions", None), name, False)})
    return []



def safe_alert_text(value, limit=500):
    value = " ".join(str(value or "").split())[:limit].replace("@", "@/").replace("<", "‹").replace(">", "›")
    return discord.utils.escape_markdown(value)[:limit]

def divider_file():
    return discord.File(Path(__file__).with_name('crew-divider.png'), filename='crew-divider.png')


# Resolve the Delta Main guild's own usable emoji at send time, never Crew IDs.
ALERT_EMOJIS = {
    "Warning": (("Warning", "DeltaWarning"), "⚠️"),
    "Blank": (("Blank",), ""),
    "DownwardShift": (("DownwardShift", "Connection"), "↳"),
    "Tracking": (("Tracking", "BArrow", "Support"), "🔎"),
    "Checklist": (("Checklist", "Documents", "Support"), "📋"),
    "Nametag": (("Nametag", "Identification", "BArrow"), "👤"),
    "PersonalScreen": (("PersonalScreen", "Support", "BArrow"), "🖥️"),
    "AgentAssist": (("AgentAssist", "Support"), "❔"),
    "CheckMark": (("CheckMark", "DeltaCheckMark", "DeltaCheck"), "✅"),
    "XMark": (("XMark", "DeltaX", "DeltaXMark", "CrossMark", "Cross"), "❌"),
    "WingPinLogo": (("WingPinLogo", "DeltaLogo"), "✈️"),
}


def alert_icon(guild, key):
    names, fallback = ALERT_EMOJIS[key]
    available = {emoji.name.casefold(): emoji for emoji in getattr(guild, "emojis", ())
                 if getattr(emoji, "available", True) and emoji.is_usable()}
    for name in names:
        if emoji := available.get(name.casefold()):
            return str(emoji)
    return fallback


def security_format(user_id, username, reason, evidence=None, *, voting=True, status=None, guild=None):
    icon = lambda key: alert_icon(guild, key)
    identity = f"<@{user_id}>, {safe_alert_text(username, 100)} ({user_id})" if user_id else "Unknown (audit attribution unavailable)"
    server = f"\n> **Server -** {safe_alert_text(getattr(guild, 'name', guild.id), 100)} ({guild.id})" if guild else ""
    action = safe_alert_text(reason, 380)
    if evidence:
        action += f'\n> **Message:** "{safe_alert_text(evidence, 500)}"'
    return (f"## {icon('Warning')} SECURITY ALERT\n"
            f"-# {icon('Blank')} {icon('DownwardShift')} 1021 N Outer Loop Rd, East Point, GA, 30344.\n\n"
            f"> {icon('Tracking')} **A new security alert needs your attention!** Review **all details below!**\n\n"
            f"> {icon('Checklist')} **Details**\n\n"
            f"> {icon('Nametag')} **User -** {identity}{server}\n"
            f"> {icon('PersonalScreen')} **Action Done -** {action}"
            + (f"\n\n## {icon('AgentAssist')} Would you like to ban them?\n\n"
               f"> {icon('CheckMark')} **Yes.**\n> {icon('XMark')} **No.**" if voting else "")
            + ("\n\n" + status if status else "")
            + f"\n\n-# {icon('WingPinLogo')} **Keep Climbing, Delta Air Lines.**")

class RaidReview(discord.ui.View):
    """One shared decision: either verified founder can approve or decline."""
    def __init__(self, guard, guild, suspect, reason, reviewers, case_key=None, evidence=None):
        super().__init__(timeout=86400)
        self.guard, self.guild, self.suspect = guard, guild, suspect
        self.reason, self.reviewers = reason, frozenset(reviewers)
        self.evidence = evidence
        self.messages = []
        self.approved_by = None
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
                await message.edit(content=security_format(self.suspect.id, str(self.suspect), self.reason, self.evidence, voting=not self.resolved, status=status, guild=self.guild), view=self, allowed_mentions=discord.AllowedMentions.none())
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
                if self.guard.enforcement_exempt(self.suspect.id):
                    await interaction.followup.send("This member is exempt from automatic security enforcement.")
                    return
                if self.suspect.id == self.guild.owner_id:
                    await interaction.followup.send("Discord does not allow bots to ban the server owner. Transfer ownership or resolve manually.")
                    return
                if self.suspect.id == getattr(self.guard.bot.user, "id", None):
                    await interaction.followup.send("The bot cannot ban itself.")
                    return
                approver = f"{interaction.user} ({interaction.user.id})"
                try:
                    await self.guild.ban(discord.Object(id=self.suspect.id), delete_message_seconds=604800,
                                         reason=f"Delta Raid Guard: approved by founder {interaction.user.id}")
                except discord.HTTPException as exc:
                    log.warning("Raid ban failed: %s", exc)
                    self.approve.label = "Retry Ban"
                    await self.sync_messages("Ban failed. Check permissions and retry. No ban was confirmed.")
                    await self.guard.report("Raid ban failed", f"Case: {self.case_key}\nUser ID: {self.suspect.id}\nRequested by: {approver}\n{exc}")
                    await interaction.followup.send("Ban failed. Check Ban Members permission and role hierarchy, then retry.")
                    return
                self.approved_by = approver
                self.approve.label = "Approved"
            self.resolved = True
            result = f"{alert_icon(self.guild, 'CheckMark')} **User officially banned.** Approved by {safe_alert_text(self.approved_by, 100)}; seven-day message purge requested." if ban else f"{alert_icon(self.guild, 'XMark')} **Request ignored.** Ban declined; protective timeout remains."
            if not ban:
                self.decline.label = "Declined"
            for child in self.children:
                child.disabled = True
            await self.sync_messages(result)
            voters = self.approved_by or "None"
            await self.guard.report("Raid review decision", f"Case: {self.case_key}\nUser ID: {self.suspect.id}\nReason: {self.reason}\nApproved by: {voters}\nFinal reviewer: {interaction.user} ({interaction.user.id})\n{result}")
            if self.guard.pending.get(self.case_key) is self:
                self.guard.pending.pop(self.case_key, None)
            self.stop()
            await interaction.followup.send(result)

    @discord.ui.button(label="Yes — Approve", style=discord.ButtonStyle.success)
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
            await self.sync_messages("Review expired. No ban was issued.")


class RaidGuard:
    def __init__(self, bot, guild_id):
        self.bot, self.guild_id = bot, guild_id
        self.activity = {}
        self.audit_activity = {}
        self.native_activity = {}
        self.containment = {}
        self.quarantine = {}
        self.direct_mentions = {}
        self.delete_queues = {}
        self.delete_tasks = {}
        self.security_alerts = {}
        self.campaigns = {}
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
        self.exceptions = {}
        self.seen_messages = {}

    def enforcement_exempt(self, user_id):
        return self.guild_id == 1538738611988467782 and user_id in FULL_ENFORCEMENT_EXEMPT_IDS

    def active_exceptions(self):
        now = time.time()
        self.exceptions = {k: v for k, v in self.exceptions.items() if v["expires"] > now}
        return self.exceptions

    def routine_exempt(self, member, user_id, channel_id):
        if user_id in FOUNDER_IDS:
            return True
        roles = {r.id for r in getattr(member, "roles", ())}
        return any((v["channel"] is None or v["channel"] == channel_id)
                   and (uid == user_id if kind == "user" else uid in roles)
                   for (kind, uid), v in self.active_exceptions().items())

    def register_exception_command(self, tree):
        @tree.command(name="security-exception", description="Designated founder: manage temporary routine raid exceptions")
        @discord.app_commands.choices(action=[
            discord.app_commands.Choice(name="Disable routine checks", value="disable"),
            discord.app_commands.Choice(name="Enable routine checks", value="enable"),
            discord.app_commands.Choice(name="List active exceptions", value="list")])
        async def security_exception(interaction: discord.Interaction, action: str,
                                     role: discord.Role | None = None, user: discord.Member | None = None,
                                     channel: discord.TextChannel | None = None,
                                     hours: discord.app_commands.Range[int, 1, 24] = 24,
                                     reason: str = ""):
            if interaction.guild_id != self.guild_id or interaction.user.id != 1263248306264608871:
                await interaction.response.send_message("Only the designated Delta Founder may manage security exceptions.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            if action == "list":
                entries = [f"{kind} {uid} until <t:{int(v['expires'])}:F>" + (f" in <#{v['channel']}>" if v["channel"] else "")
                           for (kind, uid), v in self.active_exceptions().items()]
                await interaction.followup.send("**Security exceptions**\n" + ("\n".join(entries) or "No temporary exceptions are active.") + "\nFounder routine posts are exempt. Designated founder accounts 1263248306264608871 and 874702650845843466 are exempt from bot enforcement in Main; native AutoMod and webhook restrictions remain active.", allowed_mentions=discord.AllowedMentions.none())
                return
            if (bool(role) == bool(user) or (role and (role.is_default() or role.managed)) or (user and user.bot)):
                await interaction.followup.send("Choose exactly one human member or non-managed role other than @everyone.")
                return
            key = ("role", role.id) if role else ("user", user.id)
            if action == "enable":
                self.exceptions.pop(key, None)
                await self.report("Security exception removed", f"Actor: {interaction.user.id} | {key}")
                await interaction.followup.send("Routine raid checks restored.")
                return
            if action != "disable" or not reason.strip():
                await interaction.followup.send("Provide a reason to disable routine checks.")
                return
            expiry = time.time() + hours * 3600
            self.exceptions[key] = {"expires": expiry, "channel": channel.id if channel else None}
            await self.report("Security exception enabled", f"Actor: {interaction.user.id} | {key} | Channel: {channel.id if channel else 'all'} | Expires: {int(expiry)} | Reason: {safe_alert_text(reason, 300)}")
            await interaction.followup.send(f"Routine checks relaxed until <t:{int(expiry)}:F>. Native AutoMod, critical raid protection and audit logging remain active. Restart restores defaults.")

    def reviewers(self, guild):
        # Both verified Delta founders (Cookie and GRAH), as configured in crew-operations.
        return FOUNDER_IDS

    async def report(self, title, description):
        log.info("%s: %s", title, description)
        await self.bot._send_server_log(title, description, color=0xC8102E)

    async def install_native(self, guild):
        if guild.id != self.guild_id:
            return
        log.info("Raid Guard alert icons: %s", ", ".join(f"{key}={alert_icon(guild, key)}" for key in ALERT_EMOJIS))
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
                # Discord permits only one spam/mention rule. Reuse existing rules without changing them.
                if match is None and trigger.type in {kinds.spam, kinds.mention_spam}:
                    existing_type = next((r for r in existing if r.trigger.type == trigger.type), None)
                    if existing_type is not None:
                        if existing_type.enabled:
                            self.native_ids.add(existing_type.id)
                            if trigger.type == kinds.mention_spam:
                                await self.native_day_timeout(guild, existing_type)
                            log.info("Raid Guard monitoring existing AutoMod rule %s", existing_type.name)
                        else:
                            log.warning("Existing AutoMod rule %s is disabled; runtime checks remain active", existing_type.name)
                        continue
                actions = [discord.AutoModRuleAction(custom_message="Delta Raid Guard blocked this message.")]
                try:
                    if match:
                        self.native_ids.add(match.id)
                        if not match.enabled:
                            match = await match.edit(enabled=True, reason="Enable Delta raid protection")
                        if trigger.type == kinds.mention_spam:
                            await self.native_day_timeout(guild, match)
                    else:
                        rule = await guild.create_automod_rule(name=name, event_type=discord.AutoModRuleEventType.message_send,
                                                             trigger=trigger, actions=actions, enabled=True,
                                                             reason="Delta maximum raid protection")
                        self.native_ids.add(rule.id)
                        if trigger.type == kinds.mention_spam:
                            await self.native_day_timeout(guild, rule)
                except discord.HTTPException as exc:
                    log.warning("Native raid rule %s unavailable: %s", name, exc)
            log.info("Raid Guard native rules active: %s/3 (runtime checks also enabled)", len(self.native_ids))

    async def review(self, guild, suspect, reason, *, case_key=None, evidence=None):
        if self.enforcement_exempt(suspect.id):
            return
        key = suspect.id if case_key is None else case_key
        if key in self.pending:
            return
        if case_key is None:
            if time.monotonic() - self.alerted.get(suspect.id, -1e9) < 300:
                return
            self.alerted[suspect.id] = time.monotonic()
        reviewers = self.reviewers(guild)
        view = RaidReview(self, guild, suspect, reason, reviewers, case_key=key, evidence=evidence)
        self.pending[key] = view
        content = security_format(suspect.id, str(suspect), reason, evidence, status=("Awaiting approval from Cookie or GRAH. Discord cannot ban the server owner." if suspect.id == guild.owner_id else "Awaiting approval from Cookie or GRAH."), guild=guild)
        for uid in reviewers:
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                message = await user.send(content, view=view, file=divider_file(), allowed_mentions=discord.AllowedMentions.none())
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

    async def native_day_timeout(self, guild, rule):
        """Preserve existing rule settings and alerts, adding pre-delivery block and native timeout."""
        if not guild.me.guild_permissions.moderate_members:
            log.warning("Native 24-hour timeout unavailable without Moderate Members")
            return
        types = discord.AutoModRuleActionType
        actions = list(rule.actions)
        block = next((a for a in actions if a.type == types.block_message), None)
        old = next((a for a in actions if a.type == types.timeout), None)
        if block is not None and old is not None and old.duration is not None and old.duration >= TIMEOUT:
            return
        actions = [a for a in actions if a.type != types.timeout]
        if block is None:
            actions.append(discord.AutoModRuleAction(custom_message="Delta Raid Guard blocked mention spam."))
        actions.append(discord.AutoModRuleAction(duration=max(TIMEOUT, old.duration) if old and old.duration else TIMEOUT))
        if len(actions) > 3:
            log.warning("Native mention rule has no action slot; bot timeout fallback remains active")
            return
        try:
            await rule.edit(actions=actions, reason="Delta Raid Guard: pre-send block and 24-hour mention raid timeout")
            log.info("Raid Guard native mention timeout configured for at least 24 hours")
        except discord.HTTPException as exc:
            log.warning("Native mention timeout configuration failed: %s", exc)

    async def apply_timeout(self, guild, member, reason):
        """Stop a confirmed offender immediately, with bounded retries and truthful status."""
        if not isinstance(member, discord.Member):
            return "Timeout unavailable: member not found."
        if member.id == guild.owner_id or member.id in self.reviewers(guild):
            return "Automatic timeout skipped for leadership; ban review remains available."
        now = time.monotonic()
        self.quarantine[member.id] = now + 60
        previous = self.containment.get(member.id)
        if previous is not None and now - previous[0] < 10:
            return previous[1]
        self.containment[member.id] = (now, "24-hour timeout requested; confirmation pending.")
        me = guild.me
        status = "Timeout unavailable: target hierarchy, Administrator, bot or missing permission."
        if me and me.guild_permissions.moderate_members and member.top_role < me.top_role and not member.guild_permissions.administrator and not member.bot:
            try:
                existing = member.timed_out_until
                if not member.is_timed_out() or existing is None or existing < discord.utils.utcnow() + TIMEOUT - timedelta(minutes=2):
                    await member.timeout(TIMEOUT, reason=f"Delta Raid Guard: {reason}")
                status = "24-hour timeout active (or a longer existing timeout retained)."
            except discord.HTTPException as exc:
                status = "24-hour timeout failed; Ownership must intervene."
                log.warning("Raid timeout failed for %s: %s", member.id, exc)
        self.containment[member.id] = (now, status)
        return status

    async def contain(self, guild, member, reason, evidence=None):
        # Reserve review only after the first timeout attempt completes, not while a concurrent callback is pending.
        if not isinstance(member, discord.Member) or self.enforcement_exempt(member.id):
            return
        prior = self.containment.get(member.id)
        if prior and time.monotonic()-prior[0] < 10 and "pending" in prior[1]:
            return
        status = await self.apply_timeout(guild, member, reason)
        await self.review(guild, member, f"{reason}\nContainment: {status}", evidence=evidence)

    async def security_notice(self, guild, key, title, description, *, actor=None, evidence=None, status=None):
        now = time.monotonic()
        self.security_alerts = {k: v for k, v in self.security_alerts.items() if now - v < 300}
        if key in self.security_alerts:
            return
        self.security_alerts[key] = now
        await self.report(title, description)
        for uid in self.reviewers(guild):
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                await user.send(security_format(getattr(actor, "id", None), str(actor or ""), title + ": " + description, evidence, voting=False, status=status, guild=guild), file=divider_file(), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as exc:
                log.warning("Security notice DM failed: %s", exc)

    async def on_native(self, execution):
        kinds = discord.AutoModRuleTriggerType
        trigger = execution.rule_trigger_type
        if execution.guild_id != self.guild_id or (execution.rule_id not in self.native_ids and trigger not in {kinds.spam, kinds.mention_spam}):
            return
        if execution.action.type != discord.AutoModRuleActionType.block_message:
            return
        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            return
        now = time.monotonic()
        if len(self.native_activity) > 1000:
            self.native_activity = {k: v for k, v in self.native_activity.items() if v and now-v[-1] < WINDOW}
        if self.enforcement_exempt(execution.user_id):
            return
        member = guild.get_member(execution.user_id)
        if (trigger == kinds.spam and self.routine_exempt(member, execution.user_id, getattr(execution, "channel_id", None))
                and not MASS_PING.search(getattr(execution, "content", "") or "") and not content_flood(getattr(execution, "content", "") or "")):
            return
        recent = self.native_activity.setdefault(execution.user_id, deque(maxlen=10))
        while recent and now-recent[0] >= WINDOW:
            recent.popleft()
        recent.append(now)
        content = getattr(execution, "content", "") or ""
        strong = bool(MASS_PING.search(content) or content_flood(content) or trigger == kinds.mention_spam or execution.rule_id in self.native_ids and trigger == kinds.keyword)
        if not strong and len(recent) < 2:
            return  # One ambiguous spam block stays an AutoMod block only.
        try:
            member = guild.get_member(execution.user_id) or await guild.fetch_member(execution.user_id)
        except discord.HTTPException:
            return
        await self.contain(guild, member, "Discord AutoMod blocked high-confidence or repeated raid-pattern messages", evidence=content)

    async def on_join(self, member):
        if member.guild.id != self.guild_id or member.bot or self.enforcement_exempt(member.id):
            return
        now = time.monotonic()
        while self.joins and now - self.joins[0][0] >= WINDOW:
            self.joins.popleft()
        self.joins.append((now, member))
        if len(self.joins) >= 5 and now >= self.raid_until:
            self.raid_until = now + 600
            await self.security_notice(member.guild, "join-surge", "Raid Guard — join surge",
                                       f"{len(self.joins)} joins in 60 seconds. Elevated message monitoring for 10 minutes; joins alone do not cause punishment.")
        elif len(self.joins) >= 5:
            self.raid_until = now + 600

    async def webhook_alert(self, guild, text):
        await self.report("Raid Guard — unauthorized webhook", text)
        for uid in self.reviewers(guild):
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                await user.send(text, file=divider_file(), allowed_mentions=discord.AllowedMentions.none())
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
        """Ban the audit-confirmed creator, purge recent messages and remove the webhook."""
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
        async def ban_creator():
            if not actor_id:
                return "Automatic ban not issued: creator could not be verified."
            if self.enforcement_exempt(actor_id):
                return "Automatic ban skipped: Ownership-approved enforcement exemption."
            if actor_id in {guild.owner_id, getattr(self.bot.user, "id", None)}:
                return "Automatic ban unavailable: Discord owner or bot account; immediate manual intervention required."
            try:
                await guild.ban(discord.Object(id=actor_id), delete_message_seconds=604800,
                                reason="Delta Raid Guard: audit-confirmed prohibited webhook creation")
                return f"{alert_icon(guild, 'CheckMark')} **User officially banned.** Automatic ban; seven-day message purge requested."
            except discord.HTTPException as exc:
                log.warning("Automatic webhook ban failed for %s: %s", actor_id, exc)
                return "Automatic ban failed; check Ban Members and role hierarchy. Immediate manual intervention required."
        ban_task = asyncio.create_task(ban_creator())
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
                messages = [message async for message in channel.history(limit=100) if message.webhook_id == target_id]
                await asyncio.gather(*(self.queue_delete(message) for message in messages))
            except discord.HTTPException as exc:
                log.warning("Webhook history unavailable: %s", exc)
        details = f"Unauthorized webhook creation (audit {entry.id}, webhook {target_id or 'unknown'}, removed: {removed})"
        status = await ban_task
        if self.enforcement_exempt(actor_id):
            await self.report("Raid Guard — exempt account webhook", f"Actor: {actor_id} | {details} | {status}")
        else:
            await self.webhook_alert(guild, security_format(actor_id, str(entry.user or actor_id), details, voting=False, status=status, guild=guild))

    async def on_audit(self, entry):
        """Flag privilege escalation and destructive bursts; no blind role undo or blanket lockdown."""
        if entry.action == discord.AuditLogAction.webhook_create:
            await self.on_webhook_create(entry)
            return
        actor = entry.user
        if actor is None or actor.id == getattr(self.bot.user, "id", None):
            return
        kind = entry.action.name
        target = getattr(entry.target, "id", "unknown")
        if self.enforcement_exempt(actor.id):
            # Preserve the server's normal audit trail without security review or punishment.
            return
        risky = privilege_changes(entry)
        if risky and (actor.id not in self.reviewers(entry.guild) or 'administrator' in risky):
            await self.security_notice(entry.guild, (actor.id, "privilege"), "Raid Guard — privilege escalation",
                                       f"Actor: {actor} ({actor.id}) | Target: {target}\nNew permissions: {', '.join(risky)}\nReview the audit log; no role changes were reverted.", actor=actor)
        if kind in {"bot_add", "automod_rule_delete", "auto_moderation_rule_delete"} or (kind in {"automod_rule_update", "auto_moderation_rule_update"} and actor.id not in self.reviewers(entry.guild)):
            await self.security_notice(entry.guild, (actor.id, kind), "Raid Guard — security configuration change",
                                       f"Actor: {actor} ({actor.id}) | Action: {kind} | Target: {target}", actor=actor)
        if kind == "guild_update":
            lowered = [name for name in ("verification_level", "explicit_content_filter", "mfa_level")
                       if getattr(getattr(entry.after, name, None), "value", 99) < getattr(getattr(entry.before, name, None), "value", 0)]
            if lowered:
                await self.security_notice(entry.guild, (actor.id, "weakened-security"), "Raid Guard — security level lowered",
                                           f"Actor: {actor} ({actor.id}) | Settings: {chr(44).join(lowered)}", actor=actor)
        if kind not in {"channel_delete", "role_delete", "ban", "kick", "member_prune", "bot_add", "automod_rule_delete", "auto_moderation_rule_delete"}:
            return
        now = time.monotonic()
        if len(self.audit_activity) >= 1000:
            self.audit_activity = {k: v for k, v in self.audit_activity.items() if v and now - v[-1][0] < WINDOW}
        actions = self.audit_activity.setdefault(actor.id, deque(maxlen=20))
        while actions and now - actions[0][0] >= WINDOW:
            actions.popleft()
        actions.append((now, kind))
        destructive = sum(a[1] in {"channel_delete", "role_delete", "automod_rule_delete", "auto_moderation_rule_delete"} for a in actions)
        if len(actions) == 4 or destructive == 2 and kind in {"channel_delete", "role_delete", "automod_rule_delete", "auto_moderation_rule_delete"}:
            await self.security_notice(entry.guild, (actor.id, "destructive"), "Raid Guard — destructive activity surge",
                                       f"Actor: {actor} ({actor.id}) | {len(actions)} destructive/moderation events in 60 seconds. No automatic role removal.", actor=actor)
            try:
                member = entry.guild.get_member(actor.id) or await entry.guild.fetch_member(actor.id)
            except discord.HTTPException:
                return
            # A moderation-only burst may be normal raid cleanup. Request manual review only when destructive changes occur.
            if destructive >= 2 or any(a[1] == "bot_add" for a in actions):
                await self.review(entry.guild, member, "Repeated destructive administrative actions in 60 seconds")

    async def queue_delete(self, message):
        # One short-lived worker per channel, batching only messages already identified as spam.
        self.bot._automod_deletions.add(message.id)
        if len(self.bot._automod_deletions) > 10000:
            self.bot._automod_deletions.pop()
        channel_id = message.channel.id
        self.delete_queues.setdefault(channel_id, {})[message.id] = message
        if channel_id not in self.delete_tasks:
            self.delete_tasks[channel_id] = asyncio.create_task(self.drain_deletions(channel_id))
        await asyncio.shield(self.delete_tasks[channel_id])

    async def drain_deletions(self, channel_id):
        pending = self.delete_queues[channel_id]
        try:
            while pending:
                await asyncio.sleep(0.1)
                batch = [pending.pop(key) for key in list(pending)[:100]]
                cutoff = discord.utils.utcnow() - timedelta(days=14)
                fresh = [m for m in batch if m.created_at > cutoff]
                if len(fresh) >= 2 and hasattr(fresh[0].channel, "delete_messages"):
                    try:
                        await fresh[0].channel.delete_messages(fresh, reason="Delta Raid Guard: confirmed spam")
                        ids = {m.id for m in fresh}
                        batch = [m for m in batch if m.id not in ids]
                    except discord.HTTPException as exc:
                        if exc.status == 429:
                            log.warning("Raid bulk deletion rate limited; allowing Discord REST client backoff: %s", exc)
                            await asyncio.sleep(max(2.0, float(getattr(exc.response, 'headers', {}).get('Retry-After', 2))))
                            try:
                                await fresh[0].channel.delete_messages(fresh, reason="Delta Raid Guard: confirmed spam")
                            except discord.HTTPException as retry:
                                log.warning("Raid bulk delete retry failed: %s", retry)
                            ids = {m.id for m in fresh}
                            batch = [m for m in batch if m.id not in ids]
                        else:
                            log.warning("Raid bulk deletion failed; trying individual deletions: %s", exc)
                for message in batch:
                    try:
                        await message.delete()
                    except discord.NotFound:
                        pass
                    except discord.HTTPException as exc:
                        self.bot._automod_deletions.discard(message.id)
                        log.warning("Raid deletion failed: %s", exc)
        finally:
            self.delete_queues.pop(channel_id, None)
            self.delete_tasks.pop(channel_id, None)

    async def inspect(self, message):
        guild = message.guild
        if guild is None or guild.id != self.guild_id or message.author.id == getattr(self.bot.user, "id", None):
            return False
        if not message.webhook_id and self.enforcement_exempt(message.author.id):
            return False
        # Native interaction responses are application-generated, not user-created webhooks.
        if message.webhook_id and not (getattr(message, "interaction_metadata", None) or getattr(message, "interaction", None)):
            await self.queue_delete(message)
            return True
        # Keep authorized integrations and normal bot traffic operational; inspect only obvious bot-content floods.
        if message.webhook_id or (message.author.bot and not content_flood(message.content)):
            return False
        now = time.monotonic()
        message_id = getattr(message, "id", None)
        if message_id is not None:
            fingerprint_now = normalized(message.content or "")
            previous = self.seen_messages.get(message_id)
            if previous is not None and previous[0] == fingerprint_now:
                return False
            self.seen_messages[message_id] = (fingerprint_now, now)
        if now - self.last_prune > WINDOW:
            self.last_prune = now
            self.seen_messages = {k: v for k, v in self.seen_messages.items() if now-v[1] < WINDOW}
            self.activity = {k: v for k, v in self.activity.items() if v and now - v[-1][0] < WINDOW}
            self.alerted = {k: v for k, v in self.alerted.items() if now - v < 600}
            self.campaigns = {k: v for k, v in self.campaigns.items() if v and now-v[-1][0] < 20}
            self.quarantine = {k: v for k, v in self.quarantine.items() if v > now}
            self.containment = {k: v for k, v in self.containment.items() if now-v[0] < 120}
            self.direct_mentions = {k: v for k, v in self.direct_mentions.items() if v and now-v[-1][0] < 15}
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
        reason = content_flood(message.content)
        if self.quarantine.get(author.id, 0) > now:
            reason = reason or "Continued messaging after raid detection"
        if message.mentions and not author.bot:
            mentions = self.direct_mentions.setdefault(author.id, deque(maxlen=30))
            while mentions and now-mentions[0][0] >= 15:
                mentions.popleft()
            # Distinct targets across separate messages detect rotating pings, without punishing one normal reply.
            mentions.append((now, {u.id for u in message.mentions}))
            if not trusted and len(mentions) >= 3 and len(set.union(*(row[1] for row in mentions))) >= 4:
                reason = reason or "Rapid rotating user mentions"
        # Coordinated copy/paste floods across accounts; don't penalize short greetings or routine bot notices.
        if len(text) >= 100 and not author.bot:
            campaign = self.campaigns.setdefault(text, deque(maxlen=20))
            while campaign and now-campaign[0][0] >= 20:
                campaign.popleft()
            campaign.append((now, author.id))
            if len({row[1] for row in campaign}) >= 3:
                reason = reason or "Coordinated long-message flood from multiple accounts"
        if reason:
            pass
        elif ping and (not trusted or prior_pings or len(message.role_mentions) > 1):
            reason = "Unauthorized or repeated mass/role ping within 60 seconds"
        elif len(message.mentions) + len(message.role_mentions) > 3:
            reason = "Excessive mentions"
        elif not self.routine_exempt(author, author.id, message.channel.id) and ((duplicates >= 3 and len(fingerprint) >= 20) or ratelimit >= 8 or len(entries) >= 20):
            reason = "Rapid or repeated message spam"
        elif len(message.attachments) >= 8 and ratelimit >= 3:
            reason = "Attachment flooding"
        elif (len(LINK.findall(text)) >= 5 and not trusted) or (INVITE.search(text) and not trusted):
            reason = "Invite/link spam"
        elif now < self.raid_until and getattr(message.author, "joined_at", None) is not None and (discord.utils.utcnow() - message.author.joined_at) < timedelta(minutes=15) and (duplicates >= 2 and len(fingerprint) >= 40):
            reason = "Suspicious message during active raid"
        if reason is None:
            return False
        # Schedule the timeout first and delete concurrently; DM/log delivery never delays containment.
        if isinstance(author, discord.Member):
            await asyncio.gather(self.contain(guild, author, reason, evidence=message.content), self.queue_delete(message))
        else:
            await self.queue_delete(message)
            await self.report("Raid Guard — webhook message", f"Deleted/attempted removal: {message.id}\nReason: {reason}")
        return True
