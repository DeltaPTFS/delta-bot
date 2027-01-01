"""
Delta Air Lines HelpDesk Discord Bot — production entry point.
Runtime behavior lives here; shared settings live in config.py.

Usage:
    python main.py

Requires a .env file with:
    DISCORD_TOKEN=your_bot_token_here
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
import re
import secrets
import subprocess
import threading
import time
import unicodedata
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from raid_guard import RaidGuard, divider_file

load_dotenv()

# Load interaction helpers explicitly; Python does not discover this local
# sitecustomize module automatically in every hosting/test startup mode.
import sitecustomize

from config import (
    ADMIN_ROLE_ID,
    BLUE_ARROW_EMOJI,
    BOT_VERSION,
    CHECKMARK_EMOJI,
    DELTA_BLUE,
    DELTA_RED,
    DISCORD_RECONNECT_DELAY,
    DIVIDER_URL,
    DM_TICKET_CATEGORY_MARKER,
    DM_TICKET_CLAIM_MARKER,
    DM_TICKET_OWNER_MARKER,
    DM_TICKET_SUPPORT_MARKER,
    FOOTER_TEXT,
    GUILD_ID,
    IDENTIFICATION_EMOJI,
    INVITE_URL,
    LOUNGE_CHANNEL_ID,
    MAILING_ADDRESS,
    MESSAGE_EMOJI,
    RATING_TIMEOUT,
    RELEASE_ANNOUNCEMENT_DELAY_SECONDS,
    SERVER_LOG_CHANNEL_ID,
    RIGHT_ARROW_EMOJI,
    STAFF_ROLE_ID,
    SUPPORT_EMOJI,
    TICKET_CATEGORY_ID,
    TICKET_CLOSE_DELAY,
    TICKET_CONFIG,
    TRANSCRIPT_CHANNEL_ID,
    UPDATE_CHANNEL_ID,
    WING_PIN_EMOJI,
)

# ════════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ════════════════════════════════════════════════════════════════════════════════

# Backward-compatible name used by earlier command permission checks.
BOT_COMMAND_ROLE_ID     = STAFF_ROLE_ID
EXECUTIVE_TICKET_ROLE_IDS = frozenset({1539005018240319581, 1539005018894508044})
# Updated from the authorized server's custom emoji collection in on_ready.
XMARK_EMOJI                = "❌"

# Serializes history-check-and-send operations within each ticket. Without this,
# two concurrent gateway deliveries can both check history before either copy is
# posted and then create duplicate embeds.
CUSTOMER_RELAY_LOCKS: dict[int, asyncio.Lock] = {}
FORMAT_REFERENCE_LOCK = asyncio.Lock()
FORMAT_REFERENCE_MARKER = "Delta Hiring Reference:"
HIRING_ACCEPTANCE_FORMATS = frozenset({"application_accepted", "application_accepted_hr"})
HIRING_OWNERS = frozenset({1263248306264608871, 874702650845843466})

DELTA_AD_MESSAGE = "## Delta Air Lines | SkyTeam\n\n-# 1021 N Outer Loop Rd, East Point, GA, 30344.\n\n> **Delta Air Lines,** based in [**Atlanta Georgia**](https://cdn.discordapp.com/attachments/888866871615574047/1541640215003795577/Delta_Airlines_Skipping_Class_1.png?ex=6a8e53d5&is=6a8d0255&hm=9c8bbca2a41879a3b587d4e5d74da57a7e4836a6e8810bbef912ca305dd3cfc2&) is **one** of the **largest airlines** in the **world.** With **over [5,000](https://cdn.discordapp.com/attachments/888866871615574047/1541640215829942303/Delta_Airlines_Skipping_Class.png?ex=6a8e53d5&is=6a8d0255&hm=d71e7ec744e953c758d36359954e7bc5d17d283432e6518063626ebb8dbb305f&) flights** operated daily. Positing itself as a **[premium focused global airline,](https://cdn.discordapp.com/attachments/1539005076436291685/1540977285128130680/Delta_Airlines_Banner_Bottom.png?ex=6a8de4ae&is=6a8c932e&hm=11e8e1128bf7f39587326d06955556507f4ce9c6f174573db9cb92a516c67784&)** Delta Air Lines aims at providing the **best experience possible** for all our customers. **From Expansion** to more than **300 destinations served** across the **globe,** come see what we can offer for [**yourself.**](https://discord.gg/u8GJF2br2M)"

PANEL_MESSAGE = """## <:DeltaLogo:1540927958116601980> Contact Us | <:SkyTeamLogo:1540927923618316359>
-# <:Blank:1540951736062312529> <:Connection:1540927881683669013>  1021 N Outer Loop Rd, East Point, GA, 30344.

> <:BArrow:1540951845147639809> **Have a question about our airline?** Or interested in **joining our team?** Contact Us and our **Delta Support Team** will offer **24/7 Customer Assistance,** ready to answer and solve **any Inquiry** you may have.

> <:RArrow:1540951788889575504> **Please Note:** Your support ticket will be handled directly within this **private DM conversation.** Our **Delta Support Team** will review your inquiry and respond to you here.\n>\n> **There is no need to join another channel or open multiple tickets.** Please provide clear details about your request, remain patient while awaiting assistance, and keep this conversation open until your issue has been resolved.

-# <:WingPinLogo:1540927847709802607> **Keep Climbing, Delta Air Lines.**

<:Support:1540927430179553321> **Select an Assistance Category**"""

SUPPORT_FORMATS_PATH = Path(__file__).with_name("support_formats.json")
with SUPPORT_FORMATS_PATH.open(encoding="utf-8") as format_file:
    # Resolve the standard-library loader at this exact use site. This keeps a
    # web conflict resolution from accidentally dropping a distant import and
    # producing a startup-time ``NameError: json is not defined`` on Render.
    _SUPPORT_FORMAT_DATA: dict[str, dict[str, str]] = __import__("json").load(format_file)

SUPPORT_FORMAT_LABELS: dict[str, str] = {
    key: value["label"] for key, value in _SUPPORT_FORMAT_DATA.items()
}
SUPPORT_FORMATS: dict[str, str] = {
    key: value["message"] for key, value in _SUPPORT_FORMAT_DATA.items()
}
CONNECTED_MESSAGE = SUPPORT_FORMATS["connected"]

MESSAGES_PATH = Path(__file__).with_name("messages.json")
with MESSAGES_PATH.open(encoding="utf-8") as messages_file:
    _MESSAGES: dict[str, str] = __import__("json").load(messages_file)
TICKET_CLAIMED_MESSAGE = _MESSAGES["ticket_claimed"]

AUTOMOD_TERMS_PATH = Path(__file__).with_name("automod_terms.json")
with AUTOMOD_TERMS_PATH.open(encoding="utf-8") as automod_file:
    AUTOMOD_TERMS: tuple[str, ...] = tuple(__import__("json").load(automod_file))

NON_MEMBER_MESSAGE = """# <:DeltaLogo:1540927958116601980> Delta Air Lines | Direct Messages <:SkyTeamLogo:1540927923618316359>

> <:BArrow:1540951845147639809> **Hey there! It looks like you're currently not in the Delta Air Lines server.**

If you'd like to join our community, click the **Join Delta Air Lines** button below to get started!

<:Support:1540927430179553321> **Need Assistance?**
If you'd like to contact our team or create a support ticket, click the **Create Ticket** button below.

<:WingPinLogo:1540927847709802607> **Keep Climbing, Delta Air Lines.**"""

DEPLOYMENT_NOTES_PATH = Path(__file__).with_name("deployment_notes.json")
RELEASE_UPDATE_MARKER = "Delta HelpDesk — Update"
DEPLOYMENT_SOURCE_MARKER = "Deployment ID:"


# ════════════════════════════════════════════════════════════════════════════════
# EMBEDS
# ════════════════════════════════════════════════════════════════════════════════

def _base_embed(title: str = "", description: str = "") -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=DELTA_RED)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def _set_brand_image(embed: discord.Embed, url: str) -> None:
    if url:
        embed.set_image(url=url)


def general_inquiries_welcome(member: discord.Member) -> discord.Embed:
    embed = _base_embed(
        title="<:Support:1540927430179553321>  General Inquiries | Support Ticket",
        description=(
            f"Welcome, {member.mention}! Thank you for reaching out to "
            "**Delta Air Lines Support**.\n\n"
            "A member of our General Support team has been notified and will "
            "be with you shortly.\n\n"
            "**Please provide as much detail as possible:**\n"
            "• Describe your question or concern clearly.\n"
            "• Attach any relevant screenshots, videos, or documents.\n"
            "• Include booking references, dates, or flight numbers if applicable.\n\n"
            "The more information you share, the faster our team can assist you."
        ),
    )
    embed.add_field(name="<:Connection:1540927881683669013> Mailing Address", value=MAILING_ADDRESS, inline=False)
    _set_brand_image(embed, DIVIDER_URL)
    return embed


def generic_ticket_welcome(member: discord.Member, label: str, emoji: str) -> discord.Embed:
    embed = _base_embed(
        title=f"{emoji}  {label} | Support Ticket",
        description=(
            f"Welcome, {member.mention}! Thank you for contacting "
            "**Delta Air Lines Support**.\n\n"
            "A member of our team will be with you shortly. "
            "Please describe your request in as much detail as possible "
            "and attach any supporting files.\n\n"
            "*We appreciate your patience and thank you for flying Delta.*"
        ),
    )
    embed.add_field(name="<:Connection:1540927881683669013> Mailing Address", value=MAILING_ADDRESS, inline=False)
    _set_brand_image(embed, DIVIDER_URL)
    return embed


def ticket_closed_dm(ticket_name: str) -> discord.Embed:
    embed = _base_embed(
        title=f"{CHECKMARK_EMOJI}  Ticket Closed",
        description=(
            f"Your support ticket **#{ticket_name}** has been successfully closed.\n\n"
            "Thank you for contacting **Delta Air Lines Support**. "
            "We hope we were able to assist you today. "
            "If you need further assistance, please don't hesitate to open a new ticket.\n\n"
            "*Delta Air Lines — Keep Climbing.*"
        ),
    )
    embed.add_field(name="<:Connection:1540927881683669013> Mailing Address", value=MAILING_ADDRESS, inline=False)
    _set_brand_image(embed, DIVIDER_URL)
    return embed


def ticket_closed_channel(delay_seconds: int = TICKET_CLOSE_DELAY) -> discord.Embed:
    countdown = f"in **{delay_seconds} seconds**" if delay_seconds else "now"
    embed = _base_embed(
        title=f"{CHECKMARK_EMOJI}  Ticket Closing",
        description=f"This ticket has been marked as **closed** and will be deleted {countdown}.\n\nThank you for contacting Delta Air Lines Support.",
    )
    _set_brand_image(embed, DIVIDER_URL)
    return embed


def already_open_ticket(channel: discord.TextChannel) -> discord.Embed:
    embed = _base_embed(
        title="<:RArrow:1540951788889575504>  Active Ticket Found",
        description=(
            f"You already have an open support ticket: {channel.mention}\n\n"
            "Please continue your conversation there. "
            "If you believe this is an error, contact a staff member."
        ),
    )
    return embed


def error_embed(message: str) -> discord.Embed:
    embed = discord.Embed(title=f"{XMARK_EMOJI}  Error", description=message, color=DELTA_RED)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def success_embed(message: str) -> discord.Embed:
    embed = discord.Embed(title=f"{CHECKMARK_EMOJI}  Success", description=message, color=DELTA_RED)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def connected_embed() -> discord.Embed:
    """Customer-facing connection notice used only when a ticket is opened."""
    return _base_embed(description=CONNECTED_MESSAGE)


def support_banner_file() -> discord.File:
    """Attach the user-supplied banner to each manual format notice."""
    path = Path(__file__).with_name("support-banner.png.b64")
    return discord.File(io.BytesIO(base64.b64decode(path.read_text(encoding="ascii"))),
                        filename="delta-support-banner.png")


def support_format_embed(format_key: str, reference: str | None = None) -> discord.Embed:
    """Build one of the customer-safe canned support notices."""
    try:
        message = SUPPORT_FORMATS[format_key]
    except KeyError as exc:
        raise ValueError(f"Unknown support format: {format_key}") from exc
    if "{reference}" in message:
        if reference is None or not re.fullmatch(r"[1-9][0-9]{4}", reference):
            raise ValueError("A valid five-digit hiring reference is required.")
        message = message.replace("{reference}", reference)
    return _base_embed(description=message)


async def format_hiring_reference(channel: discord.TextChannel, supplied: str | None = None) -> str:
    """Keep one reference on each open ticket; reuse the Crew hiring reference if supplied."""
    if supplied is not None and not re.fullmatch(r"[1-9][0-9]{4}", supplied):
        raise ValueError("The reference must contain five digits (10000–99999).")
    async with FORMAT_REFERENCE_LOCK:
        # Refresh the ticket in case another command has already saved a reference.
        current = await channel.guild.fetch_channel(channel.id)
        existing = get_topic_value(current.topic or "", FORMAT_REFERENCE_MARKER)
        if existing:
            if supplied and supplied != existing:
                raise ValueError("This ticket already has reference " + existing + ".")
            if not re.fullmatch(r"[1-9][0-9]{4}", existing):
                raise ValueError("This ticket has an invalid stored reference; contact Ownership.")
            return existing
        used = {get_topic_value(c.topic or "", FORMAT_REFERENCE_MARKER)
                for c in channel.guild.text_channels if c.id != channel.id}
        if supplied and supplied in used:
            raise ValueError("That reference is already assigned to another open ticket.")
        chosen = supplied
        if chosen is None:
            for _ in range(100):
                candidate = str(10000 + secrets.randbelow(90000))
                if candidate not in used:
                    chosen = candidate
                    break
        if chosen is None:
            raise ValueError("Unable to allocate a reference. Try again.")
        await current.edit(topic=set_topic_value(current.topic or "", FORMAT_REFERENCE_MARKER, chosen),
                           reason="Record hiring reference")
        return chosen


# ════════════════════════════════════════════════════════════════════════════════
# UTILITIES
# ════════════════════════════════════════════════════════════════════════════════

def is_staff(member: discord.Member) -> bool:
    return any(role.id == BOT_COMMAND_ROLE_ID or role.id in EXECUTIVE_TICKET_ROLE_IDS for role in member.roles)


def is_admin(member: discord.Member) -> bool:
    return any(role.id == ADMIN_ROLE_ID for role in member.roles)


def ticket_access_role_ids(category_key: str) -> set[int]:
    """Return the only roles granted access when a ticket channel is created."""
    if category_key == "partnership_requests":
        return {ADMIN_ROLE_ID}  # Founders only; no general staff or executive override.
    configured_role_id = TICKET_CONFIG[category_key]["role_id"]
    if category_key == "careers":
        return {configured_role_id, *EXECUTIVE_TICKET_ROLE_IDS}
    return {configured_role_id, STAFF_ROLE_ID, ADMIN_ROLE_ID, *EXECUTIVE_TICKET_ROLE_IDS}


def can_use_ticket_control(member: discord.Member) -> bool:
    """Keep the Careers/admin role out of the support control command."""
    return is_staff(member)


def delta_status_emoji(guild: discord.Guild | None, success: bool) -> str:
    """Resolve the server's Delta check/X emoji, with branded arrow fallbacks."""
    if success:
        return CHECKMARK_EMOJI
    preferred_names = (
        "deltax",
        "deltaxmark",
        "xmark",
        "crossmark",
        "x",
        "deltacross",
        "cross",
    )
    if guild is not None:
        emojis = {emoji.name.casefold(): emoji for emoji in guild.emojis}
        for name in preferred_names:
            if emoji := emojis.get(name):
                return str(emoji)
    return XMARK_EMOJI


def _git_output(*args: str) -> str | None:
    """Read local Git metadata without making startup depend on Git being present."""
    try:
        result = subprocess.run(
            ("git", *args),
            cwd=Path(__file__).resolve().parents[1],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def deployed_source() -> str:
    """Return the deployed commit SHA, or the clean fallback ``unknown``."""
    value = next(
        (
            os.getenv(name)
            for name in (
                "RAVEN_GIT_COMMIT",
                "RENDER_GIT_COMMIT",
                "RAILWAY_GIT_COMMIT_SHA",
                "GITHUB_SHA",
                "COMMIT_SHA",
            )
            if os.getenv(name)
        ),
        None,
    )
    return (value or _git_output("rev-parse", "HEAD") or "unknown")[:12]


def release_announcement_ready() -> bool:
    """Only an explicitly finalized release is allowed to announce.

    Ordinary pushes and version bumps must remain silent until the release
    notes are finalized in the last commit of the release.
    """
    try:
        with DEPLOYMENT_NOTES_PATH.open(encoding="utf-8") as notes_file:
            notes = __import__("json").load(notes_file)
    except (OSError, ValueError, TypeError) as exc:
        log.warning("Cannot read release readiness; announcement withheld: %s", exc)
        return False
    return (
        notes.get("announce_on_final_deployment") is True
        and notes.get("release_version") == BOT_VERSION
    )


def build_release_update_message() -> str:
    """Build the deployment announcement from deployment_notes.json.

    The visual format stays stable while the notes file supplies the content for
    each deployment. The deployed commit is included so operators can confirm
    exactly which revision reached the host.
    """
    try:
        with DEPLOYMENT_NOTES_PATH.open(encoding="utf-8") as notes_file:
            notes = __import__("json").load(notes_file)
    except (OSError, ValueError, TypeError) as exc:
        log.warning("Could not load deployment notes: %s", exc)
        notes = {
            "title": "System Update",
            "summary": "A new HelpDesk deployment is online.",
            "added": [],
            "changed": [],
            "removed": [],
        }

    changes: list[str] = []
    for item in notes.get("added", []):
        changes.append(f"- **Added:** {item}")
    for item in notes.get("changed", []):
        changes.append(f"- {item}")
    for item in notes.get("removed", []):
        changes.append(f"- **Removed:** {item}")
    if not changes:
        changes.append("- Deployment completed with no additional release notes.")

    history = notes.get("history", [])
    previous_updates = "\n\n## Previous Updates\n" + "\n".join(
        f"- **v{entry.get('version', '?')}** — {entry.get('summary', '')}"
        for entry in history
    ) if history else ""
    source = deployed_source()
    return (
        f"# <:DeltaLogo:1540927958116601980> Delta HelpDesk — Update {BOT_VERSION}\n\n"
        f"> <:BArrow:1540951845147639809> **{notes.get('title', 'System Update')}**\n\n"
        f"{notes.get('summary', 'The latest HelpDesk update has been deployed successfully.')}\n\n"
        "## What's New\n"
        + "\n".join(changes)
        + previous_updates
        + "\n\n## Current Status\n"
        "- HelpDesk Bot: **Operational**\n"
        "- Slash Commands: **Synced**\n"
        "- Ticket System: **Operational**\n"
        "- Discord Connection: **Connected**\n\n"
        f"-# {DEPLOYMENT_SOURCE_MARKER} `{source}`\n"
        "<:WingPinLogo:1540927847709802607> **Keep Climbing, Delta Air Lines.**"
    )


def deployed_branch() -> str:
    """Return the deployment branch when provided by the host or local Git."""
    value = next(
        (
            os.getenv(name)
            for name in (
                "RAVEN_GIT_BRANCH",
                "RENDER_GIT_BRANCH",
                "RAILWAY_GIT_BRANCH",
                "GITHUB_REF_NAME",
                "BRANCH_NAME",
            )
            if os.getenv(name)
        ),
        None,
    )
    return value or _git_output("branch", "--show-current") or "unknown"


def hosting_environment() -> str:
    """Identify common deployment hosts from their environment variables."""
    if any(name.startswith("RAVEN_") for name in os.environ) or os.getenv("RAVEN_HOST"):
        return "Raven Host"
    if os.getenv("RENDER") or os.getenv("RENDER_SERVICE_ID"):
        return "Render"
    if os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_PROJECT_ID"):
        return "Railway"
    if os.getenv("REPL_ID") or os.getenv("REPL_SLUG"):
        return "Replit"
    if os.getenv("GITHUB_ACTIONS"):
        return "GitHub Actions"
    return "unknown"


def format_uptime(seconds: float) -> str:
    """Format a monotonic duration for the staff status command."""
    total = max(0, int(seconds))
    days, remainder = divmod(total, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


_AUTOMOD_TRANSLATION = str.maketrans({
    "0": "o",
    "1": "i",
    "3": "e",
    "4": "a",
    "5": "s",
    "7": "t",
    "@": "a",
    "$": "s",
})


def normalize_automod_text(content: str) -> str:
    """Normalize common punctuation and substitutions before term matching."""
    normalized = unicodedata.normalize("NFKC", content).casefold().translate(_AUTOMOD_TRANSLATION)
    return " ".join(re.findall(r"[a-z]+", normalized))


def find_blocked_term(content: str) -> str | None:
    """Return the configured offensive term found in content, if any."""
    normalized_text = normalize_automod_text(content)
    normalized = f" {normalized_text} "
    tokens = normalized_text.split()
    for term in AUTOMOD_TERMS:
        candidate = normalize_automod_text(term)
        if candidate and f" {candidate} " in normalized:
            return term
        if " " not in candidate and len(candidate) > 1:
            width = len(candidate)
            if any(
                all(len(token) == 1 for token in tokens[start:start + width])
                and "".join(tokens[start:start + width]) == candidate
                for start in range(len(tokens) - width + 1)
            ):
                return term
    return None


def safe_log_text(content: str, limit: int = 1000) -> str:
    """Keep log fields readable and within Discord embed limits."""
    value = content or "*(no text content)*"
    return value if len(value) <= limit else f"{value[:limit - 3]}..."


def is_release_update_message(message: discord.Message, bot_user_id: int) -> bool:
    """Return whether a message is one of this bot's release announcements."""
    return message.author.id == bot_user_id and RELEASE_UPDATE_MARKER in message.content


def get_ticket_owner_id(channel: discord.TextChannel) -> int | None:
    """Return the ticket creator stored in the channel topic."""
    topic = channel.topic or ""
    owner_id = get_topic_value(topic, DM_TICKET_OWNER_MARKER)
    if owner_id is not None and owner_id.isdigit():
        return int(owner_id)

    # Retain compatibility with older ticket topics that only stored the owner ID.
    for part in topic.split():
        if part.isdigit():
            return int(part)
    return None


async def find_existing_ticket(
    guild: discord.Guild,
    user: discord.abc.Snowflake,
) -> discord.TextChannel | None:
    category = guild.get_channel(TICKET_CATEGORY_ID)
    if category is None or not isinstance(category, discord.CategoryChannel):
        return None
    for channel in category.channels:
        if isinstance(channel, discord.TextChannel):
            topic = channel.topic or ""
            if get_topic_value(topic, DM_TICKET_OWNER_MARKER) == str(user.id):
                return channel
    return None


def get_topic_value(topic: str, marker: str) -> str | None:
    """Return the value stored after a ticket topic marker."""
    for line in topic.splitlines():
        if line.startswith(marker):
            return line.removeprefix(marker).strip() or None
    return None


def set_topic_value(topic: str, marker: str, value: str | None) -> str:
    """Set or remove a ticket topic marker without disturbing other markers."""
    lines = [line for line in topic.splitlines() if not line.startswith(marker)]
    if value is not None:
        lines.append(f"{marker} {value}")
    return "\n".join(lines)


def get_ticket_support_ids(topic: str) -> set[int]:
    """Return support members explicitly added to a ticket topic."""
    value = get_topic_value(topic, DM_TICKET_SUPPORT_MARKER)
    if value is None:
        return set()
    return {int(item) for item in value.split(",") if item.strip().isdigit()}


def set_ticket_support_ids(topic: str, member_ids: set[int]) -> str:
    """Persist explicitly added support members in a restart-safe topic marker."""
    value = ",".join(str(member_id) for member_id in sorted(member_ids)) or None
    return set_topic_value(topic, DM_TICKET_SUPPORT_MARKER, value)


def is_ticket_channel(channel: discord.TextChannel) -> bool:
    """Return whether a channel is a live ticket created in the ticket category."""
    return (
        channel.category_id == TICKET_CATEGORY_ID
        and (
            get_topic_value(channel.topic or "", DM_TICKET_OWNER_MARKER) is not None
            or get_topic_value(channel.topic or "", DM_TICKET_CATEGORY_MARKER) is not None
        )
    )


def is_partnership_ticket(channel) -> bool:
    if isinstance(channel, discord.Thread):
        channel = channel.parent
    return isinstance(channel, discord.TextChannel) and (
        get_topic_value(channel.topic or "", DM_TICKET_CATEGORY_MARKER) == "partnership_requests"
        or (is_ticket_channel(channel) and channel.name.startswith("partnership-"))
    )


def can_access_partnership(member, channel) -> bool:
    return not is_partnership_ticket(channel) or (isinstance(member, discord.Member) and is_admin(member))


def partnership_overwrites(guild):
    founders = guild.get_role(ADMIN_ROLE_ID)
    if founders is None or guild.me is None:
        raise ValueError("Founder role or bot member is missing; partnership access cannot be secured.")
    return {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                             read_message_history=True, manage_channels=True,
                                             manage_permissions=True, manage_messages=True),
        founders: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                             read_message_history=True, manage_channels=True,
                                             manage_permissions=True, manage_messages=True),
    }


def toggle_ticket_claim(topic: str, member_id: int) -> tuple[str, bool]:
    """Return the next claim topic and whether this action is an unclaim.

    The topic is the only source of truth, so this remains restart-safe and can
    be applied repeatedly without relying on a particular button/view instance.
    """
    claimed_id = get_topic_value(topic, DM_TICKET_CLAIM_MARKER)
    if claimed_id is not None and claimed_id != str(member_id):
        raise ValueError("This ticket has already been claimed by another support agent.")
    unclaiming = claimed_id == str(member_id)
    next_claim = None if unclaiming else str(member_id)
    return set_topic_value(topic, DM_TICKET_CLAIM_MARKER, next_claim), unclaiming


async def create_dm_ticket_channel(
    guild: discord.Guild,
    user: discord.abc.User,
    category_key: str,
    prefix: str,
) -> discord.TextChannel:
    """Create a staff-only relay channel for a ticket opened in the bot's DMs."""
    category = guild.get_channel(TICKET_CATEGORY_ID)
    if not isinstance(category, discord.CategoryChannel):
        raise ValueError(f"Ticket category {TICKET_CATEGORY_ID} not found.")

    safe_name = "".join(c if c.isalnum() or c == "-" else "-" for c in user.name.lower())
    channel_name = f"{prefix}-{safe_name}"[:100]

    overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            manage_channels=True,
            read_message_history=True,
        ),
    }
    # Partnership tickets are restricted to Founders; executives retain other categories.
    for role_id in ticket_access_role_ids(category_key):
        role = guild.get_role(role_id)
        if role is None:
            continue
        overwrites[role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_channels=True,
            manage_permissions=True,
            manage_messages=True,
        )
    if category_key == "partnership_requests":
        overwrites = partnership_overwrites(guild)
    channel = await guild.create_text_channel(
        name=channel_name,
        category=category,  # type: ignore[arg-type]
        overwrites=overwrites,
        topic=(
            f"{DM_TICKET_OWNER_MARKER} {user.id}\n"
            f"{DM_TICKET_CATEGORY_MARKER} {category_key}"
        ),
        reason=f"DM HelpDesk ticket opened by {user} ({user.id})",
    )
    return channel


def can_close_ticket(member: discord.Member, channel: discord.TextChannel) -> bool:
    if is_partnership_ticket(channel):
        return is_admin(member)
    return is_staff(member) or is_admin(member) or get_ticket_owner_id(channel) == member.id


async def notify_ticket_owner(
    client: discord.Client,
    owner_id: str | None,
    title: str,
    message: str,
) -> None:
    """Send a ticket status update to the customer without breaking staff actions."""
    if owner_id is None or not owner_id.isdigit():
        return
    try:
        user = client.get_user(int(owner_id)) or await client.fetch_user(int(owner_id))
        await user.send(embed=_base_embed(title=title, description=message))
    except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
        log.warning("Could not notify DM ticket owner %s: %s", owner_id, exc)


async def send_embed_to_ticket_owner(
    client: discord.Client,
    channel: discord.TextChannel,
    embed: discord.Embed,
    *, banner: bool = False,
) -> bool:
    """Deliver a ticket command's full embed to the customer in DMs."""
    owner_id = get_topic_value(channel.topic or "", DM_TICKET_OWNER_MARKER)
    if owner_id is None or not owner_id.isdigit():
        return False
    try:
        user = client.get_user(int(owner_id)) or await client.fetch_user(int(owner_id))
        if banner:
            await user.send(embed=embed, file=support_banner_file(), allowed_mentions=discord.AllowedMentions.none())
        else:
            await user.send(embed=embed)
        return True
    except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
        log.warning("Could not deliver ticket command to owner %s: %s", owner_id, exc)
        return False


def relay_description(message: discord.Message) -> str:
    """Build safe relay text containing message content and attachment links."""
    parts = [message.content] if message.content else []
    parts.extend(f"<:Connection:1540927881683669013> [{attachment.filename}]({attachment.url})" for attachment in message.attachments)
    description = "\n".join(parts) or "*(No text content)*"
    return description if len(description) <= 4000 else f"{description[:3997]}..."


async def relay_customer_message(message: discord.Message, channel: discord.TextChannel) -> bool:
    """Relay a customer DM once, even if Discord dispatches it repeatedly."""
    embed = customer_response_embed(
        content=relay_description(message),
        customer_id=message.author.id,
        timestamp=message.created_at,
        author=message.author,
    )
    lock = CUSTOMER_RELAY_LOCKS.setdefault(channel.id, asyncio.Lock())
    async with lock:
        bot_member = channel.guild.me
        async for previous in channel.history(limit=20):
            if bot_member is None or previous.author.id != bot_member.id or not previous.embeds:
                continue
            prior = previous.embeds[0]
            if prior.description == embed.description and prior.timestamp == embed.timestamp:
                return False
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    # A reaction is only an acknowledgement. If Discord rate-limits or rejects
    # it, the already-delivered support message must not be treated as failed and
    # retried (which previously contributed to duplicate-looking behavior).
    try:
        await message.add_reaction(CHECKMARK_EMOJI)
    except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
        log.warning("Relayed DM %s but could not add CheckMark reaction: %s", message.id, exc)
    return True

def conversation_embed(
    content: str,
    customer_id: int | str,
    heading: str,
    timestamp: datetime | None = None,
    author: discord.abc.User | None = None,
    color: int = DELTA_RED,
) -> discord.Embed:
    """Build a ticket conversation embed with an explicit, non-replaced heading."""
    safe_content = content if len(content) <= 3500 else f"{content[:3497]}..."
    embed = discord.Embed(
        description=(
            f"{MESSAGE_EMOJI} **{heading}**\n\n"
            f"{safe_content}\n\n"
            f"{IDENTIFICATION_EMOJI} **Customer ID**\n"
            f"{customer_id}"
        ),
        color=color,
    )
    embed.set_footer(text=FOOTER_TEXT)
    if author is not None:
        embed.set_author(name=str(author), icon_url=author.display_avatar.url)
    embed.timestamp = timestamp
    return embed

def customer_response_embed(
    content: str,
    customer_id: int | str,
    timestamp: datetime | None = None,
    author: discord.abc.User | None = None,
) -> discord.Embed:
    """Build the customer-to-support ticket record."""
    return conversation_embed(
        content, customer_id, "Customer Response", timestamp, author
    )


def anonymous_support_reply_embed(
    content: str,
    timestamp: datetime | None = None,
) -> discord.Embed:
    """Build the branded reply shown in DMs without exposing staff identity."""
    safe_content = content if len(content) <= 4000 else f"{content[:3997]}..."
    embed = discord.Embed(
        description=f"{MESSAGE_EMOJI} **Delta Support Reply**\n\n{safe_content}",
        color=DELTA_BLUE,
    )
    embed.set_footer(text=FOOTER_TEXT)
    embed.timestamp = timestamp
    return embed


def attributed_staff_reply_embed(
    content: str,
    customer_id: int | str,
    author: discord.Member,
    timestamp: datetime | None = None,
) -> discord.Embed:
    """Build the private ticket record identifying the responding agent."""
    return conversation_embed(
        content,
        customer_id,
        author.display_name,
        timestamp,
        author,
        DELTA_BLUE,
    )


async def deliver_support_reply(
    client: discord.Client,
    owner_id: str,
    content: discord.Embed,
) -> discord.Message | None:
    """Deliver the anonymous branded reply and return its message for reply management."""
    try:
        user = client.get_user(int(owner_id)) or await client.fetch_user(int(owner_id))
        return await user.send(embed=content, allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
        log.warning("Could not relay support message to %s: %s", owner_id, exc)
        return None


async def open_dm_ticket(
    bot: "DeltaBot",
    user: discord.abc.User,
    category_key: str,
) -> tuple[discord.TextChannel, bool]:
    """Create and introduce a staff relay channel for a confirmed DM ticket."""
    category = bot.get_channel(TICKET_CATEGORY_ID)
    if not isinstance(category, discord.CategoryChannel):
        raise ValueError("The configured ticket category could not be found.")
    guild = category.guild
    existing = await find_existing_ticket(guild, user)
    if existing is not None:
        return existing, False

    cfg = TICKET_CONFIG[category_key]
    channel = await create_dm_ticket_channel(
        guild=guild,
        user=user,
        category_key=category_key,
        prefix=cfg["prefix"],
    )
    mention_ids = [ADMIN_ROLE_ID] if category_key == "partnership_requests" else [cfg["role_id"], *sorted(EXECUTIVE_TICKET_ROLE_IDS)]
    mentions = [
        role.mention
        for role_id in dict.fromkeys(mention_ids)
        if (role := guild.get_role(role_id)) is not None
    ]

    await channel.send(" ".join(mentions), allowed_mentions=discord.AllowedMentions(everyone=False, roles=True, users=False, replied_user=False))
    embed = _base_embed(
        title=f"{cfg['emoji']}  {cfg['label']} | Private DM Support",
        description=(
            f"A new private support request has been received from **{user}**.\n\n"
            "The customer will remain in the bot's direct messages. Messages they send "
            "will appear here automatically, and replies from the assigned agent will "
            "be delivered back to their DMs."
        ),
    )
    embed.add_field(name="Customer", value=f"{user} (`{user.id}`)", inline=True)
    embed.add_field(name="Department", value=cfg["label"], inline=True)
    instructions = [
        "1. **Claim the ticket** before handling the request.",
        "2. Use **`/reply send`** to respond to the customer through the ticket.",
        "3. Analyze the customer's request carefully and use the correct command or action.",
    ]
    if category_key == "general_inquiries":
        instructions.extend([
            "4. **SkyMiles sign-ups must be completed on the website.**",
            "5. If the SkyMiles website is down, ping <@1263248306264608871>.",
        ])
    elif category_key == "partnership_requests":
        instructions.append(
            "4. **Founders only:** Do not add or share this ticket with non-founders."
        )
    embed.add_field(
        name="Support Instructions",
        value="\n".join(instructions),
        inline=False,
    )
    _set_brand_image(embed, DIVIDER_URL)
    await channel.send(embed=embed, view=TicketActionView())
    return channel, True


# ════════════════════════════════════════════════════════════════════════════════
# TRANSCRIPT + FINALIZE HELPERS
# ════════════════════════════════════════════════════════════════════════════════

async def generate_transcript(channel: discord.TextChannel) -> str:
    """Fetch all messages and return them as a formatted string."""
    lines: list[str] = [
        f"═══════════════════════════════════════════════════════",
        f"  DELTA AIR LINES — TICKET TRANSCRIPT",
        f"  Channel : #{channel.name}",
        f"  ID      : {channel.id}",
        f"═══════════════════════════════════════════════════════\n",
    ]
    messages = [msg async for msg in channel.history(limit=None, oldest_first=True)]
    for msg in messages:
        ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        content = msg.content or ""
        if msg.embeds:
            for emb in msg.embeds:
                title = emb.title or ""
                desc  = emb.description or ""
                content += f"\n[EMBED] {title}\n{desc}"
        if msg.attachments:
            for att in msg.attachments:
                content += f"\n[ATTACHMENT] {att.url}"
        lines.append(f"[{ts}] {msg.author} ({msg.author.id}): {content}")
    return "\n".join(lines)


async def _resolve_ticket_close_logs(guild: discord.Guild) -> discord.TextChannel | None:
    """Prefer #server-logs for closure reports; preserve the legacy transcript archive if missing."""
    channel: discord.abc.GuildChannel | None = None
    if SERVER_LOG_CHANNEL_ID:
        channel = guild.get_channel(SERVER_LOG_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel):
            try:
                channel = await guild.fetch_channel(SERVER_LOG_CHANNEL_ID)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException, aiohttp.ClientError, OSError) as exc:
                log.warning("Cannot access configured #server-logs channel %s: %s", SERVER_LOG_CHANNEL_ID, exc)
                channel = None
    if not isinstance(channel, discord.TextChannel):
        channel = next(
            (candidate for candidate in guild.text_channels
             if candidate.name.casefold() == "server-logs"),
            None,
        )
    if isinstance(channel, discord.TextChannel):
        return channel

    log.warning("#server-logs unavailable in guild %s; attempting legacy transcript archive %s.",
                guild.id, TRANSCRIPT_CHANNEL_ID)
    channel = guild.get_channel(TRANSCRIPT_CHANNEL_ID)
    if isinstance(channel, discord.TextChannel):
        return channel
    try:
        fetched = await guild.fetch_channel(TRANSCRIPT_CHANNEL_ID)
        return fetched if isinstance(fetched, discord.TextChannel) else None
    except (discord.Forbidden, discord.NotFound, discord.HTTPException, aiohttp.ClientError, OSError) as exc:
        log.warning("No ticket closure archive channel available: %s", exc)
        return None


PARTNERSHIP_ARCHIVE_TOPIC = "Delta private partnership ticket archive"
PARTNERSHIP_ARCHIVE_LOCK = asyncio.Lock()


async def resolve_partnership_archive(guild):
    """Never attach partnership transcripts to the general server logging channel."""
    async with PARTNERSHIP_ARCHIVE_LOCK:
        try:
            desired = partnership_overwrites(guild)
            for channel in guild.text_channels:
                if channel.topic == PARTNERSHIP_ARCHIVE_TOPIC:
                    if channel.overwrites != desired:
                        await channel.edit(overwrites=desired, reason="Restrict partnership archive to Founders")
                    return channel
            return await guild.create_text_channel("partnership-archive", topic=PARTNERSHIP_ARCHIVE_TOPIC,
                                                   overwrites=desired, reason="Founder-only partnership transcripts")
        except (discord.HTTPException, ValueError) as exc:
            log.error("Private partnership archive unavailable; not posting transcript to general logs: %s", exc)
            return None


async def _archive_ticket(
    channel: discord.TextChannel,
    closer: discord.Member,
    reason: str,
    rating: int | None,
    transcript_record: dict[str, str] | None = None,
) -> discord.Message | None:
    """Generate and log the ticket transcript before deletion."""
    guild = channel.guild

    # Find ticket owner from topic
    owner_id = get_ticket_owner_id(channel)
    owner = guild.get_member(owner_id) if owner_id is not None else None

    # Generate transcript text
    transcript_text = await generate_transcript(channel)
    rating_line = f"{rating} / 5 {WING_PIN_EMOJI}" if rating is not None else "Awaiting customer rating (up to 15 days)"
    transcript_text += (
        f"\n\n═══════════════════════════════════════════════════════"
        f"\n  CLOSE REASON : {reason}"
        f"\n  RATING       : {rating_line}"
        f"\n  CLOSED BY    : {closer} ({closer.id})"
        f"\n═══════════════════════════════════════════════════════"
    )

    # Keep the archived transcript text for a rating submitted after the ticket disappears.
    filename = f"transcript-{channel.name}.txt"
    if transcript_record is not None:
        transcript_record["text"] = transcript_text
        transcript_record["filename"] = filename

    # Send one closure report and the full transcript attachment to #server-logs.
    log_channel = await resolve_partnership_archive(guild) if is_partnership_ticket(channel) else await _resolve_ticket_close_logs(guild)
    if isinstance(log_channel, discord.TextChannel):
        stars = WING_PIN_EMOJI * rating if rating else "—"
        log_embed = _base_embed(
            title=f"{CHECKMARK_EMOJI}  Ticket Closed | Transcript",
            description=(
                f"**Ticket:** #{channel.name} (`{channel.id}`)\n"
                f"**Customer:** {owner.mention if owner else (f'<@{owner_id}>' if owner_id else 'Unknown')}\n"
                f"**Closed by:** {closer.mention}\n"
                f"**Closure Reason:** {reason}\n"
                f"**Rating:** {stars} ({rating_line})\n"
                f"**Transcript:** Attached below as `{filename}`."
            ),
        )
        _set_brand_image(log_embed, DIVIDER_URL)
        file = discord.File(
            fp=__import__("io").BytesIO(transcript_text.encode("utf-8")),
            filename=filename,
        )
        try:
            return await log_channel.send(
                embed=log_embed, file=file,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException, aiohttp.ClientError, OSError) as exc:
            log.warning("Ticket transcript upload failed for %s: %s; retrying closure report without attachment.",
                        channel.id, exc)
            # The reason and rating must still be logged if the attachment cannot be uploaded.
            log_embed.description = (log_embed.description or "").replace(
                f"**Transcript:** Attached below as `{filename}`.",
                "**Transcript:** Attachment unavailable; see bot logs for the upload error.",
            )
            return await log_channel.send(
                embed=log_embed, allowed_mentions=discord.AllowedMentions.none(),
            )
    log.warning("Ticket %s closed but #server-logs and transcript archive were unavailable.", channel.id)
    return None

async def _finalize_ticket(
    channel: discord.TextChannel,
    closer: discord.Member,
    reason: str,
    rating: int | None,
    close_deadline: float | None = None,
    transcript_record: dict[str, str] | None = None,
) -> discord.Message | None:
    """Archive a ticket when possible, but always attempt to delete it."""
    archive_message: discord.Message | None = None
    try:
        archive_message = await _archive_ticket(channel, closer, reason, rating, transcript_record)
    except (discord.Forbidden, discord.HTTPException, aiohttp.ClientError, OSError) as exc:
        # A transcript/DM failure must not leave a channel stuck open.
        log.warning("Could not fully archive ticket %s: %s", channel.id, exc)
    finally:
        if close_deadline is not None:
            await asyncio.sleep(max(0, close_deadline - time.monotonic()))
        try:
            await channel.delete(reason=f"Ticket closed by {closer}: {reason}")
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException) as exc:
            log.error("Could not delete closed ticket %s: %s", channel.id, exc)
    return archive_message


# ════════════════════════════════════════════════════════════════════════════════
# MODALS
# ════════════════════════════════════════════════════════════════════════════════

TICKET_SCHEDULE_MARKER = "DELTA_SCHEDULED_CLOSE:"


def parse_close_duration(value: str) -> int:
    """Parse a duration like 30s, 10m, 2h, 1d; bare numbers are minutes."""
    match = re.fullmatch(r"\s*(\d{1,7})\s*([smhd]?)\s*", value.casefold())
    if not match:
        raise ValueError("Enter a duration such as 30s, 10m, 2h or 1d.")
    seconds = int(match.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "": 60}[match.group(2)]
    if not 5 <= seconds <= 7 * 86400:
        raise ValueError("Duration must be between 5 seconds and 7 days.")
    return seconds


def pack_ticket_close(deadline: int, closer_id: int, reason: str) -> str:
    payload = __import__("json").dumps([deadline, closer_id, reason], ensure_ascii=False).encode("utf-8")
    return __import__("base64").urlsafe_b64encode(payload).decode("ascii")


def unpack_ticket_close(marker: str) -> tuple[int, int, str]:
    deadline, closer_id, reason = __import__("json").loads(__import__("base64").urlsafe_b64decode(marker))
    if type(deadline) is not int or type(closer_id) is not int or not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError("Invalid scheduled closure record")
    return deadline, closer_id, reason


async def execute_ticket_close(bot, channel, closer, reason: str, *, interaction=None, private_response=True, delay_seconds=TICKET_CLOSE_DELAY, scheduled=False) -> None:
    """Use the same rating, transcript and deletion flow for immediate and scheduled closes."""
    if channel.id in bot._active_ticket_closes or (not scheduled and (channel.id in bot._scheduled_ticket_closes or channel.id in bot._scheduling_ticket_closes or get_topic_value(channel.topic or "", TICKET_SCHEDULE_MARKER))):
        if interaction is not None:
            await interaction.response.send_message(embed=error_embed("This ticket already has a closure in progress or scheduled."), ephemeral=True)
        return
    bot._active_ticket_closes.add(channel.id)
    try:
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.defer(ephemeral=private_response)
        owner_id = get_ticket_owner_id(channel)
        owner = channel.guild.get_member(owner_id) if owner_id is not None else None
        if owner is None and owner_id is not None:
            try:
                owner = await bot.fetch_user(owner_id)
            except discord.HTTPException:
                pass
        close_deadline = time.monotonic() + delay_seconds
        view = RatingView(owner_id=owner_id)
        dm_sent = False
        if owner is not None:
            rating_embed = _base_embed(
                title=f"{WING_PIN_EMOJI}  Rate Your Support Experience",
                description=(
                    f"Your support ticket **#{channel.name}** has been closed.\n\n"
                    f"**Reason:** {reason}\n\n"
                    "Please select a rating below. The buttons remain available for "
                    "**15 days**. If you need more help, you can open a new ticket.\n\n"
                    "*Thank you for contacting Delta Air Lines Support.*"
                ),
            )
            _set_brand_image(rating_embed, DIVIDER_URL)
            try:
                view.message = await owner.send(embed=rating_embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                dm_sent = True
            except discord.HTTPException as exc:
                log.warning("Ticket closure rating DM unavailable: %s", exc)
        try:
            await channel.send(embed=ticket_closed_channel(delay_seconds), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            log.warning("Could not send ticket closing notice: %s", exc)
        if interaction is not None:
            try:
                await interaction.followup.send(
                    embed=success_embed(
                        f"Ticket will close in {delay_seconds} seconds." + (" A rating request was sent by DM." if dm_sent else "")
                    ),
                    ephemeral=private_response,
                )
            except discord.HTTPException:
                pass
        await asyncio.sleep(max(0, close_deadline - time.monotonic()))
        view.archive_message = await _finalize_ticket(channel, closer, reason, rating=view.rating, transcript_record=view.archive_transcript)
    finally:
        bot._active_ticket_closes.discard(channel.id)


def start_scheduled_ticket_close(bot, channel: discord.TextChannel, marker: str) -> None:
    if channel.id in bot._scheduled_ticket_closes:
        return
    try:
        deadline, closer_id, reason = unpack_ticket_close(marker)
    except (ValueError, TypeError, UnicodeError, __import__("binascii").Error) as exc:
        log.warning("Ignoring invalid close schedule in ticket %s: %s", channel.id, exc)
        return

    async def run() -> None:
        try:
            await asyncio.sleep(max(0, deadline - time.time()))
            fresh = await channel.guild.fetch_channel(channel.id)
            if not isinstance(fresh, discord.TextChannel) or not is_ticket_channel(fresh) or get_topic_value(fresh.topic or "", TICKET_SCHEDULE_MARKER) != marker:
                return
            closer = fresh.guild.get_member(closer_id)
            if closer is None:
                try:
                    closer = await bot.fetch_user(closer_id)
                except discord.HTTPException:
                    # Preserve the original executor's identity even if they left Discord.
                    class FormerCloser:
                        id = closer_id
                        mention = f"<@{closer_id}>"
                        def __str__(self):
                            return f"Former staff ({self.id})"
                    closer = FormerCloser()
            await execute_ticket_close(bot, fresh, closer, reason, scheduled=True, delay_seconds=0)
        except discord.NotFound:
            pass
        except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
            log.warning("Scheduled ticket closure failed for %s; saved schedule can be retried on reconnect: %s", channel.id, exc)
        finally:
            bot._scheduled_ticket_closes.pop(channel.id, None)

    bot._scheduled_ticket_closes[channel.id] = asyncio.create_task(run())


async def schedule_ticket_close(interaction: discord.Interaction, channel: discord.TextChannel, closer: discord.Member, reason: str, seconds: int) -> None:
    bot = interaction.client
    if channel.id in bot._active_ticket_closes or channel.id in bot._scheduled_ticket_closes or channel.id in bot._scheduling_ticket_closes:
        await interaction.response.send_message(embed=error_embed("This ticket already has a closure in progress or scheduled."), ephemeral=True)
        return
    bot._scheduling_ticket_closes.add(channel.id)
    try:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        fresh = await channel.guild.fetch_channel(channel.id)
        if not isinstance(fresh, discord.TextChannel) or not is_ticket_channel(fresh):
            await interaction.followup.send(embed=error_embed("This is no longer an active ticket."), ephemeral=True)
            return
        if get_topic_value(fresh.topic or "", TICKET_SCHEDULE_MARKER):
            await interaction.followup.send(embed=error_embed("This ticket already has a scheduled closure."), ephemeral=True)
            return
        deadline = int(time.time()) + seconds
        marker = pack_ticket_close(deadline, closer.id, reason)
        topic = set_topic_value(fresh.topic or "", TICKET_SCHEDULE_MARKER, marker)
        if len(topic) > 1024:
            await interaction.followup.send(embed=error_embed("The reason and ticket metadata are too long. Please use a shorter reason."), ephemeral=True)
            return
        updated = await fresh.edit(topic=topic, reason=f"Ticket closure scheduled by {closer}")
        start_scheduled_ticket_close(bot, updated, marker)
        notice = f"This ticket is scheduled to close <t:{deadline}:R> (<t:{deadline}:F>).\n**Reason:** {reason}"
        try:
            await updated.send(embed=_base_embed(title="Ticket Closure Scheduled", description=notice), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            log.warning("Scheduled closure notice could not be posted: %s", exc)
        owner_id = get_ticket_owner_id(updated)
        await notify_ticket_owner(bot, str(owner_id) if owner_id is not None else None, "Ticket Closure Scheduled", notice)
        await interaction.followup.send(embed=success_embed(f"Ticket closure scheduled for <t:{deadline}:F>."), ephemeral=True)
    except discord.HTTPException as exc:
        log.warning("Could not schedule ticket closure: %s", exc)
        await interaction.followup.send(embed=error_embed("Could not complete the scheduling request. Check the ticket before retrying."), ephemeral=True)
    finally:
        bot._scheduling_ticket_closes.discard(channel.id)


class CloseReasonModal(discord.ui.Modal, title="Close Ticket — Delta Air Lines"):
    reason = discord.ui.TextInput(
        label="Reason for closing",
        placeholder="e.g. Issue resolved, No response from user...",
        style=discord.TextStyle.paragraph,
        max_length=500,
        required=True,
    )

    def __init__(self, channel: discord.TextChannel, closer: discord.Member, *, private_response: bool = True) -> None:
        super().__init__()
        self._channel = channel
        self._closer = closer
        self._private_response = private_response

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not can_access_partnership(interaction.user, self._channel):
            await interaction.response.send_message(embed=error_embed("Only Founders may close partnership tickets."), ephemeral=True)
            return
        reason = self.reason.value.strip()
        if not reason:
            await interaction.response.send_message(embed=error_embed("A reason is required to close the ticket."), ephemeral=True)
            return
        await execute_ticket_close(interaction.client, self._channel, self._closer, reason, interaction=interaction, private_response=self._private_response)

# ════════════════════════════════════════════════════════════════════════════════
# RATING VIEW
# ════════════════════════════════════════════════════════════════════════════════

class RatingView(discord.ui.View):
    """Star rating buttons kept in the ticket owner's single closure DM."""

    STARS = [
        ("1", 1, discord.ButtonStyle.secondary),
        ("2", 2, discord.ButtonStyle.secondary),
        ("3", 3, discord.ButtonStyle.secondary),
        ("4", 4, discord.ButtonStyle.success),
        ("5", 5, discord.ButtonStyle.success),
    ]

    def __init__(self, owner_id: int | None) -> None:
        super().__init__(timeout=RATING_TIMEOUT)
        self._owner_id = owner_id
        self._rated = False
        self.rating: int | None = None
        self.message: discord.Message | None = None
        self.archive_message: discord.Message | None = None
        self.archive_transcript: dict[str, str] = {}

        for label, value, style in self.STARS:
            button: discord.ui.Button = discord.ui.Button(
                label=label,
                emoji=WING_PIN_EMOJI,
                style=style,
                custom_id=f"delta:rating:{value}",
            )
            button.callback = self._make_callback(value)
            self.add_item(button)

    def _make_callback(self, stars: int):
        async def callback(interaction: discord.Interaction) -> None:
            if self._rated:
                await interaction.response.send_message(
                    embed=error_embed("This ticket has already been rated."),
                    ephemeral=True,
                )
                return

            if self._owner_id is None or interaction.user.id != self._owner_id:
                await interaction.response.send_message(
                    embed=error_embed("Only the ticket owner can submit a rating."),
                    ephemeral=True,
                )
                return

            self._rated = True
            self.rating = stars
            self.stop()
            confirm = _base_embed(
                title=f"{CHECKMARK_EMOJI}  Rating Submitted",
                description=(
                    f"Thank you! You rated your support experience **{stars} / 5 {WING_PIN_EMOJI}**.\n\n"
                    "*Delta Air Lines — Keep Climbing.*"
                ),
            )
            _set_brand_image(confirm, DIVIDER_URL)
            # Edit the existing closure embed instead of sending a second DM.
            await interaction.response.edit_message(embed=confirm, view=None)
            await self._update_archived_rating(stars)

        return callback

    async def _update_archived_rating(self, stars: int) -> None:
        """Keep the staff transcript rating in sync with a later DM rating."""
        # A member can click while the five-second close/archive task is still
        # running. Briefly wait for its message reference so that timing never
        # leaves the staff copy showing "No rating given".
        for _ in range(TICKET_CLOSE_DELAY * 2 + 2):
            if self.archive_message is not None:
                break
            await asyncio.sleep(0.5)
        if self.archive_message is None or not self.archive_message.embeds:
            return

        embed = self.archive_message.embeds[0]
        description = embed.description or ""
        lines = description.splitlines()
        rating_line = f"**Rating:** {WING_PIN_EMOJI * stars} ({stars} / 5 {WING_PIN_EMOJI})"
        for index, line in enumerate(lines):
            if line.startswith("**Rating:**"):
                lines[index] = rating_line
                break
        else:
            lines.append(rating_line)
        embed.description = "\n".join(lines)

        # Rewrite the rating within the attached transcript as well, when possible.
        transcript = self.archive_transcript.get("text")
        if transcript:
            updated = re.sub(
                r"(?m)^  RATING       :.*$",
                f"  RATING       : {stars} / 5 {WING_PIN_EMOJI}",
                transcript,
                count=1,
            )
            filename = self.archive_transcript.get("filename", "ticket-transcript.txt")
            file = discord.File(
                fp=__import__("io").BytesIO(updated.encode("utf-8")),
                filename=filename,
            )
            try:
                await self.archive_message.edit(embed=embed, attachments=[file])
                self.archive_transcript["text"] = updated
                return
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                log.warning("Could not replace archived ticket transcript with new rating: %s", exc)
        try:
            await self.archive_message.edit(embed=embed)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            log.warning("Could not update archived ticket rating: %s", exc)

    async def on_timeout(self) -> None:
        """Disable the buttons after 15 days without sending another DM."""
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.HTTPException):
                pass


# ════════════════════════════════════════════════════════════════════════════════
# VIEWS (UI COMPONENTS)
# ════════════════════════════════════════════════════════════════════════════════

class TicketActionView(discord.ui.View):
    """Persistent view with Claim/Unclaim and Close buttons attached to every ticket."""

    _claim_locks: dict[int, asyncio.Lock] = {}

    def __init__(self, claimed: bool = False) -> None:
        super().__init__(timeout=None)
        if claimed:
            self.claim_ticket.label = "Unclaim Ticket"
            self.claim_ticket.style = discord.ButtonStyle.secondary

    # ── Claim / Unclaim ────────────────────────────────────────────────────────────
    @discord.ui.button(
        label="Claim Ticket",
        emoji=SUPPORT_EMOJI,
        style=discord.ButtonStyle.primary,
        custom_id="delta:claim_ticket",
    )
    async def claim_ticket(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        member = interaction.user
        channel = interaction.channel
        if not isinstance(member, discord.Member) or not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("This button can only be used by support staff in a ticket channel."),
                ephemeral=True,
            )
            return

        if not can_access_partnership(member, channel) or not (is_staff(member) or (is_partnership_ticket(channel) and is_admin(member))):
            await interaction.response.send_message(
                embed=error_embed("Only authorized support staff or Founders may claim this ticket."),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        # Serialise claim changes per channel so two agents cannot claim the same
        # ticket at the same time. Fetch the channel before every change instead
        # of trusting Discord's local topic cache; a stale cached claim marker was
        # what prevented agents from reclaiming a ticket immediately after an
        # unclaim.
        lock = self._claim_locks.setdefault(channel.id, asyncio.Lock())
        async with lock:
            try:
                fresh_channel = await channel.guild.fetch_channel(channel.id)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                await interaction.followup.send(
                    embed=error_embed(f"I could not refresh this ticket: {exc}"),
                    ephemeral=True,
                )
                return
            if not isinstance(fresh_channel, discord.TextChannel):
                await interaction.followup.send(
                    embed=error_embed("This is no longer a valid ticket channel."),
                    ephemeral=True,
                )
                return

            topic = fresh_channel.topic or ""
            owner_id = get_topic_value(topic, DM_TICKET_OWNER_MARKER)
            try:
                new_topic, unclaiming = toggle_ticket_claim(topic, member.id)
            except ValueError as exc:
                await interaction.followup.send(
                    embed=error_embed(str(exc)),
                    ephemeral=True,
                )
                return
            fresh_channel = await fresh_channel.edit(
                topic=new_topic,
                reason=f"Ticket {'unclaimed' if unclaiming else 'claimed'} by {member}",
            )

        if unclaiming:
            await interaction.followup.send(
                embed=success_embed("You have unclaimed this ticket."), ephemeral=True
            )
            status_embed = _base_embed(
                title=f"{CHECKMARK_EMOJI}  Ticket Unclaimed",
                description=f"This ticket has been unclaimed by {member.mention}.",
            )
            owner_title = f"{CHECKMARK_EMOJI}  Support Agent Disconnected"
            owner_message = (
                "The support agent handling your ticket has unclaimed it. "
                "Another agent can now assist you."
            )
        else:
            await interaction.followup.send(
                embed=success_embed("You have claimed this ticket."), ephemeral=True
            )
            status_embed = _base_embed(
                title="<:Support:1540927430179553321>  Ticket Claimed",
                description=(
                    f"This ticket has been claimed by {member.mention}.\n\n"
                    "They will be assisting the customer through the DM relay."
                ),
            )
            if owner_id is not None and owner_id.isdigit():
                try:
                    owner = interaction.client.get_user(int(owner_id)) or await interaction.client.fetch_user(int(owner_id))
                    await owner.send(embed=_base_embed(description=TICKET_CLAIMED_MESSAGE))
                except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                    log.warning("Could not send claimed notice to ticket owner %s: %s", owner_id, exc)

        _set_brand_image(status_embed, DIVIDER_URL)
        await fresh_channel.send(embed=status_embed)

        log_title = "Ticket Unclaimed" if unclaiming else "Ticket Claimed"
        log_description = (
            f"**Ticket:** {fresh_channel.mention} (`{fresh_channel.id}`)\n"
            f"**Support:** {member.mention}\n"
            f"**Support ID:** `{member.id}`"
        )
        if owner_id is not None:
            log_description += f"\n**Customer ID:** `{owner_id}`"
        await interaction.client._send_server_log(
            log_title,
            log_description,
            color=DELTA_RED if unclaiming else DELTA_BLUE,
        )

        if interaction.message is not None:
            await interaction.message.edit(view=TicketActionView(claimed=not unclaiming))
        if unclaiming:
            await notify_ticket_owner(interaction.client, owner_id, owner_title, owner_message)

    # ── Close ──────────────────────────────────────────────────────────────────────
    @discord.ui.button(
        label="Close Ticket",
        emoji=RIGHT_ARROW_EMOJI,
        style=discord.ButtonStyle.danger,
        custom_id="delta:close_ticket",
    )
    async def close_ticket(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        channel = interaction.channel
        member  = interaction.user

        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("This button can only be used inside a ticket channel."),
                ephemeral=True,
            )
            return

        if not isinstance(member, discord.Member):
            await interaction.response.send_message(
                embed=error_embed("Unable to verify your permissions."),
                ephemeral=True,
            )
            return

        if not can_close_ticket(member, channel):
            await interaction.response.send_message(
                embed=error_embed("You do not have permission to close this ticket."),
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(
            CloseReasonModal(channel, member, private_response=True)
        )


# Keep old name as alias so existing persistent views still resolve
CloseTicketButton = TicketActionView


class AssistanceSelect(discord.ui.Select):
    def __init__(self, bot: "DeltaBot", user_id: int) -> None:
        self.bot = bot
        self.user_id = user_id
        options = [
            discord.SelectOption(
                label=cfg["label"],
                value=key,
                emoji=cfg["emoji"],
                description=cfg["description"],
            )
            for key, cfg in TICKET_CONFIG.items()
        ]
        super().__init__(
            placeholder="Select an Assistance Category",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="delta:assistance_select",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self._handle_selection(interaction)
        except Exception:
            log.exception(
                "DM assistance dropdown failed for user %s (interaction %s).",
                interaction.user.id,
                interaction.id,
            )
            try:
                sender = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
                await sender(embed=error_embed("I could not open your ticket. Please try again."))
            except discord.HTTPException:
                log.exception("Could not send the DM dropdown failure response for interaction %s.", interaction.id)

    async def _handle_selection(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()

        user = interaction.user
        if user.id != self.user_id:
            await interaction.followup.send(
                embed=error_embed("This assistance panel belongs to another user."),
            )
            return

        category = self.bot.get_channel(TICKET_CATEGORY_ID)
        if not isinstance(category, discord.CategoryChannel):
            await interaction.followup.send(embed=error_embed("I could not connect your ticket just now. Please try again shortly."))
            return
        guild = category.guild

        selected_key = self.values[0]

        # Discord keeps a user's last selection highlighted unless the source
        # message is refreshed. Replace the view immediately so this member can
        # select the same category again after their ticket is closed.
        if interaction.message is not None:
            try:
                await interaction.message.edit(view=DMAssistancePanelView(self.bot, user.id))
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                log.warning("Unable to reset assistance dropdown on message %s", interaction.message.id)

        try:
            _, created = await open_dm_ticket(self.bot, user, selected_key)
        except Exception as exc:
            log.exception(
                "Could not open DM assistance ticket for user %s in category %s.",
                user.id,
                selected_key,
            )
            self.bot._dm_prompted_users.discard(user.id)
            await interaction.followup.send(
                embed=error_embed(f"Failed to create your ticket: {exc}"),
            )
            return

        self.bot._dm_prompted_users.discard(user.id)
        if created:
            await interaction.followup.send(embed=connected_embed())
        else:
            await interaction.followup.send(
                embed=success_embed("You are still connected to your existing support ticket. Send your next message here and I will forward it to the same ticket."),
            )


class DMAssistancePanelView(discord.ui.View):
    def __init__(self, bot: "DeltaBot", user_id: int) -> None:
        super().__init__(timeout=600)
        self.bot = bot
        self.user_id = user_id
        self.add_item(AssistanceSelect(bot, user_id))

    async def on_timeout(self) -> None:
        self.bot._dm_prompted_users.discard(self.user_id)


class ServerAssistanceSelect(discord.ui.Select):
    """Public panel selector that immediately opens or reuses a DM ticket."""

    def __init__(self, bot: "DeltaBot") -> None:
        self.bot = bot
        options = [
            discord.SelectOption(
                label=cfg["label"],
                value=key,
                emoji=cfg["emoji"],
                description=cfg["description"],
            )
            for key, cfg in TICKET_CONFIG.items()
        ]
        super().__init__(
            placeholder="Select an Assistance Category",
            options=options,
            custom_id="delta:server_assistance_select",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self._handle_selection(interaction)
        except Exception:
            log.exception(
                "Server assistance dropdown failed for user %s (interaction %s).",
                interaction.user.id,
                interaction.id,
            )
            try:
                sender = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
                await sender(
                    embed=error_embed("I could not open your ticket. Please try again."),
                    ephemeral=True,
                )
            except discord.HTTPException:
                log.exception("Could not send the server dropdown failure response for interaction %s.", interaction.id)

    async def _handle_selection(self, interaction: discord.Interaction) -> None:
        selected_key = self.values[0]
        cfg = TICKET_CONFIG[selected_key]
        await interaction.response.defer(ephemeral=True)
        try:
            # Confirm that DMs are open before creating the private staff channel,
            # then replace this temporary line with the final connection notice.
            dm_message = await interaction.user.send("Connecting you to Delta Support...")
        except discord.Forbidden:
            await interaction.followup.send(
                embed=error_embed("I could not send you a DM. Enable direct messages from this server and try again."),
                ephemeral=True,
            )
            return
        try:
            _, created = await open_dm_ticket(self.bot, interaction.user, selected_key)
            notice = connected_embed() if created else success_embed(
                "You are still connected to your existing support ticket. Send your message here and it will go to the same support team."
            )
            await dm_message.edit(content=None, embed=notice)
        except (discord.HTTPException, ValueError) as exc:
            log.exception(
                "Could not open server assistance ticket for user %s in category %s.",
                interaction.user.id,
                selected_key,
            )
            try:
                await dm_message.edit(content="Delta Support could not open your ticket. Please try again.")
            except discord.HTTPException:
                pass
            await interaction.followup.send(
                embed=error_embed(f"The ticket could not be opened: {exc}"), ephemeral=True
            )
            return

        await interaction.followup.send(
            embed=success_embed(
                f"Support is ready in your DMs for your **{cfg['label']}** request."
            ),
            ephemeral=True,
        )
        if interaction.message is not None:
            try:
                await interaction.message.edit(view=ServerAssistancePanelView(self.bot))
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass


class ServerAssistancePanelView(discord.ui.View):
    def __init__(self, bot: "DeltaBot") -> None:
        super().__init__(timeout=None)
        self.add_item(ServerAssistanceSelect(bot))


class NonMemberView(discord.ui.View):
    """Actions shown to people who DM the bot before joining the server."""

    def __init__(self, bot: "DeltaBot", user_id: int) -> None:
        super().__init__(timeout=600)
        self.bot = bot
        self.user_id = user_id
        def named_emoji(name: str) -> discord.Emoji | None:
            return next((emoji for emoji in bot.emojis if emoji.name == name), None)

        join = discord.ui.Button(
            label="Join Delta Air Lines",
            style=discord.ButtonStyle.link,
            url=INVITE_URL,
            emoji=named_emoji("ExternalLink~1") or named_emoji("ExternalLink"),
        )
        self.add_item(join)
        self.create_ticket.emoji = named_emoji("Ticket~1") or named_emoji("Ticket")

    @discord.ui.button(
        label="Create Ticket",
        style=discord.ButtonStyle.success,
    )
    async def create_ticket(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This button belongs to another user.")
            return
        await interaction.response.send_message(
            "Please join Delta Air Lines first. Once you have joined, press this button again or DM me to create a ticket.",
            view=NonMemberView(self.bot, self.user_id),
        )


# ════════════════════════════════════════════════════════════════════════════════
# SLASH COMMANDS
# ════════════════════════════════════════════════════════════════════════════════

def staff_only() -> app_commands.check:
    async def predicate(interaction: discord.Interaction) -> bool:
        member = interaction.user
        if not isinstance(member, discord.Member):
            return False
        bot = interaction.client
        restriction = getattr(bot, "ticket_restrictions", {}).get(member.id)
        if restriction is not None:
            kind, expires_at = restriction
            if expires_at is None or expires_at > time.time():
                return False
            bot.ticket_restrictions.pop(member.id, None)
        return is_staff(member) or is_admin(member)
    return app_commands.check(predicate)


def admin_only() -> app_commands.check:
    async def predicate(interaction: discord.Interaction) -> bool:
        return isinstance(interaction.user, discord.Member) and is_admin(interaction.user)
    return app_commands.check(predicate)


def ticket_control_only() -> app_commands.check:
    async def predicate(interaction: discord.Interaction) -> bool:
        member = interaction.user
        if not isinstance(member, discord.Member) or not (can_use_ticket_control(member) or (is_partnership_ticket(interaction.channel) and is_admin(member))):
            return False
        restriction = getattr(interaction.client, "ticket_restrictions", {}).get(member.id)
        if restriction is None:
            return True
        _, expires_at = restriction
        if expires_at is None or expires_at > time.time():
            return False
        interaction.client.ticket_restrictions.pop(member.id, None)
        return True
    return app_commands.check(predicate)


def register_commands(tree: app_commands.CommandTree) -> None:
    # Clear commands owned by this module before rebuilding the tree. This makes
    # registration safe if startup is retried or the tree was populated earlier,
    # instead of letting CommandAlreadyRegistered terminate the deployment.
    for command_name in (
        "assistance",
        "ad",
        "panel",
        "hr",
        "leadership",
        "close",
        "claim",
        "purge",
        "newsletter",
        "unclaim",
        "reply",
        "connected",
        "unavailable",
        "format",
        "resolved",
        "revoke",
        "ticket",
        "tickets",
        "version",
        "authentication-control",
        "economy",
        "skymiles",
    ):
        tree.remove_command(command_name, type=discord.AppCommandType.chat_input)

    @tree.command(name="purge", description="Delete messages in a channel without changing its permissions.")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.describe(
        channel="The text channel to clear.",
        amount="Number of recent messages to delete (default: 100).",
        all_messages="Delete the entire existing message history, including pinned messages.",
    )
    async def purge(
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        amount: app_commands.Range[int, 1, 1000] | None = None,
        all_messages: bool = False,
    ) -> None:
        guild = interaction.guild
        member = interaction.user
        if (
            guild is None
            or guild.id != GUILD_ID
            or channel.guild.id != guild.id
            or not isinstance(member, discord.Member)
        ):
            await interaction.response.send_message(
                embed=error_embed("Use this command in the Delta main server."),
                ephemeral=True,
            )
            return
        permissions = channel.permissions_for(member)
        if not (permissions.view_channel and permissions.read_message_history and permissions.manage_messages):
            await interaction.response.send_message(
                embed=error_embed("You need View Channel, Read Message History and Manage Messages in the selected channel."),
                ephemeral=True,
            )
            return
        bot_member = guild.me
        if bot_member is None:
            await interaction.response.send_message(embed=error_embed("Bot membership is unavailable."), ephemeral=True)
            return
        bot_permissions = channel.permissions_for(bot_member)
        if not (bot_permissions.view_channel and bot_permissions.read_message_history and bot_permissions.manage_messages):
            await interaction.response.send_message(
                embed=error_embed("I need View Channel, Read Message History and Manage Messages in the selected channel."),
                ephemeral=True,
            )
            return
        if all_messages and amount is not None:
            await interaction.response.send_message(
                embed=error_embed("Choose either an amount or all_messages, not both."),
                ephemeral=True,
            )
            return
        active = interaction.client._active_purges
        if channel.id in active:
            await interaction.response.send_message(embed=error_embed("A purge is already running in that channel."), ephemeral=True)
            return
        active.add(channel.id)
        try:
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True)
            # Only message endpoints are used. The channel, its permission overwrites,
            # category, topic and ID are never modified. Discord.py falls back to
            # individual deletions for messages too old for bulk deletion.
            deleted = await channel.purge(
                limit=None if all_messages else (amount if amount is not None else 100),
                before=interaction.created_at,
                reason=f"/purge requested by {member} ({member.id})",
            )
            log.info("Purge completed: channel=%s moderator=%s count=%s", channel.id, member.id, len(deleted))
            if not interaction.is_expired():
                await interaction.followup.send(
                    embed=success_embed(f"Deleted **{len(deleted)}** message(s) from {channel.mention}. Channel permissions remain unchanged."),
                    ephemeral=True,
                )
        except discord.HTTPException as exc:
            log.warning("Purge interrupted: channel=%s moderator=%s error=%s", channel.id, member.id, exc)
            if not interaction.is_expired():
                await interaction.followup.send(
                    embed=error_embed("The purge could not finish. Some messages may already have been deleted. The channel and its permissions were not changed."),
                    ephemeral=True,
                )
        finally:
            active.discard(channel.id)

    @tree.command(name="claim", description="Claim the current support ticket.")
    @ticket_control_only()
    async def claim(interaction: discord.Interaction) -> None:
        await sitecustomize._run_claim_action(interaction, source="/claim")

    @tree.command(name="unclaim", description="Release your claim on the current support ticket.")
    @ticket_control_only()
    async def unclaim(interaction: discord.Interaction) -> None:
        await sitecustomize._run_claim_action(interaction, unclaim=True, source="/unclaim")

    @tree.command(name="close", description="Close the current ticket now or after a specified duration.")
    @ticket_control_only()
    @app_commands.describe(reason="Required reason for closing the ticket.", time="True to schedule closure; false to close now.", duration="Required when time is true (e.g. 30s, 10m, 2h, 1d).")
    async def close(
        interaction: discord.Interaction,
        reason: app_commands.Range[str, 1, 500],
        time: bool = False,
        duration: str | None = None,
    ) -> None:
        channel = interaction.channel
        member = interaction.user
        if (
            not isinstance(channel, discord.TextChannel)
            or not isinstance(member, discord.Member)
            or not is_ticket_channel(channel)
            or interaction.guild_id != GUILD_ID
        ):
            await interaction.response.send_message(embed=error_embed("Use `/close` inside a customer ticket channel."), ephemeral=True)
            return
        reason = reason.strip()
        if not reason:
            await interaction.response.send_message(embed=error_embed("A closure reason is required."), ephemeral=True)
            return
        if time:
            try:
                seconds = parse_close_duration(duration or "")
            except ValueError as exc:
                await interaction.response.send_message(embed=error_embed(str(exc)), ephemeral=True)
                return
            await schedule_ticket_close(interaction, channel, member, reason, seconds)
        elif duration is not None:
            await interaction.response.send_message(embed=error_embed("Set time to True when providing a duration."), ephemeral=True)
        else:
            await execute_ticket_close(interaction.client, channel, member, reason, interaction=interaction)

    @tree.command(
        name="panel",
        description="Post the Assistance Panel with your chosen top and bottom banners.",
    )
    @staff_only()
    @app_commands.describe(
        top_banner="The image to display above the panel message.",
        bottom_banner="The image to display below the message and above the dropdown.",
    )
    async def panel(
        interaction: discord.Interaction,
        top_banner: discord.Attachment,
        bottom_banner: discord.Attachment,
    ) -> None:
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("The Assistance Panel can only be posted in a server text channel."),
                ephemeral=True,
            )
            return
        if any(
            attachment.content_type is not None
            and not attachment.content_type.startswith("image/")
            for attachment in (top_banner, bottom_banner)
        ):
            await interaction.response.send_message(
                embed=error_embed("Both banner attachments must be image files."),
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            banner, bottom = await asyncio.gather(top_banner.to_file(), bottom_banner.to_file())
            await interaction.channel.send(file=banner)
            await interaction.channel.send(PANEL_MESSAGE)
            await interaction.channel.send(
                file=bottom,
                view=ServerAssistancePanelView(interaction.client),
            )
        except (discord.HTTPException, ValueError) as exc:
            log.error("Could not post the Assistance Panel assets: %s", exc)
            await interaction.followup.send(
                embed=error_embed("The Assistance Panel images could not be loaded. Please try again."),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            embed=success_embed("The private DM Assistance Panel was posted successfully."),
            ephemeral=True,
        )

    @tree.command(name="newsletter", description="DM a newsletter to server members or members of a selected role.")
    @app_commands.guild_only()
    @app_commands.describe(message="Newsletter message (up to 2,000 characters).", role="Optional recipient role; leave blank to send to all members.")
    async def newsletter(
        interaction: discord.Interaction,
        message: app_commands.Range[str, 1, 2000],
        role: discord.Role | None = None,
    ) -> None:
        guild = interaction.guild
        caller = interaction.user
        if guild is None or guild.id != GUILD_ID or not isinstance(caller, discord.Member) or not any(r.id == 1539005297417519205 for r in caller.roles):
            await interaction.response.send_message(embed=error_embed("Only Delta Founders can send newsletters."), ephemeral=True)
            return
        content = message.strip()
        if not content or (role is not None and role.guild.id != guild.id):
            await interaction.response.send_message(embed=error_embed("Enter a message and, optionally, a role from this server."), ephemeral=True)
            return
        bot = interaction.client
        if bot._newsletter_running:
            await interaction.response.send_message(embed=error_embed("A newsletter is already being delivered. Please wait."), ephemeral=True)
            return
        bot._newsletter_running = True
        delivered = failed = 0
        audience = role.mention if role is not None else "All non-bot members"
        status = "Complete"
        try:
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True)
            await interaction.edit_original_response(content="Newsletter delivery started. A private server-log summary will be recorded when it finishes.")
            async for member in guild.fetch_members(limit=None):
                if member.bot or (role is not None and role.id != guild.id and member.get_role(role.id) is None):
                    continue
                try:
                    await member.send(content, allowed_mentions=discord.AllowedMentions.none())
                    delivered += 1
                except discord.HTTPException:
                    failed += 1
                await asyncio.sleep(1)
        except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
            status = "Interrupted"
            log.warning("Newsletter interrupted: %s", exc)
        finally:
            summary = (
                f"**Audience:** {audience}\n**Delivered:** {delivered}\n"
                f"**Failed / DMs unavailable:** {failed}\n**Executed by:** {caller.mention} (`{caller.id}`)"
            )
            log.info("Newsletter %s: %s, delivered=%s failed=%s actor=%s", status, audience, delivered, failed, caller.id)
            try:
                await bot._send_server_log(f"Newsletter Delivery {status}", summary)
                if not interaction.is_expired():
                    await interaction.edit_original_response(content=None, embed=_base_embed(title=f"Newsletter Delivery {status}", description=summary), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException as exc:
                log.warning("Newsletter completion response unavailable: %s", exc)
            finally:
                bot._newsletter_running = False

    @tree.command(name="ad", description="Post the Delta Air Lines advertisement as a regular message.")
    @staff_only()
    async def ad(interaction: discord.Interaction) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                "This command must be used in a server text channel.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await channel.send(
                DELTA_AD_MESSAGE,
                allowed_mentions=discord.AllowedMentions.none(),
                suppress_embeds=True,
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            log.warning("Could not post /ad in channel %s: %s", channel.id, exc)
            await interaction.followup.send(
                "I couldn't post the ad here. Check my Send Messages permission.", ephemeral=True
            )
            return
        await interaction.followup.send("Advertisement posted.", ephemeral=True)

    @tree.command(name="version", description="Show the running HelpDesk status and release.")
    @staff_only()
    async def version(interaction: discord.Interaction) -> None:
        bot = interaction.client
        uptime = format_uptime(time.monotonic() - bot.started_monotonic)
        latency_ms = round(bot.latency * 1000)
        await interaction.response.send_message(
            embed=_base_embed(
                title=f"{SUPPORT_EMOJI}  HelpDesk Status",
                description=(
                    f"**Version:** `{BOT_VERSION}`\n"
                    f"**Git commit:** `{deployed_source()}`\n"
                    f"**Uptime:** `{uptime}`\n"
                    f"**Discord latency:** `{latency_ms} ms`"
                ),
            ),
            ephemeral=True,
        )

    # /reply send and /reply delete
    reply_group = app_commands.Group(name="reply", description="Send or delete your ticket replies.")
    @reply_group.command(name="send", description="Send a reply to the ticket customer's DMs.")
    @staff_only()
    @app_commands.describe(message="The message to send to the customer.")
    async def reply(
        interaction: discord.Interaction,
        message: app_commands.Range[str, 1, 2000],
    ) -> None:
        channel = interaction.channel
        member = interaction.user
        x_emoji = delta_status_emoji(interaction.guild, success=False)
        if not isinstance(channel, discord.TextChannel) or not isinstance(member, discord.Member):
            await interaction.response.send_message(
                f"{x_emoji} Use `/reply send` inside a ticket channel.",
                ephemeral=True,
            )
            return

        try:
            fresh_channel = await channel.guild.fetch_channel(channel.id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            await interaction.response.send_message(
                f"{x_emoji} I could not load this ticket: {exc}", ephemeral=True
            )
            return
        if not isinstance(fresh_channel, discord.TextChannel):
            await interaction.response.send_message(
                f"{x_emoji} This is not a ticket channel.", ephemeral=True
            )
            return

        topic = fresh_channel.topic or ""
        owner_id = get_topic_value(topic, DM_TICKET_OWNER_MARKER)
        claimed_id = get_topic_value(topic, DM_TICKET_CLAIM_MARKER)
        added_support_ids = get_ticket_support_ids(topic)
        member_overwrite = fresh_channel.overwrites_for(member)
        explicitly_added = (
            member in fresh_channel.overwrites
            and member_overwrite.view_channel is True
            and member_overwrite.send_messages is True
        )
        if owner_id is None:
            await interaction.response.send_message(
                f"{x_emoji} This channel does not have a ticket customer.", ephemeral=True
            )
            return
        if (
            claimed_id != str(member.id)
            and member.id not in added_support_ids
            and not explicitly_added
        ):
            await interaction.response.send_message(
                f"{x_emoji} Claim this ticket or ask the claimant to add you with "
                "`/ticket control` before using `/reply send`.",
                ephemeral=True,
            )
            return

        if interaction.id in interaction.client.processed_reply_interactions:
            await interaction.response.send_message(
                f"{CHECKMARK_EMOJI} This reply was already delivered.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        interaction.client.processed_reply_interactions.add(interaction.id)
        customer_embed = anonymous_support_reply_embed(message, interaction.created_at)
        dm_message = await deliver_support_reply(interaction.client, owner_id, customer_embed)
        if dm_message is None:
            interaction.client.processed_reply_interactions.discard(interaction.id)
            await interaction.followup.send(
                f"{x_emoji} The reply could not be delivered to the customer's DMs.",
                ephemeral=True,
            )
            return

        staff_embed = attributed_staff_reply_embed(
            message, owner_id, member, interaction.created_at
        )
        import runtime_ticket_controls
        record = {
            "author_id": member.id,
            "owner_id": owner_id,
            "dm_channel_id": dm_message.channel.id,
            "dm_message_id": dm_message.id,
            "channel_id": fresh_channel.id,
            "content": message,
            "deleted": False,
        }
        runtime_ticket_controls.add_reply_reference(staff_embed, record)
        staff_message = await fresh_channel.send(embed=staff_embed, allowed_mentions=discord.AllowedMentions.none())
        record["staff_message_id"] = staff_message.id
        runtime_ticket_controls.remember_reply(interaction.client, record)
        await interaction.delete_original_response()

    @reply_group.command(name="delete", description="Choose and delete one of your own replies in this ticket.")
    @staff_only()
    async def reply_delete(interaction: discord.Interaction) -> None:
        import runtime_ticket_controls
        if interaction.guild_id != GUILD_ID or not isinstance(interaction.channel, discord.TextChannel) or not is_ticket_channel(interaction.channel):
            await interaction.response.send_message(embed=error_embed("Use `/reply delete` inside a customer ticket channel."), ephemeral=True)
            return
        await runtime_ticket_controls.open_reply_delete(interaction)

    tree.add_command(reply_group)

    # /format — all prewritten customer notices in one command
    format_choices = [
        app_commands.Choice(name=label, value=key)
        for key, label in SUPPORT_FORMAT_LABELS.items()
    ]

    @tree.command(
        name="format",
        description="Send a prewritten Delta support notice to this ticket's customer.",
    )
    @staff_only()
    @app_commands.describe(format="The notice format to send.", reference="Optional existing five-digit Crew hiring reference for acceptance notices.")
    @app_commands.choices(format=format_choices)
    async def format_notice(
        interaction: discord.Interaction,
        format: app_commands.Choice[str],
        reference: str | None = None,
    ) -> None:
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=error_embed("Use `/format` inside a ticket channel."),
                ephemeral=True,
            )
            return
        if get_ticket_owner_id(channel) is None:
            await interaction.response.send_message(
                embed=error_embed("This channel does not have a ticket customer."),
                ephemeral=True,
            )
            return

        acceptance = format.value in HIRING_ACCEPTANCE_FORMATS
        if acceptance and interaction.user.id not in HIRING_OWNERS:
            await interaction.response.send_message(
                embed=error_embed("Only Ownership may send application acceptance notices while hiring is restricted."),
                ephemeral=True,
            )
            return
        if reference and not acceptance:
            await interaction.response.send_message(embed=error_embed("A hiring reference applies only to application acceptance notices."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            reference = await format_hiring_reference(channel, reference) if acceptance else None
            embed = support_format_embed(format.value, reference)
            embed.set_image(url="attachment://delta-support-banner.png")
        except (ValueError, discord.HTTPException) as exc:
            await interaction.followup.send(embed=error_embed(str(exc)), ephemeral=True)
            return

        followup = _SUPPORT_FORMAT_DATA[format.value].get("followup")
        delivered = await send_embed_to_ticket_owner(interaction.client, channel, embed, banner=True)
        followup_delivered = False
        if delivered and followup:
            owner_id = get_ticket_owner_id(channel)
            try:
                user = interaction.client.get_user(owner_id) or await interaction.client.fetch_user(owner_id)
                await user.send(followup, allowed_mentions=discord.AllowedMentions.none())
                followup_delivered = True
            except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                log.warning("Could not deliver format follow-up to owner %s: %s", owner_id, exc)

        # Staff-side copies preserve the same order and use a normal message
        # for the advertisement, so staff and customers can copy the code block.
        await channel.send(embed=embed, file=support_banner_file(), allowed_mentions=discord.AllowedMentions.none())
        if followup:
            await channel.send(followup, allowed_mentions=discord.AllowedMentions.none())

        if not delivered:
            status = "The notice was posted here, but the customer's DMs could not be reached."
        elif followup and not followup_delivered:
            status = "The notice was delivered, but the separate advertisement DM failed. Copy it from this ticket to resend."
        else:
            status = f"The **{format.name}** notice was delivered to the customer's DMs."
        if reference:
            status += f" Reference: `{reference}`."
        await interaction.followup.send(embed=success_embed(status), ephemeral=True)

    # /ticket control and /ticket admin — consolidated ticket operations
    ticket_group = app_commands.Group(name="ticket", description="Manage support tickets.")

    control_choices = [
        app_commands.Choice(name="Add Customer", value="add_customer"),
        app_commands.Choice(name="Remove Customer", value="remove_customer"),
        app_commands.Choice(name="Add Support", value="add_support"),
        app_commands.Choice(name="Remove Support", value="remove_support"),
    ]
    admin_choices = [
        *control_choices,
        app_commands.Choice(name="Claim for Support", value="claim"),
        app_commands.Choice(name="Unclaim Ticket", value="unclaim"),
        app_commands.Choice(name="Punish Member", value="punish"),
        app_commands.Choice(name="Remove Punishment", value="unpunish"),
        app_commands.Choice(name="Undo Last Admin Action", value="undo"),
    ]
    punishment_choices = [
        app_commands.Choice(name="Temporary ban", value="temporary ban"),
        app_commands.Choice(name="Timeout", value="timeout"),
        app_commands.Choice(name="Permanent ban", value="permanent ban"),
    ]

    async def current_ticket(
        interaction: discord.Interaction,
        *,
        claimant_only: bool,
    ) -> tuple[discord.TextChannel, discord.Member] | None:
        channel = interaction.channel
        member = interaction.user
        if not isinstance(channel, discord.TextChannel) or not isinstance(member, discord.Member):
            await interaction.response.send_message(
                embed=error_embed("Use this command inside the ticket you want to control."),
                ephemeral=True,
            )
            return None
        try:
            fresh_channel = await channel.guild.fetch_channel(channel.id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            await interaction.response.send_message(
                embed=error_embed(f"I could not load this ticket: {exc}"),
                ephemeral=True,
            )
            return None
        if not isinstance(fresh_channel, discord.TextChannel) or not is_ticket_channel(fresh_channel):
            await interaction.response.send_message(
                embed=error_embed("This command can only be used in the ticket channel that was created for the customer."),
                ephemeral=True,
            )
            return None
        if claimant_only and get_topic_value(
            fresh_channel.topic or "", DM_TICKET_CLAIM_MARKER
        ) != str(member.id):
            await interaction.response.send_message(
                embed=error_embed("Only the support member who claimed this ticket can use `/ticket control`."),
                ephemeral=True,
            )
            return None
        return fresh_channel, member

    async def add_ticket_customer(
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        customer: discord.Member,
    ) -> str:
        await channel.edit(
            topic=set_topic_value(channel.topic or "", DM_TICKET_OWNER_MARKER, str(customer.id)),
            reason=f"Customer added by {interaction.user}",
        )
        try:
            await customer.send(
                f"You have been added to Delta Support ticket **#{channel.name}**. "
                "Reply in this DM to contact the support team."
            )
            delivery = " The customer was notified by DM."
        except (discord.Forbidden, discord.HTTPException):
            delivery = " Their DMs are closed, so they could not be notified."
        await channel.send(f"{interaction.user.mention} added customer {customer.mention} (`{customer.id}`).")
        return f"Added {customer.mention} as the ticket customer.{delivery}"

    async def remove_ticket_customer(
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        customer: discord.Member | None,
    ) -> str:
        owner_id = get_ticket_owner_id(channel)
        if owner_id is None:
            raise ValueError("This ticket does not have a customer to remove.")
        if customer is not None and customer.id != owner_id:
            raise ValueError("The selected member is not this ticket's customer.")
        owner = channel.guild.get_member(owner_id)
        await channel.edit(
            topic=set_topic_value(channel.topic or "", DM_TICKET_OWNER_MARKER, None),
            reason=f"Customer removed by {interaction.user}",
        )
        if owner is not None:
            await channel.set_permissions(owner, overwrite=None)
        label = owner.mention if owner is not None else f"`{owner_id}`"
        await channel.send(f"{interaction.user.mention} removed customer {label}.")
        return f"Removed {label} as the ticket customer."

    async def add_ticket_support(
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        member: discord.Member,
    ) -> str:
        if not can_access_partnership(member, channel):
            raise ValueError("Only Founders may be added to partnership tickets.")
        if not (is_staff(member) or is_admin(member)):
            raise ValueError("The selected member must have the support or admin role.")
        support_ids = get_ticket_support_ids(channel.topic or "")
        support_ids.add(member.id)
        await channel.edit(
            topic=set_ticket_support_ids(channel.topic or "", support_ids),
            reason=f"Support member added by {interaction.user}",
        )
        await channel.set_permissions(
            member, view_channel=True, send_messages=True, read_message_history=True
        )
        await channel.send(f"{interaction.user.mention} added support member {member.mention}.")
        return f"Added {member.mention}. They can now use `/reply send` in this ticket."

    async def remove_ticket_support(
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        member: discord.Member,
    ) -> str:
        topic = channel.topic or ""
        support_ids = get_ticket_support_ids(topic)
        claimed_id = get_topic_value(topic, DM_TICKET_CLAIM_MARKER)
        if member.id not in support_ids and claimed_id != str(member.id):
            raise ValueError("The selected member is not assigned to this ticket.")
        support_ids.discard(member.id)
        topic = set_ticket_support_ids(topic, support_ids)
        if claimed_id == str(member.id):
            topic = set_topic_value(topic, DM_TICKET_CLAIM_MARKER, None)
        await channel.edit(topic=topic, reason=f"Support member removed by {interaction.user}")
        await channel.set_permissions(member, overwrite=None)
        await channel.send(f"{interaction.user.mention} removed support member {member.mention}.")
        return f"Removed {member.mention} from this ticket."

    @ticket_group.command(name="control", description="Run a control action in your claimed ticket.")
    @staff_only()
    @app_commands.describe(command="The ticket action to run.", member="Customer or support member for this action.")
    @app_commands.choices(command=control_choices)
    async def ticket_control(
        interaction: discord.Interaction,
        command: app_commands.Choice[str],
        member: discord.Member | None = None,
    ) -> None:
        selected = await current_ticket(interaction, claimant_only=True)
        if selected is None:
            return
        channel, actor = selected
        if command.value in {"add_customer", "add_support", "remove_support"} and member is None:
            await interaction.response.send_message(
                embed=error_embed("Select a member for that command."), ephemeral=True
            )
            return
        try:
            if command.value == "add_customer":
                result = await add_ticket_customer(interaction, channel, member)
            elif command.value == "remove_customer":
                result = await remove_ticket_customer(interaction, channel, member)
            elif command.value == "add_support":
                result = await add_ticket_support(interaction, channel, member)
            else:
                result = await remove_ticket_support(interaction, channel, member)
        except (discord.Forbidden, discord.HTTPException, ValueError) as exc:
            await interaction.response.send_message(embed=error_embed(str(exc)), ephemeral=True)
            return
        await interaction.response.send_message(embed=success_embed(result), ephemeral=True)

    @ticket_group.command(name="admin", description="Run an administrative ticket action.")
    @admin_only()
    @app_commands.describe(
        command="The administrative action to run.",
        member="Customer or support member for this action.",
        punishment="Restriction type when using Punish Member.",
        minutes="Restriction length for a temporary punishment.",
    )
    @app_commands.choices(command=admin_choices, punishment=punishment_choices)
    async def ticket_admin(
        interaction: discord.Interaction,
        command: app_commands.Choice[str],
        member: discord.Member | None = None,
        punishment: app_commands.Choice[str] | None = None,
        minutes: app_commands.Range[int, 1, 525600] = 60,
    ) -> None:
        if command.value == "undo":
            if not interaction.client.admin_undo_actions:
                await interaction.response.send_message(
                    embed=error_embed("There is no recent admin action to undo."), ephemeral=True
                )
                return
            record = interaction.client.admin_undo_actions.pop()
            if record[0] == "punish":
                _, user_id, previous = record
                if previous is None:
                    interaction.client.ticket_restrictions.pop(user_id, None)
                else:
                    interaction.client.ticket_restrictions[user_id] = previous
                result = f"Restored the previous ticket restriction state for `{user_id}`."
            else:
                _, channel_id, old_topic, member_id, old_overwrite = record
                target = interaction.client.get_channel(channel_id)
                guild = interaction.guild
                restored_member = guild.get_member(member_id) if guild and member_id else None
                if not isinstance(target, discord.TextChannel):
                    await interaction.response.send_message(
                        embed=error_embed("That ticket action can no longer be undone."), ephemeral=True
                    )
                    return
                await target.edit(topic=old_topic or None, reason=f"Admin action undone by {interaction.user}")
                if restored_member is not None and old_overwrite is not None:
                    await target.set_permissions(restored_member, overwrite=old_overwrite)
                result = f"Restored the previous state of {target.mention}."
            await interaction.response.send_message(embed=success_embed(result), ephemeral=True)
            return

        if command.value in {"punish", "unpunish"}:
            if member is None:
                await interaction.response.send_message(
                    embed=error_embed("Select a member for that command."), ephemeral=True
                )
                return
            previous = interaction.client.ticket_restrictions.get(member.id)
            if command.value == "unpunish":
                interaction.client.admin_undo_actions.append(("punish", member.id, previous))
                interaction.client.ticket_restrictions.pop(member.id, None)
                result = f"Removed all ticket restrictions from {member.mention}."
            else:
                if punishment is None:
                    await interaction.response.send_message(
                        embed=error_embed("Select a punishment type."), ephemeral=True
                    )
                    return
                interaction.client.admin_undo_actions.append(("punish", member.id, previous))
                permanent = punishment.value == "permanent ban"
                expires = None if permanent else time.time() + minutes * 60
                interaction.client.ticket_restrictions[member.id] = (punishment.value, expires)
                duration = "permanently" if permanent else f"for {minutes} minute(s)"
                result = f"{member.mention} received a {punishment.value} {duration}."
            await interaction.response.send_message(embed=success_embed(result), ephemeral=True)
            return

        selected = await current_ticket(interaction, claimant_only=False)
        if selected is None:
            return
        channel, actor = selected
        if command.value == "close":
            await interaction.response.send_modal(CloseReasonModal(channel, actor))
            return
        if command.value in {"add_customer", "add_support", "remove_support", "claim"} and member is None:
            await interaction.response.send_message(
                embed=error_embed("Select a member for that command."), ephemeral=True
            )
            return

        old_topic = channel.topic or ""
        old_overwrite = channel.overwrites_for(member) if member is not None else None
        interaction.client.admin_undo_actions.append(
            ("ticket", channel.id, old_topic, member.id if member else None, old_overwrite)
        )
        try:
            if command.value == "add_customer":
                result = await add_ticket_customer(interaction, channel, member)
            elif command.value == "remove_customer":
                result = await remove_ticket_customer(interaction, channel, member)
            elif command.value == "add_support":
                result = await add_ticket_support(interaction, channel, member)
            elif command.value == "remove_support":
                result = await remove_ticket_support(interaction, channel, member)
            elif command.value == "claim":
                if not can_access_partnership(member, channel):
                    raise ValueError("Only Founders may claim partnership tickets.")
                if not (is_staff(member) or is_admin(member)):
                    raise ValueError("The selected member must have the support or admin role.")
                topic = set_topic_value(channel.topic or "", DM_TICKET_CLAIM_MARKER, str(member.id))
                await channel.edit(topic=topic, reason=f"Ticket assigned by {interaction.user}")
                owner_id = get_topic_value(channel.topic or "", DM_TICKET_OWNER_MARKER)
                log_description = (
                    f"**Ticket:** {channel.mention} (`{channel.id}`)\n"
                    f"**Support:** {member.mention}\n"
                    f"**Support ID:** `{member.id}`\n"
                    f"**Assigned By:** {interaction.user.mention} (`{interaction.user.id}`)"
                )
                if owner_id is not None:
                    log_description += f"\n**Customer ID:** `{owner_id}`"
                await interaction.client._send_server_log(
                    "Ticket Claimed",
                    log_description,
                    color=DELTA_BLUE,
                )
                result = f"Assigned this ticket to {member.mention}."
            else:
                previous_claim_id = get_topic_value(channel.topic or "", DM_TICKET_CLAIM_MARKER)
                topic = set_topic_value(channel.topic or "", DM_TICKET_CLAIM_MARKER, None)
                await channel.edit(topic=topic, reason=f"Ticket unclaimed by {interaction.user}")
                owner_id = get_topic_value(channel.topic or "", DM_TICKET_OWNER_MARKER)
                log_description = (
                    f"**Ticket:** {channel.mention} (`{channel.id}`)\n"
                    f"**Support ID:** `{previous_claim_id or 'none'}`\n"
                    f"**Unclaimed By:** {interaction.user.mention} (`{interaction.user.id}`)"
                )
                if owner_id is not None:
                    log_description += f"\n**Customer ID:** `{owner_id}`"
                await interaction.client._send_server_log(
                    "Ticket Unclaimed",
                    log_description,
                    color=DELTA_RED,
                )
                result = "Removed the current ticket claim."
        except (discord.Forbidden, discord.HTTPException, ValueError) as exc:
            interaction.client.admin_undo_actions.pop()
            await interaction.response.send_message(embed=error_embed(str(exc)), ephemeral=True)
            return
        await interaction.response.send_message(embed=success_embed(result), ephemeral=True)

    tree.add_command(ticket_group)

    # Global error handler
    @tree.error
    async def on_app_command_error(
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, app_commands.CheckFailure):
            command_name = interaction.command.qualified_name if interaction.command else ""
            if command_name == "ticket control":
                message = (
                    "You do not have permission to use this command.\n"
                    "`/ticket control` is restricted to the regular support role; "
                    "Careers administrators must use `/ticket admin`."
                )
            else:
                message = (
                    "You do not have permission to use this command.\n"
                    "This command is restricted to **Delta Air Lines Staff** only."
                )
            await interaction.response.send_message(
                embed=error_embed(message),
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                embed=error_embed(f"An unexpected error occurred: {error}"),
                ephemeral=True,
            )


# ═══════════════════���════════════════════════════════════════════════════════════
# BOT CLASS & ENTRY POINT
# ════════════════════════════════════════════════════════════════════════════════

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("delta-helpdesk")

intents = discord.Intents.default()
intents.members = True
intents.reactions = True
intents.message_content = True
intents.dm_typing = True
intents.moderation = True
intents.invites = True
intents.webhooks = True
intents.voice_states = True
intents.auto_moderation_configuration = True
intents.auto_moderation_execution = True


class DeltaCommandTree(app_commands.CommandTree):
    """Command tree that safely replaces stale or duplicate local commands."""

    def add_command(self, command, *args, **kwargs) -> None:
        # A previously mis-resolved merge left duplicate decorators in the
        # deployed source. Enforce replacement at the tree itself so no command
        # decorator can crash startup with CommandAlreadyRegistered.
        kwargs["override"] = True
        super().add_command(command, *args, **kwargs)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Reject unauthorized guilds and non-founder commands in partnership tickets."""
        if interaction.guild_id != GUILD_ID:
            return False
        if not can_access_partnership(interaction.user, interaction.channel):
            await interaction.response.send_message(embed=error_embed("Only Founders may access partnership tickets."), ephemeral=True)
            return False
        return True



# Reaction-role mappings are persisted as bot-authored records in a private
# Discord channel, rather than on Render's ephemeral filesystem.
RR_CHANNEL = "delta-reaction-role-config"
RR_TOPIC = "Delta HelpDesk reaction-role configuration v1"
RR_OWNERS = {1263248306264608871, 874702650845843466}
RR_SAFE_PERMISSIONS = {
    "view_channel", "read_messages", "send_messages", "send_messages_in_threads",
    "embed_links", "attach_files", "read_message_history", "add_reactions",
    "use_external_emojis", "external_emojis", "use_external_stickers",
    "external_stickers", "connect", "speak", "stream", "use_voice_activation",
    "use_application_commands", "use_soundboard", "use_external_sounds",
    "send_voice_messages", "send_polls", "change_nickname",
}
def rr_key(emoji):
    return str(emoji.id) if getattr(emoji, "id", None) else str(emoji)

def rr_safe_role(guild, role):
    me = guild.me
    return (me is not None and me.guild_permissions.manage_roles
            and role is not None and not role.is_default() and not role.managed
            and role < me.top_role
            and not any(enabled and name not in RR_SAFE_PERMISSIONS
                        for name, enabled in role.permissions))

async def rr_storage(guild, create=False):
    channel = discord.utils.find(lambda c: c.name == RR_CHANNEL and c.topic == RR_TOPIC,
                                 guild.text_channels)
    if channel is None and create:
        channel = await guild.create_text_channel(
            RR_CHANNEL, topic=RR_TOPIC,
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                    read_message_history=True, manage_messages=True),
            }, reason="Persistent reaction-role configuration")
    return channel

async def rr_records(bot, guild):
    channel = await rr_storage(guild)
    records = []
    if channel is not None:
        async for msg in channel.history(limit=None):
            if msg.author.id != bot.user.id or not msg.content.startswith("RR1 "):
                continue
            try:
                record = __import__("json").loads(msg.content[4:])
                if not all(k in record for k in ("channel", "message", "emoji", "role")):
                    continue
                records.append((record, msg))
            except (ValueError, TypeError):
                continue
    return records

async def rr_target(interaction, channel, message):
    match = re.fullmatch(r"https://(?:www\.|canary\.|ptb\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)/?", message.strip())
    if match:
        gid, cid, mid = map(int, match.groups())
        if gid != interaction.guild_id or cid != channel.id:
            raise ValueError("The message link must match the selected channel and server.")
    elif message.strip().isdigit():
        mid = int(message.strip())
    else:
        raise ValueError("Paste a Discord message link or message ID.")
    if not channel.permissions_for(interaction.user).view_channel:
        raise ValueError("You cannot access that channel.")
    return await channel.fetch_message(mid)

def rr_emoji(guild, value):
    value = value.strip()
    match = re.fullmatch(r"<a?:([A-Za-z0-9_]+):(\d+)>", value)
    if match:
        emoji = discord.utils.get(guild.emojis, id=int(match.group(2)))
        if emoji is None:
            raise ValueError("Use a custom emoji from this server.")
        return emoji
    if value.startswith(":") and value.endswith(":"):
        emoji = discord.utils.get(guild.emojis, name=value[1:-1])
        if emoji is None:
            raise ValueError("Custom emoji not found.")
        return emoji
    if not value or len(value) > 32 or value.isascii():
        raise ValueError("Enter a Unicode emoji or server custom emoji.")
    return value

def register_reaction_roles(bot):
    group = app_commands.Group(name="reaction-role", description="Manage self-assignable reaction roles",
                               default_permissions=discord.Permissions(manage_roles=True))
    async def allowed(interaction):
        if (interaction.guild_id != GUILD_ID or interaction.user.id not in RR_OWNERS
                or not interaction.user.guild_permissions.manage_roles):
            await interaction.response.send_message("Only Ownership can configure reaction roles.", ephemeral=True)
            return False
        await interaction.response.defer(ephemeral=True)
        return True

    @group.command(name="add", description="Connect an emoji and role to an existing message")
    @app_commands.describe(channel="Channel containing the message", message="Message link or ID",
                           emoji="Unicode emoji, :name:, or custom emoji", role="Role to give")
    async def add(interaction: discord.Interaction, channel: discord.TextChannel,
                  message: str, emoji: str, role: discord.Role):
        if not await allowed(interaction):
            return
        guild = interaction.guild
        try:
            async with bot._rr_lock:
                if not rr_safe_role(guild, role) or (interaction.user.id != guild.owner_id and role >= interaction.user.top_role):
                    raise ValueError("Choose an ordinary member role below both your and the bot's highest roles, with no elevated permissions.")
                target = await rr_target(interaction, channel, message)
                reaction = rr_emoji(guild, emoji)
                key = rr_key(reaction)
                records = await rr_records(bot, guild)
                if any(r["message"] == target.id and r["emoji"] == key for r, _ in records):
                    raise ValueError("That reaction is already mapped. Remove it first.")
                if any(r["role"] == role.id for r, _ in records):
                    raise ValueError("This role already has a mapping. Remove the existing mapping first.")
                storage = await rr_storage(guild, create=True)
                if target.channel.id == storage.id:
                    raise ValueError("Cannot configure reactions on the storage channel.")
                await target.add_reaction(reaction)
                record = {"channel": channel.id, "message": target.id, "emoji": key, "role": role.id}
                await storage.send("RR1 " + __import__("json").dumps(record),
                                   allowed_mentions=discord.AllowedMentions.none())
            await interaction.followup.send(f"Reaction role configured: {reaction} → {role.mention} on {target.jump_url}.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except (ValueError, discord.HTTPException) as exc:
            await interaction.followup.send(f"Could not configure reaction role: {exc}", ephemeral=True)

    @group.command(name="remove", description="Disconnect a reaction-role mapping")
    async def remove(interaction: discord.Interaction, channel: discord.TextChannel,
                     message: str, emoji: str):
        if not await allowed(interaction):
            return
        try:
            async with bot._rr_lock:
                target = await rr_target(interaction, channel, message)
                reaction = rr_emoji(interaction.guild, emoji)
                records = await rr_records(bot, interaction.guild)
                found = [(r, m) for r, m in records if r["message"] == target.id and r["emoji"] == rr_key(reaction)]
                if not found:
                    raise ValueError("No matching reaction role.")
                for _, record_message in found:
                    await record_message.delete()
                try:
                    await target.remove_reaction(reaction, bot.user)
                except discord.HTTPException:
                    pass
            await interaction.followup.send("Mapping removed. Previously assigned roles were not changed.", ephemeral=True)
        except (ValueError, discord.HTTPException) as exc:
            await interaction.followup.send(f"Could not remove mapping: {exc}", ephemeral=True)

    @group.command(name="list", description="List configured reaction-role mappings")
    async def list_roles(interaction: discord.Interaction):
        if not await allowed(interaction):
            return
        try:
            async with bot._rr_lock:
                records = await rr_records(bot, interaction.guild)
            if not records:
                await interaction.followup.send("No reaction roles configured.", ephemeral=True)
                return
            for offset in range(0, len(records), 10):
                lines = []
                for r, _ in records[offset:offset+10]:
                    e = discord.utils.get(interaction.guild.emojis, id=int(r["emoji"])) if r["emoji"].isdigit() else r["emoji"]
                    lines.append(f"{e or r['emoji']} → <@&{r['role']}> | https://discord.com/channels/{interaction.guild_id}/{r['channel']}/{r['message']}")
                await interaction.followup.send("\n".join(lines), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            await interaction.followup.send(f"Could not read mappings: {exc}", ephemeral=True)
    bot.tree.add_command(group)

async def rr_handle(bot, payload, adding):
    if payload.guild_id != GUILD_ID or not bot.user or payload.user_id == bot.user.id:
        return
    guild = bot.get_guild(payload.guild_id)
    if guild is None:
        return
    try:
        async with bot._rr_lock:
            records = await rr_records(bot, guild)
            record = next((r for r, _ in records if r["channel"] == payload.channel_id
                           and r["message"] == payload.message_id and r["emoji"] == rr_key(payload.emoji)), None)
            if record is None:
                return
            role = guild.get_role(record["role"])
            if not rr_safe_role(guild, role):
                log.warning("Reaction role %s is no longer safe or assignable", record["role"])
                return
            member = payload.member or guild.get_member(payload.user_id) or await guild.fetch_member(payload.user_id)
            if member.bot:
                return
            if adding:
                await member.add_roles(role, reason="Reaction role selected")
            else:
                await member.remove_roles(role, reason="Reaction role deselected")
    except discord.HTTPException as exc:
        log.warning("Reaction-role event failed: %s", exc)



# ── Leave of absence (LOA) ───────────────────────────────────────────────────
# Discord review messages are the durable record, including older v1 requests.
LOA_REVIEW_CHANNEL_ID = 1539005101941850274
LOA_REVIEW_ROLE_ID = 1539005297417519205
LOA_MEMBER_ROLE_ID = 1581844254408310854
LOA_ELIGIBLE_ROLE_IDS = frozenset({1539005030189891684, 1539016506216812567, LOA_REVIEW_ROLE_ID})
LOA_ACCESS_DENIED = "Only founders and members with an eligible crew role may use LOA requests or status."
LOA_REQUEST_TITLE = "Leave of Absence Request"
LOA_TITLES = {LOA_REQUEST_TITLE, "Leave of Absence Extension", "Leave of Absence End Request"}


def loa_eligible(member):
    return isinstance(member, discord.Member) and any(role.id in LOA_ELIGIBLE_ROLE_IDS for role in member.roles)


def loa_has_access(interaction):
    return interaction.guild_id == GUILD_ID and loa_eligible(interaction.user)


def loa_parse_date(value: str):
    from datetime import date
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise ValueError("Use YYYY-MM-DD (for example, 2027-01-04).")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError("Enter a valid calendar date.") from exc


def loa_parse_end(date_text: str, time_text: str):
    from datetime import timezone
    from zoneinfo import ZoneInfo
    date = loa_parse_date(date_text)
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time_text.strip()):
        raise ValueError("Enter an end time in 24-hour Eastern Time (HH:MM), e.g. 17:30.")
    clock = datetime.strptime(time_text.strip(), "%H:%M").time()
    local = datetime.combine(date, clock)
    zone = ZoneInfo("America/New_York")
    candidates = {local.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
                  for fold in (0, 1)
                  if local.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == local}
    if len(candidates) != 1:
        raise ValueError("That Eastern Time is skipped or ambiguous during a daylight-saving change. Choose another time.")
    return candidates.pop()


def loa_legacy_datetime(value, *, end=False):
    from datetime import time, timezone
    from zoneinfo import ZoneInfo
    clock = time(23, 59, 59) if end else time.min
    return datetime.combine(value, clock, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)


def parse_loa_dates(start_text: str, end_text: str, end_time: str):
    start = loa_legacy_datetime(loa_parse_date(start_text))
    end = loa_parse_end(end_text, end_time)
    if end < start:
        raise ValueError("The end time must be on or after the start date.")
    return start, end


def loa_now():
    from datetime import timezone
    return datetime.now(timezone.utc)


def loa_date_display(value, *, end=False):
    from zoneinfo import ZoneInfo
    if value is None:
        return "Not recorded"
    stamp = int(value.timestamp())
    local = value.astimezone(ZoneInfo("America/New_York"))
    return f"<t:{stamp}:F> • <t:{stamp}:R>\n`{local:%Y-%m-%d %H:%M:%S}` (ET)"


def loa_record_date(value, *, end=False):
    # Existing approvals contain Discord timestamps; keep their exact time.
    from datetime import timezone
    match = re.search(r"<t:(\d+)(?::[A-Za-z])?>", value or "")
    if match:
        return datetime.fromtimestamp(int(match.group(1)), tz=timezone.utc)
    match = re.search(r"\d{4}-\d{2}-\d{2}", value or "")
    return loa_legacy_datetime(loa_parse_date(match.group()), end=end) if match else None


def loa_fields(message, bot_id, user_id=None):
    if message.author.id != bot_id or len(message.embeds) != 1:
        return None
    embed = message.embeds[0]
    if embed.title not in LOA_TITLES:
        return None
    fields = {field.name: field.value for field in embed.fields}
    try:
        requester_id = int(fields["Requester ID"])
    except (KeyError, ValueError):
        return None
    if user_id is not None and requester_id != user_id:
        return None
    fields.setdefault("Action", "Request")
    if fields["Action"] not in {"Request", "Extension", "End"}:
        return None
    return fields


def loa_review_channel(guild):
    channel = guild.get_channel(LOA_REVIEW_CHANNEL_ID)
    founders = guild.get_role(LOA_REVIEW_ROLE_ID)
    me = guild.me
    if (
        not isinstance(channel, discord.TextChannel) or founders is None or me is None
        or channel.permissions_for(guild.default_role).view_channel
        or not channel.permissions_for(founders).view_channel
    ):
        raise ValueError("The private founders review channel is unavailable. Contact Ownership.")
    permissions = channel.permissions_for(me)
    if not (permissions.view_channel and permissions.read_message_history and permissions.send_messages and permissions.embed_links):
        raise ValueError("The bot needs access to read and post in the LOA review channel. Contact Ownership.")
    return channel, founders, permissions


async def loa_state(channel, bot_id, user_id):
    """Latest pending request and last approved state, reconstructed from logs."""
    pending = approved = latest = None
    async for message in channel.history(limit=None):
        fields = loa_fields(message, bot_id, user_id)
        if fields is None:
            continue
        record = (message, fields)
        if latest is None:
            latest = record
        if fields.get("Status") == "Pending" and pending is None:
            pending = record
        if fields.get("Status") in {"Approved", "Expired"}:
            approved = record
            break
    active = approved if approved and approved[1]["Action"] != "End" and approved[1]["Status"] == "Approved" else None
    return pending, active, latest


def loa_feedback(title, description, *, state="error", fields=()):
    """Consistent private Delta-branded feedback for LOA interactions."""
    styles = {
        "error": (XMARK_EMOJI, DELTA_RED),
        "success": (CHECKMARK_EMOJI, DELTA_BLUE),
        "pending": ("<:BArrow:1540951845147639809>", DELTA_BLUE),
        "denied": (XMARK_EMOJI, DELTA_RED),
    }
    icon, color = styles[state]
    embed = discord.Embed(title=f"{icon}  {title}", description=description, color=color)
    embed.set_author(name="Delta Air Lines | Leave of Absence")
    for name, value in fields:
        embed.add_field(name=name, value=value, inline=False)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def loa_status_embed(member, state):
    pending, active, latest = state
    has_role = any(role.id == LOA_MEMBER_ROLE_ID for role in member.roles)
    start = loa_record_date(active[1].get("Start date")) if active else None
    end = loa_record_date(active[1].get("End date"), end=True) if active else None
    if has_role:
        status = "Active LOA" if not end or end > loa_now() else "End time reached – automatic role removal pending"
    else:
        status = "Not on LOA"
    embed = loa_feedback("LOA Status", f"{member.mention}\n**{status}**", state="pending" if pending else "success")
    if has_role:
        embed.add_field(name="Start date", value=loa_date_display(start), inline=False)
        embed.add_field(name="Approved end date", value=loa_date_display(end, end=True), inline=False)
        if end:
            embed.add_field(name="Scheduled return", value=f"<t:{int(end.timestamp())}:R>", inline=False)
    if pending:
        fields = pending[1]
        embed.add_field(name="Pending request", value=f"{fields['Action']} • awaiting founder review", inline=False)
        if fields["Action"] != "End":
            embed.add_field(name="Requested end date", value=loa_date_display(loa_record_date(fields.get("End date"), end=True), end=True), inline=False)
    elif latest:
        embed.add_field(name="Latest decision", value=f"{latest[1]['Action']} • {latest[1].get('Status', 'Unknown')}", inline=False)
    if has_role and not active:
        embed.add_field(name="Note", value="Your LOA role is active, but no approved dates were found. You can request to end your leave. Contact a founder to reconcile your dates.", inline=False)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def loa_notice_text(member, fields, status, *, current=None):
    """Shared Delta-format message for both automatic and manual decision DMs."""
    action = fields.get("Action", "Request")
    topic = {"Request": "Leave of Absence", "Extension": "LOA Extension", "End": "LOA End Request"}[action]
    approved = status in {"Approved", "Expired"}
    ended = status == "Expired" or (approved and action != "End" and current is False)
    label = "Approved" if approved else "Denied"
    header = (
        f"## <:DeltaLogo:1540927958116601980> {topic} | {label} <:SkyTeamLogo:1540927923618316359>\n"
        "-# <:Blank:1540951736062312529> <:Connection:1586975578588717116>  1021 N Outer Loop Rd, East Point, GA, 30344.\n\n"
    )
    arrow = "<:BArrow:1540951845147639809>" if approved else "<:RArrow:1540951788889575504>"
    greeting = f"> {arrow} **Hello, {member.mention}.** "
    if approved and action != "End":
        decision = ("Your Leave of Absence was officially approved; the approved leave is no longer active."
                    if ended else
                    ("Your Leave of Absence extension has been officially approved. Your approved return time has been updated."
                     if action == "Extension" else
                     "Your Leave of Absence has been officially approved. You are now officially on LOA."))
    elif approved:
        decision = "Your request to end your Leave of Absence has been officially approved. You are authorized to return to your regular duties."
    else:
        decision = {"Request": "Your Leave of Absence request has been reviewed and officially denied. You are not excused from your regular responsibilities by this request.",
                    "Extension": "Your Leave of Absence extension has been reviewed and officially denied. This decision does not change your previously approved return time.",
                    "End": "Your request to end your Leave of Absence has been reviewed and officially denied. This decision does not change your previously approved return time."}[action]
    lines = [header + greeting + f"**{decision}**"]
    if action != "End":
        start = loa_record_date(fields.get("Start date"))
        end = loa_record_date(fields.get("End date"), end=True)
        date_label = "Approved" if approved else "Requested"
        if start:
            lines.append(f"> **{date_label} start:** <t:{int(start.timestamp())}:F>")
        if end:
            lines.append(f"> **{date_label} return:** <t:{int(end.timestamp())}:F> (<t:{int(end.timestamp())}:R>)")
    if approved and action != "End" and not ended:
        lines.append(
            "> <:RArrow:1540951788889575504> **Limitations during your LOA:**\n"
            "> • **Monthly Quota:** May be adjusted or waived for an extended leave, if applicable and subject to leadership review.\n"
            "> • **Ticket Handling:** You may not claim, respond to, or manage staff tickets.\n"
            "> • **Events:** You may not participate in or staff official events."
        )
        lines.append("> <:BArrow:1540951845147639809> **Returning to Duty:** Your LOA role will be removed automatically at the approved return time. If additional time is required, submit an extension via `/loa status` before your return.")
    elif not approved:
        lines.append("> <:BArrow:1540951845147639809> **Please contact Ownership** if you have any questions regarding this decision or need to submit a new request.")
    lines.append("-# <:WingPinLogo:1540927847709802607> **Keep Climbing, Delta Air Lines.**")
    return "\n\n".join(lines)


async def loa_send_notice(member, fields, status="Approved", *, current=None):
    await member.send(
        loa_notice_text(member, fields, status, current=current),
        allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[member], replied_user=False),
    )


async def loa_latest_decision(channel, bot_id, user_id):
    """Find the most recent decided request, even when a newer request is pending."""
    async for message in channel.history(limit=None):
        fields = loa_fields(message, bot_id, user_id)
        if fields and fields.get("Status") in {"Approved", "Denied", "Expired"}:
            return fields
    return None


def loa_cancel_expiration(bot, user_id):
    task = bot._loa_expirations.pop(user_id, None)
    if task is not None and not task.done():
        task.cancel()


def loa_schedule_expiration(bot, guild, user_id, record_id, end):
    if end is None:
        return
    loa_cancel_expiration(bot, user_id)

    async def expire():
        try:
            while True:
                delay = (end - loa_now()).total_seconds()
                if delay > 0:
                    await asyncio.sleep(min(delay, 3600))
                    continue
                try:
                    async with bot._loa_review_lock:
                        channel, _, _ = loa_review_channel(guild)
                        _, active, _ = await loa_state(channel, bot.user.id, user_id)
                        if not active or active[0].id != record_id:
                            return
                        message, fields = active
                        approved_end = loa_record_date(fields.get("End date"), end=True)
                        if approved_end is None or approved_end != end:
                            return
                        role = guild.get_role(LOA_MEMBER_ROLE_ID)
                        if role is None:
                            raise ValueError("LOA role unavailable")
                        try:
                            member = await guild.fetch_member(user_id)
                        except discord.NotFound:
                            member = None
                        if member is not None and role in member.roles:
                            await member.remove_roles(role, reason=f"Approved LOA expired; request {record_id}")
                        embed = message.embeds[0]
                        idx = next(i for i, field in enumerate(embed.fields) if field.name == "Status")
                        embed.set_field_at(idx, name="Status", value="Expired", inline=False)
                        embed.add_field(name="Automatically ended", value=f"<t:{int(loa_now().timestamp())}:F>", inline=False)
                        embed.colour = discord.Colour(0x95A5A6)
                        await message.edit(embed=embed, view=LOAReviewView(completed=True), allowed_mentions=discord.AllowedMentions.none())
                        log.info("LOA automatically expired for %s (record %s)", user_id, record_id)
                    return
                except (discord.HTTPException, ValueError):
                    log.exception("Could not expire LOA for %s; retrying in 30 seconds", user_id)
                    await asyncio.sleep(30)
        finally:
            if bot._loa_expirations.get(user_id) is asyncio.current_task():
                bot._loa_expirations.pop(user_id, None)

    bot._loa_expirations[user_id] = asyncio.create_task(expire())


async def loa_restore_expirations(bot, guild):
    """Restore exact deadlines from the durable review channel after startup."""
    while not bot.is_closed():
        try:
            async with bot._loa_review_lock:
                channel, _, _ = loa_review_channel(guild)
                role = guild.get_role(LOA_MEMBER_ROLE_ID)
                if role is None:
                    raise ValueError("LOA role unavailable")
                # Members intent is enabled. Ensure the cache is complete after reconnect.
                if not guild.chunked:
                    await guild.chunk(cache=True)
                remaining = {member.id for member in role.members}
                if not remaining:
                    return
                async for message in channel.history(limit=None):
                    fields = loa_fields(message, bot.user.id)
                    if not fields:
                        continue
                    user_id = int(fields["Requester ID"])
                    if user_id not in remaining or fields.get("Status") not in {"Approved", "Expired"}:
                        continue
                    remaining.remove(user_id)
                    if fields.get("Status") == "Approved" and fields["Action"] != "End":
                        end = loa_record_date(fields.get("End date"), end=True)
                        loa_schedule_expiration(bot, guild, user_id, message.id, end)
                    if not remaining:
                        break
                if remaining:
                    log.warning("LOA role has no matching approved record for %d member(s)", len(remaining))
            return
        except (discord.HTTPException, ValueError, asyncio.TimeoutError):
            log.exception("Could not restore LOA expiration timers; retrying in 30 seconds")
            await asyncio.sleep(30)


class LOAReviewView(discord.ui.View):
    def __init__(self, *, completed=False):
        super().__init__(timeout=None)
        if completed:
            for item in self.children:
                item.disabled = True

    async def _review(self, interaction: discord.Interaction, approve: bool):
        guild, reviewer, message = interaction.guild, interaction.user, interaction.message
        if (
            guild is None or guild.id != GUILD_ID
            or interaction.channel_id != LOA_REVIEW_CHANNEL_ID
            or not isinstance(reviewer, discord.Member)
            or not any(role.id == LOA_REVIEW_ROLE_ID for role in reviewer.roles)
        ):
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "Only members with the Founders role may approve or deny LOA requests."), ephemeral=True)
            return
        if message is None or interaction.client.user is None or message.author.id != interaction.client.user.id:
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "This is not a valid Delta LOA request."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with interaction.client._loa_review_lock:
            try:
                channel, _, _ = loa_review_channel(guild)
                fresh = await channel.fetch_message(message.id)
                fields = loa_fields(fresh, interaction.client.user.id)
                if fields is None or fields.get("Status") != "Pending":
                    await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", "This request has already been reviewed or is invalid."), ephemeral=True)
                    return
                requester_id = int(fields["Requester ID"])
                action = fields["Action"]
                pending, active, _ = await loa_state(channel, interaction.client.user.id, requester_id)
                if pending is None or pending[0].id != fresh.id:
                    await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", "This request has been superseded by another request. Review the latest request instead."), ephemeral=True)
                    return
                if approve:
                    role, me = guild.get_role(LOA_MEMBER_ROLE_ID), guild.me
                    if (
                        role is None or me is None or role.managed or role.is_default()
                        or not me.guild_permissions.manage_roles or role >= me.top_role
                    ):
                        raise ValueError("I cannot manage the LOA role. Check the bot's role hierarchy and Manage Roles permission.")
                    member = await guild.fetch_member(requester_id)
                    if not loa_eligible(member):
                        raise ValueError("The requester no longer holds an eligible LOA role.")
                    # Reject stale changes when the approved leave was replaced.
                    if action != "Request":
                        base_id = str(active[0].id) if active else "0"
                        if fields.get("Base record ID") != base_id:
                            raise ValueError("The approved LOA has changed. Ask the member to submit a new request.")
                    if action == "Extension":
                        old_end = loa_record_date(active[1].get("End date"), end=True) if active else None
                        new_end = loa_record_date(fields.get("End date"), end=True)
                        if old_end is None or old_end <= loa_now() or new_end is None or new_end <= old_end or new_end <= loa_now():
                            raise ValueError("The extension date is no longer valid. Ask the member for a new request.")
                        if role not in member.roles:
                            raise ValueError("The member is no longer on LOA. Ask them to submit a new request.")
                    elif action == "End":
                        # Idempotent if a prior role removal succeeded before message edit.
                        await member.remove_roles(role, reason=f"LOA ended by founder {reviewer.id}; request {fresh.id}")
                    else:
                        if active and role in member.roles:
                            raise ValueError("The member already has an approved LOA. Use an extension request instead.")
                        end = loa_record_date(fields.get("End date"), end=True)
                        if end is None or end <= loa_now():
                            raise ValueError("The requested leave period has ended. Ask for a new request.")
                        await member.add_roles(role, reason=f"LOA approved by founder {reviewer.id}; request {fresh.id}")
                status = "Approved" if approve else "Denied"
                embed = fresh.embeds[0]
                status_index = next(i for i, f in enumerate(embed.fields) if f.name == "Status")
                embed.set_field_at(status_index, name="Status", value=status, inline=False)
                embed.add_field(name="Reviewed by", value=f"{reviewer.mention} ({reviewer.id})", inline=False)
                if requester_id == reviewer.id:
                    embed.add_field(name="Review type", value="Founder self-review", inline=False)
                embed.description = "Founder decision recorded."
                embed.colour = discord.Colour.green() if approve else discord.Colour(DELTA_RED)
                # Update old requests' plain date fields too.
                for i, field in enumerate(embed.fields):
                    if field.name in {"Start date", "End date", "Previous end date"}:
                        date = loa_record_date(field.value, end=field.name != "Start date")
                        if date is not None:
                            embed.set_field_at(i, name=field.name, value=loa_date_display(date, end=field.name != "Start date"), inline=False)
                try:
                    await fresh.edit(embed=embed, view=LOAReviewView(completed=True), allowed_mentions=discord.AllowedMentions.none())
                    if approve:
                        if action == "End":
                            loa_cancel_expiration(interaction.client, requester_id)
                        else:
                            loa_schedule_expiration(interaction.client, guild, requester_id, fresh.id, loa_record_date(fields.get("End date"), end=True))
                except discord.HTTPException:
                    await interaction.followup.send(
                        embed=loa_feedback("LOA Review Incomplete", "The decision could not be recorded. If the role was changed, retry the same approval to finalize the record."),
                        ephemeral=True,
                    )
                    return
            except ValueError as exc:
                await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", f"{exc} The request remains pending."), ephemeral=True)
                return
            except (discord.HTTPException, KeyError):
                log.exception("LOA review failed for message %s", message.id)
                await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", "The review could not be completed. Check bot permissions and retry; the request remains pending."), ephemeral=True)
                return
        outcome = {"Request": "The requester’s LOA role has been granted." if approve else "The LOA request was denied.",
                   "Extension": "The approved return time has been updated." if approve else "The previous approved return time is unchanged.",
                   "End": "The requester’s LOA role has been removed." if approve else "The approved LOA is unchanged."}[action]
        dm_status = "Delivered to the requester."
        try:
            requester = interaction.client.get_user(requester_id) or await interaction.client.fetch_user(requester_id)
            await loa_send_notice(requester, fields, status)
        except discord.HTTPException:
            log.info("LOA decision DM could not be delivered to %s", requester_id)
            dm_status = "Delivery failed. Ask the member to enable DMs, then use `/loa notify` to resend."
        review_title = {"Request": "LOA Request", "Extension": "LOA Extension", "End": "LOA End Request"}[action]
        await interaction.followup.send(
            embed=loa_feedback(f"{review_title} {status}", outcome, state="success" if approve else "denied",
                               fields=(("Requester", f"<@{requester_id}>"), ("Decision DM", dm_status),
                                       ("Reviewed by", reviewer.mention + (" • Self-review" if requester_id == reviewer.id else "")))),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success, custom_id="delta:loa:accept:v1")
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._review(interaction, True)

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger, custom_id="delta:loa:deny:v1")
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._review(interaction, False)


async def loa_submit(interaction, action, reason, start=None, end=None):
    guild = interaction.guild
    if guild is None or guild.id != GUILD_ID or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "Use /loa in the Delta main server."), ephemeral=True)
        return
    if not loa_has_access(interaction):
        await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", LOA_ACCESS_DENIED), ephemeral=True)
        return
    if not reason or len(reason) > 1000:
        await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "Enter a reason between 1 and 1000 characters."), ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    async with interaction.client._loa_review_lock:
        try:
            channel, founders, permissions = loa_review_channel(guild)
            if not (founders.mentionable or permissions.mention_everyone):
                raise ValueError("The bot cannot ping the Founders role in the review channel.")
            pending, active, _ = await loa_state(channel, interaction.client.user.id, interaction.user.id)
            if pending:
                raise ValueError("You already have a pending LOA request. Use /loa status to view or withdraw it.")
            member = await guild.fetch_member(interaction.user.id)
            if not loa_eligible(member):
                raise ValueError(LOA_ACCESS_DENIED)
            has_role = any(role.id == LOA_MEMBER_ROLE_ID for role in member.roles)
            if action == "Request":
                if has_role:
                    raise ValueError("You are already on LOA. Use /loa status to request an extension or end it.")
                if end is None or start is None or end < start or end <= loa_now():
                    raise ValueError("The end date must be on or after the start date and cannot be in the past.")
            else:
                if not has_role:
                    raise ValueError("You do not currently have the LOA role.")
                start = loa_record_date(active[1].get("Start date")) if active else None
                current_end = loa_record_date(active[1].get("End date"), end=True) if active else None
                if action == "Extension":
                    if current_end is None:
                        raise ValueError("No approved end date is recorded. Contact a founder to reconcile your LOA.")
                    if end is None or end <= current_end or end <= loa_now():
                        raise ValueError("The new end date must be after your currently approved end date and cannot be in the past.")
                else:
                    end = loa_now()
            title = {"Request": LOA_REQUEST_TITLE, "Extension": "Leave of Absence Extension", "End": "Leave of Absence End Request"}[action]
            embed = discord.Embed(title=title, description="Founder review required.", color=DELTA_BLUE, timestamp=discord.utils.utcnow())
            embed.add_field(name="Requester", value=interaction.user.mention, inline=False)
            embed.add_field(name="Requester ID", value=str(interaction.user.id), inline=False)
            embed.add_field(name="Action", value=action, inline=False)
            embed.add_field(name="Start date", value=loa_date_display(start), inline=False)
            embed.add_field(name="End date", value=loa_date_display(end, end=True), inline=False)
            if action != "Request":
                embed.add_field(name="Previous end date", value=loa_date_display(current_end, end=True), inline=False)
                embed.add_field(name="Base record ID", value=str(active[0].id) if active else "0", inline=False)
            embed.add_field(name="Reason", value=reason, inline=False)
            embed.add_field(name="Status", value="Pending", inline=False)
            embed.set_footer(text=FOOTER_TEXT)
            # Requested channel also carries ticket logs; explicit multi-embed
            # notification keeps the legacy single-embed filter intact.
            message = await channel.send(content=founders.mention, embeds=[embed], view=LOAReviewView(),
                allowed_mentions=discord.AllowedMentions(everyone=False, roles=[founders], users=False, replied_user=False))
            if message is None:
                raise RuntimeError("LOA notification was filtered")
        except ValueError as exc:
            await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", str(exc)), ephemeral=True)
            return
        except (discord.HTTPException, RuntimeError):
            log.exception("Unable to submit LOA %s for %s", action, interaction.user.id)
            await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", "Your request could not be sent. Please try again or contact Ownership."), ephemeral=True)
            return
    details = [("Requester", interaction.user.mention)]
    if action != "End":
        if start is not None:
            details.append(("Start date", loa_date_display(start)))
        details.append(("Requested return", loa_date_display(end, end=True)))
    details.append(("Status", "**Pending founder review**"))
    await interaction.followup.send(
        embed=loa_feedback(f"{title} Submitted",
                           f"Your request has been sent to the founders. Use `/loa status` to view its progress.\n[View your submitted request]({message.jump_url})" if any(role.id == LOA_REVIEW_ROLE_ID for role in interaction.user.roles) else
                           "Your request has been sent to the founders. Use `/loa status` to view its progress.",
                           state="pending", fields=details),
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
    )


class LOARequestModal(discord.ui.Modal, title="Delta Air Lines | LOA Request"):
    start_date = discord.ui.TextInput(label="Start date (YYYY-MM-DD)", placeholder="2027-01-04", min_length=10, max_length=10)
    end_date = discord.ui.TextInput(label="End date (YYYY-MM-DD)", placeholder="2027-01-11", min_length=10, max_length=10)
    end_time = discord.ui.TextInput(label="End time (ET, HH:MM, 24-hour)", placeholder="17:30", min_length=5, max_length=5)
    reason = discord.ui.TextInput(label="Reason for leave", placeholder="Briefly explain your requested leave.", style=discord.TextStyle.paragraph, min_length=1, max_length=1000)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            start, end = parse_loa_dates(str(self.start_date), str(self.end_date), str(self.end_time))
        except ValueError as exc:
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", f"{exc} Run /loa request to try again."), ephemeral=True)
            return
        await loa_submit(interaction, "Request", str(self.reason).strip(), start, end)


class LOAExtensionModal(discord.ui.Modal, title="Delta Air Lines | LOA Extension"):
    end_date = discord.ui.TextInput(label="New end date (YYYY-MM-DD)", placeholder="2027-01-18", min_length=10, max_length=10)
    end_time = discord.ui.TextInput(label="New end time (ET, HH:MM)", placeholder="17:30", min_length=5, max_length=5)
    reason = discord.ui.TextInput(label="Reason for extension", style=discord.TextStyle.paragraph, min_length=1, max_length=1000)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            end = loa_parse_end(str(self.end_date), str(self.end_time))
        except ValueError as exc:
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", str(exc)), ephemeral=True)
            return
        await loa_submit(interaction, "Extension", str(self.reason).strip(), end=end)


class LOAEndModal(discord.ui.Modal, title="Delta Air Lines | End LOA"):
    reason = discord.ui.TextInput(label="Return to duty / reason (optional)", required=False, style=discord.TextStyle.paragraph, max_length=1000)

    async def on_submit(self, interaction: discord.Interaction):
        await loa_submit(interaction, "End", str(self.reason).strip() or "Ready to return to duty.")


class LOAStatusView(discord.ui.View):
    def __init__(self, owner_id, state, has_role):
        super().__init__(timeout=600)
        self.owner_id = owner_id
        self.pending_id = state[0][0].id if state[0] else None
        self.request.disabled = has_role or self.pending_id is not None
        self.extend.disabled = not has_role or state[1] is None or self.pending_id is not None
        self.end.disabled = not has_role or self.pending_id is not None
        self.withdraw.disabled = self.pending_id is None

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.guild_id != GUILD_ID or interaction.user.id != self.owner_id:
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "This is not your LOA status panel."), ephemeral=True)
            return False
        if not loa_has_access(interaction):
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", LOA_ACCESS_DENIED), ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Request LOA", style=discord.ButtonStyle.primary)
    async def request(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(LOARequestModal())

    @discord.ui.button(label="Request More Time", style=discord.ButtonStyle.primary)
    async def extend(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(LOAExtensionModal())

    @discord.ui.button(label="End LOA", style=discord.ButtonStyle.danger)
    async def end(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(LOAEndModal())

    @discord.ui.button(label="Withdraw Pending", style=discord.ButtonStyle.secondary)
    async def withdraw(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with interaction.client._loa_review_lock:
            try:
                member = await interaction.guild.fetch_member(interaction.user.id)
                if not loa_eligible(member):
                    raise ValueError(LOA_ACCESS_DENIED)
                channel, _, _ = loa_review_channel(interaction.guild)
                pending, _, _ = await loa_state(channel, interaction.client.user.id, interaction.user.id)
                if pending is None or pending[0].id != self.pending_id:
                    raise ValueError("That request is no longer pending. Refresh your status.")
                message, fields = pending
                embed = message.embeds[0]
                idx = next(i for i, field in enumerate(embed.fields) if field.name == "Status")
                embed.set_field_at(idx, name="Status", value="Withdrawn", inline=False)
                embed.colour = discord.Colour(0x95A5A6)
                await message.edit(embed=embed, view=LOAReviewView(completed=True), allowed_mentions=discord.AllowedMentions.none())
            except ValueError as exc:
                await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", str(exc)), ephemeral=True)
                return
            except discord.HTTPException:
                await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", "Unable to withdraw the request. Try again."), ephemeral=True)
                return
        await interaction.followup.send(embed=loa_feedback("LOA Request Withdrawn", "Your pending request has been withdrawn. Any previously approved LOA is unchanged. Use `/loa status` to refresh.", state="success"), ephemeral=True)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary, row=1)
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        await loa_show_status(interaction)


async def loa_show_status(interaction):
    if interaction.guild_id != GUILD_ID or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "Use /loa status in the Delta main server."), ephemeral=True)
        return
    if not loa_has_access(interaction):
        await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", LOA_ACCESS_DENIED), ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        async with interaction.client._loa_review_lock:
            channel, _, _ = loa_review_channel(interaction.guild)
            state = await loa_state(channel, interaction.client.user.id, interaction.user.id)
            member = await interaction.guild.fetch_member(interaction.user.id)
            if not loa_eligible(member):
                raise ValueError(LOA_ACCESS_DENIED)
            has_role = any(role.id == LOA_MEMBER_ROLE_ID for role in member.roles)
            embed = loa_status_embed(member, state)
            view = LOAStatusView(member.id, state, has_role)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    except ValueError as exc:
        await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", str(exc)), ephemeral=True)
    except discord.HTTPException:
        await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", "Could not retrieve your LOA status. Please try again."), ephemeral=True)


def register_loa(bot):
    bot._loa_review_lock = asyncio.Lock()
    bot._loa_expirations = {}
    bot._loa_restore_task = None
    bot.add_view(LOAReviewView())
    group = app_commands.Group(name="loa", description="Request and manage your leave of absence.")

    @group.command(name="request", description="Request leave of absence using a popup form.")
    async def request(interaction: discord.Interaction):
        if interaction.guild_id != GUILD_ID:
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "Use /loa request in the Delta main server."), ephemeral=True)
            return
        if not loa_has_access(interaction):
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", LOA_ACCESS_DENIED), ephemeral=True)
            return
        await interaction.response.send_modal(LOARequestModal())

    @group.command(name="status", description="View your LOA, request more time, or request to end it.")
    async def status(interaction: discord.Interaction):
        await loa_show_status(interaction)

    @group.command(name="notify", description="Founders: resend a member’s latest approved or denied LOA decision.")
    @app_commands.describe(user="Member whose latest LOA decision should be sent")
    async def notify(interaction: discord.Interaction, user: discord.Member):
        if (interaction.guild_id != GUILD_ID or not isinstance(interaction.user, discord.Member)
                or not any(role.id == LOA_REVIEW_ROLE_ID for role in interaction.user.roles)):
            await interaction.response.send_message(embed=loa_feedback("LOA Request Unavailable", "Only members with the Founders role may send LOA notices."), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with bot._loa_review_lock:
                channel, _, _ = loa_review_channel(interaction.guild)
                member = await interaction.guild.fetch_member(user.id)
                fields = await loa_latest_decision(channel, bot.user.id, user.id)
                if not fields:
                    raise ValueError("No approved or denied LOA decision was found for that member.")
                status = fields["Status"]
                end = loa_record_date(fields.get("End date"), end=True)
                current = any(role.id == LOA_MEMBER_ROLE_ID for role in member.roles) and end is not None and end > loa_now()
                await loa_send_notice(member, fields, status, current=current)
            await interaction.followup.send(
                embed=loa_feedback("LOA Notification Delivered", "The official LOA decision has been successfully sent via direct message.",
                                   state="success", fields=(("Recipient", user.mention), ("Decision", f"**{status}**"))),
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
            )
        except ValueError as exc:
            await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", str(exc)), ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send(embed=loa_feedback("LOA Request Unavailable", "The LOA notice could not be delivered. Check the member's DM settings and try again."), ephemeral=True)

    bot.tree.add_command(group)


class DeltaBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=None,
            tree_cls=DeltaCommandTree,
        )
        self._rr_lock = asyncio.Lock()
        self._active_purges: set[int] = set()
        self._newsletter_running = False
        self._active_ticket_closes: set[int] = set()
        self._ticket_typing_cooldown: set[int] = set()
        self._scheduled_ticket_closes: dict[int, asyncio.Task] = {}
        self._scheduling_ticket_closes: set[int] = set()
        self._automod_deletions: set[int] = set()
        self.raid_guard = RaidGuard(self, GUILD_ID)
        self._dm_prompted_users: set[int] = set()
        # Runtime ticket sanctions. Values are (kind, UNIX expiry); None expiry is permanent.
        self.ticket_restrictions: dict[int, tuple[str, float | None]] = {}
        self.admin_undo_actions: list[tuple] = []
        self.processed_dm_messages: set[int] = set()
        self.processed_reply_interactions: set[int] = set()
        self.started_monotonic = time.monotonic()

    async def setup_hook(self) -> None:
        self.add_view(TicketActionView())
        self.add_view(ServerAssistancePanelView(self))
        register_commands(self.tree)
        register_loa(self)
        register_reaction_roles(self)
        self.raid_guard.register_exception_command(self.tree)
        # Extensions must be registered before copy_global_to, not during sync.
        import runtime_ticket_controls
        runtime_ticket_controls.register_extra_commands(self.tree)
        @self.tree.command(name="web-news", description="Ownership: publish a Delta website news article")
        @discord.app_commands.describe(title="Article headline", body="Article text; paste Discord custom emojis directly", publish="Publish immediately (default: yes)")
        async def web_news(interaction: discord.Interaction, title: str, body: str, publish: bool = True):
            if interaction.guild_id != GUILD_ID:
                await interaction.response.send_message("Use this in the Delta main server.", ephemeral=True)
                return
            secret = os.getenv("DELTA_FLIGHT_API_SECRET", "")
            base = os.getenv("DELTA_WEBSITE_URL", "https://roblox-delta-web.vercel.app").rstrip("/")
            if len(secret) < 32 or not base.startswith("https://"):
                await interaction.response.send_message("Website integration is not configured. Contact Ownership.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True)
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
                    async with session.post(base + "/internal/news/publish", headers={"Authorization": "Bearer " + secret}, json={"actor_id": str(interaction.user.id), "title": title, "body": body, "published": publish}) as response:
                        result = await response.json()
                        if response.status != 200:
                            await interaction.followup.send("News was not saved: " + str(result.get("detail", "Website request failed"))[:300], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                            return
                article_id = int(result["id"])
                link = base + (f"/news#news-article-{article_id}" if result["published"] else "/owner#news-article-editor")
                await interaction.followup.send(("Article published: " if result["published"] else "Draft saved: ") + link, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
                await interaction.followup.send("Could not confirm the website response. Check the newsroom before retrying.", ephemeral=True)

        await self._sync_application_commands()

    async def _sync_application_commands(self) -> None:
        """Replace stale commands and retry guild sync for deployment startup."""
        target_guild = discord.Object(id=GUILD_ID)
        # copy_global_to does not remove obsolete guild commands by itself. Clear
        # the local guild set first so the next sync exactly matches this release.
        self.tree.clear_commands(guild=target_guild)
        self.tree.copy_global_to(guild=target_guild)
        self.tree.clear_commands(guild=None)
        for attempt in range(1, 4):
            try:
                await self.tree.sync()
                synced = await self.tree.sync(guild=target_guild)
            except discord.HTTPException as exc:
                if attempt == 3:
                    log.exception(
                        "Application command sync failed after %d attempts for guild %s.",
                        attempt,
                        GUILD_ID,
                    )
                    raise
                log.warning(
                    "Application command sync attempt %d failed for guild %s: %s. Retrying.",
                    attempt,
                    GUILD_ID,
                    exc,
                )
                await asyncio.sleep(attempt * 3)
                continue
            log.info(
                "Synced %d application command(s) to guild %s on attempt %d: %s",
                len(synced),
                GUILD_ID,
                attempt,
                ", ".join(command.name for command in synced),
            )
            return

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await rr_handle(self, payload, True)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await rr_handle(self, payload, False)

    async def on_ready(self) -> None:
        global XMARK_EMOJI
        # Resolve the server-owned X mark once so every later error embed uses
        # the same custom status language as successful CheckMark responses.
        XMARK_EMOJI = delta_status_emoji(self.get_guild(GUILD_ID), success=False)
        log.info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "unknown")
        log.info(
            "Delta Air Lines HelpDesk %s is online | branch=%s | commit=%s | host=%s.",
            BOT_VERSION,
            deployed_branch(),
            deployed_source(),
            hosting_environment(),
        )
        try:
            await self.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.watching,
                    # Discord activity names do not render custom emoji markup.
                    name="Staff not claim their tickets smh❄️✈️",
                )
            )
        except (discord.HTTPException, aiohttp.ClientError, OSError, TypeError) as exc:
            log.warning("Could not set bot presence; continuing update delivery: %s", exc)

        authorized_guild = self.get_guild(GUILD_ID)
        self._validate_startup_configuration(authorized_guild)
        if authorized_guild is not None:
            if self._loa_restore_task is None or self._loa_restore_task.done():
                self._loa_restore_task = asyncio.create_task(loa_restore_expirations(self, authorized_guild))
            category = authorized_guild.get_channel(TICKET_CATEGORY_ID)
            if isinstance(category, discord.CategoryChannel):
                for channel in category.text_channels:
                    if is_ticket_channel(channel):
                        marker = get_topic_value(channel.topic or "", TICKET_SCHEDULE_MARKER)
                        if marker:
                            start_scheduled_ticket_close(self, channel, marker)
            await self._grant_executive_ticket_access(authorized_guild)
            await self.raid_guard.install_native(authorized_guild)
        # A push is not necessarily the last deployment of this release.
        # Schedule only the finalized version, and never reschedule on reconnect.
        if release_announcement_ready():
            if getattr(self, "_release_announcement_scheduled_version", None) != BOT_VERSION:
                self._release_announcement_scheduled_version = BOT_VERSION
                self._release_announcement_task = asyncio.create_task(
                    self._announce_final_release()
                )
        else:
            log.info("HelpDesk v%s release is not finalized; no announcement.", BOT_VERSION)

        for guild in self.guilds:
            if guild.id != GUILD_ID:
                log.warning(
                    "Ignoring unauthorized guild %s (%s); no commands are synced there.",
                    guild.name,
                    guild.id,
                )

    async def _grant_executive_ticket_access(self, guild: discord.Guild) -> None:
        """Secure partnership tickets and retain executive access to other tickets."""
        category = guild.get_channel(TICKET_CATEGORY_ID)
        if not isinstance(category, discord.CategoryChannel):
            return
        secured = failed = 0
        for channel in category.text_channels:
            if not is_ticket_channel(channel):
                continue
            if is_partnership_ticket(channel):
                try:
                    desired = partnership_overwrites(guild)
                    topic = channel.topic or ""
                    assigned = get_ticket_support_ids(topic)
                    claimant = get_topic_value(topic, DM_TICKET_CLAIM_MARKER)
                    # Remove old leadership assignments without disturbing founder claims.
                    member_ids = assigned | ({int(claimant)} if claimant and claimant.isdigit() else set())
                    allowed = set()
                    for member_id in member_ids:
                        member = guild.get_member(member_id)
                        if member is None:
                            try:
                                member = await guild.fetch_member(member_id)
                            except discord.NotFound:
                                continue
                        if is_admin(member):
                            allowed.add(member_id)
                    updated = set_ticket_support_ids(topic, assigned & allowed)
                    if claimant and (not claimant.isdigit() or int(claimant) not in allowed):
                        updated = set_topic_value(updated, DM_TICKET_CLAIM_MARKER, None)
                    if channel.overwrites != desired or topic != updated:
                        await channel.edit(overwrites=desired, topic=updated, reason="Restrict partnership tickets to Founders only")
                    secured += 1
                except (discord.HTTPException, ValueError) as exc:
                    failed += 1
                    log.error("Could not secure partnership ticket %s: %s", channel.id, exc)
                continue
            for role_id in EXECUTIVE_TICKET_ROLE_IDS:
                role = guild.get_role(role_id)
                if role is None:
                    log.warning("Executive ticket role %s not found", role_id)
                    continue
                overwrite = channel.overwrites_for(role)
                permissions = ("view_channel", "send_messages", "read_message_history",
                               "manage_channels", "manage_permissions", "manage_messages")
                if all(getattr(overwrite, name) is True for name in permissions):
                    continue
                for name in permissions:
                    setattr(overwrite, name, True)
                try:
                    await channel.set_permissions(role, overwrite=overwrite,
                                                  reason="CEO/COO access to all HelpDesk tickets")
                except (discord.Forbidden, discord.HTTPException) as exc:
                    log.warning("Could not update executive access for ticket %s: %s", channel.id, exc)

        log.info("Partnership privacy reconciliation: %d secured, %d failed", secured, failed)
        bypass_roles = [role.name for role in guild.roles if role.permissions.administrator and role.id != ADMIN_ROLE_ID and not role.managed]
        if bypass_roles:
            log.warning("Partnership privacy: Administrator bypass is possible via roles: %s", ", ".join(bypass_roles))
        else:
            log.info("Partnership privacy: no non-founder unmanaged Administrator roles found.")

    def _validate_startup_configuration(self, guild: discord.Guild | None) -> None:
        """Log every invalid Discord resource ID without stopping the bot."""
        if guild is None:
            log.warning(
                "Startup validation: guild %s was not found; all dependent resources are unavailable.",
                GUILD_ID,
            )
            return

        checks = (
            ("ticket category", TICKET_CATEGORY_ID, discord.CategoryChannel),
            ("transcript/log channel", TRANSCRIPT_CHANNEL_ID, discord.TextChannel),
        )
        invalid = False
        for label, resource_id, expected_type in checks:
            resource = guild.get_channel(resource_id)
            if not isinstance(resource, expected_type):
                invalid = True
                log.warning(
                    "Startup validation: configured %s ID %s is missing or has the wrong type.",
                    label,
                    resource_id,
                )
        for label, role_id in (("staff role", STAFF_ROLE_ID), ("admin role", ADMIN_ROLE_ID), ("CEO role", 1539005018240319581), ("COO role", 1539005018894508044)):
            if guild.get_role(role_id) is None:
                invalid = True
                log.warning(
                    "Startup validation: configured %s ID %s was not found.",
                    label,
                    role_id,
                )
        if not invalid:
            log.info("Startup validation passed for guild %s (%s).", guild.name, guild.id)

    async def _announce_final_release(self) -> None:
        """Allow the final deployment to settle before announcing the release."""
        await asyncio.sleep(RELEASE_ANNOUNCEMENT_DELAY_SECONDS)
        if not release_announcement_ready():
            return
        if not await self._post_release_update():
            return

        # The founder gets the confirmation only when an actual finalized
        # announcement has been posted, not once for every pushed commit.
        try:
            founder = await self.fetch_user(1263248306264608871)
            await founder.send(
                f"**Delta HelpDesk — Update {BOT_VERSION}**\n"
                f"Deployment: `{deployed_source()}`\n"
                "Final release is live. One update was posted to #server-logs.",
                file=divider_file(), allowed_mentions=discord.AllowedMentions.none()
            )
        except (discord.Forbidden, discord.HTTPException, aiohttp.ClientError, OSError) as exc:
            log.warning("Could not DM the finalized release to founder: %s", exc)

    async def _post_release_update(self) -> bool:
        """Post at most one announcement per finalized HelpDesk version."""
        if not release_announcement_ready():
            log.info("Skipping intermediate commit %s (HelpDesk %s).", deployed_source(), BOT_VERSION)
            return False

        channel = self.get_channel(UPDATE_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel):
            try:
                fetched = await self.fetch_channel(UPDATE_CHANNEL_ID)
            except (discord.Forbidden, discord.NotFound, discord.HTTPException, aiohttp.ClientError, OSError) as exc:
                log.warning("Cannot find #server-logs for release announcement: %s", exc)
                return False
            channel = fetched if isinstance(fetched, discord.TextChannel) else None
        if channel is None or channel.guild.id != GUILD_ID or self.user is None:
            log.warning("Release announcement skipped: no authorized logs channel or bot not ready.")
            return False

        source = deployed_source()
        deployment_marker = f"{DEPLOYMENT_SOURCE_MARKER} `{source}`"
        version_pattern = re.compile(
            r"Delta HelpDesk — Update " + re.escape(BOT_VERSION) + r"(?![\d.])"
        )
        # Do not post anything if we cannot inspect previous announcements.
        # Prior code posted blindly when history was unavailable.
        recent: list[discord.Message] = []
        history_read = False
        for attempt in range(1, 3):
            try:
                recent = [message async for message in channel.history(limit=500)]
                history_read = True
                break
            except discord.Forbidden as exc:
                log.warning("No permission to read release history; announcement withheld: %s", exc)
                return False
            except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
                if attempt == 2:
                    log.warning("Cannot confirm past release announcements; withheld: %s", exc)
                    return False
                await asyncio.sleep(3)

        if not history_read:
            return False
        if any(
            is_release_update_message(message, self.user.id)
            and version_pattern.search(message.content)
            for message in recent
        ):
            log.info("HelpDesk v%s already announced; no duplicate.", BOT_VERSION)
            return False

        if not release_announcement_ready():
            return False
        try:
            update_text = build_release_update_message()
            if len(update_text) > 2000:
                marker = (
                    f"\n-# {deployment_marker}\n"
                    "<:WingPinLogo:1540927847709802607> **Keep Climbing, Delta Air Lines.**"
                )
                update_text = update_text[: 1990 - len(marker)].rstrip() + "\n…" + marker
            announcement = await channel.send(update_text, file=divider_file(), allowed_mentions=discord.AllowedMentions.none())
            if announcement is None:
                log.error("Final release announcement was suppressed by a log filter.")
                return False
            log.info("Posted finalized HelpDesk %s (commit %s) to channel %s: message %s.",
                     BOT_VERSION, source, channel.id, announcement.id)
            return True
        except (discord.Forbidden, discord.HTTPException, aiohttp.ClientError, OSError) as exc:
            log.warning("Finalized HelpDesk release announcement failed: %s", exc)
            return False

    async def on_guild_join(self, guild: discord.Guild) -> None:
        """Keep unauthorized guilds inert without ever removing the bot itself."""
        if guild.id != GUILD_ID:
            log.warning(
                "Joined unauthorized guild %s (%s); commands and tickets are disabled there.",
                guild.name,
                guild.id,
            )

    def _is_lounge(self, channel: discord.abc.GuildChannel | discord.Thread) -> bool:
        if channel.guild.id != GUILD_ID:
            return False
        if LOUNGE_CHANNEL_ID:
            return channel.id == LOUNGE_CHANNEL_ID
        return isinstance(channel, discord.TextChannel) and channel.name.casefold() == "lounge"

    def _skip_server_message_log(self, channel_id: int) -> bool:
        """Never re-log the log channels or their threads."""
        if channel_id in {SERVER_LOG_CHANNEL_ID, TRANSCRIPT_CHANNEL_ID}:
            return True
        channel = self.get_channel(channel_id)
        if is_partnership_ticket(channel) or getattr(channel, "topic", None) == PARTNERSHIP_ARCHIVE_TOPIC:
            return True
        parent = getattr(channel, "parent", None)
        return any(
            getattr(item, "id", None) in {SERVER_LOG_CHANNEL_ID, TRANSCRIPT_CHANNEL_ID}
            or getattr(item, "name", "").casefold() == "server-logs"
            for item in (channel, parent) if item is not None
        )

    def _can_log_message_content(self, channel_id: int) -> bool:
        """Avoid copying restricted-channel conversations to a broader audience."""
        channel = self.get_channel(channel_id)
        if channel is None:
            return False
        if isinstance(channel, discord.Thread):
            if channel.is_private() or channel.parent is None:
                return False
            channel = channel.parent
        return channel.permissions_for(channel.guild.default_role).view_channel

    def _message_log_content(self, message: discord.Message) -> str:
        if not self._can_log_message_content(message.channel.id):
            return "*(restricted channel — content not copied)*"
        text = safe_log_text(message.content, 1100)
        if message.attachments:
            names = ", ".join(attachment.filename for attachment in message.attachments)
            text += f"\n**Attachments ({len(message.attachments)}):** {safe_log_text(names, 500)}"
        if message.embeds:
            text += f"\n**Embeds:** {len(message.embeds)}"
        return text

    async def _send_server_log(
        self,
        title: str,
        description: str,
        *,
        color: int = DELTA_BLUE,
    ) -> None:
        """Send a server event to the configured logs channel without disrupting it."""
        guild = self.get_guild(GUILD_ID)
        if guild is None:
            return
        channel = await _resolve_ticket_close_logs(guild)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID or channel.permissions_for(guild.default_role).view_channel:
            log.warning('Server log destination unavailable or public: %s', title)
            return
        embed = discord.Embed(title=title[:256], description=description[:4096], color=color)
        embed.set_footer(text=FOOTER_TEXT)
        embed.timestamp = discord.utils.utcnow()
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            log.warning("Could not write %s log: %s", title, exc)

    async def _moderate_lounge_message(self, message: discord.Message) -> bool:
        """Delete configured offensive language in #lounge and record the action."""
        if self.raid_guard.enforcement_exempt(message.author.id):
            return False
        if not isinstance(message.channel, discord.TextChannel) or not self._is_lounge(message.channel):
            return False
        blocked_term = find_blocked_term(message.content)
        if blocked_term is None:
            return False

        self._automod_deletions.add(message.id)
        if len(self._automod_deletions) > 10_000:
            self._automod_deletions.pop()
        try:
            await message.delete(reason="Delta AutoMod: offensive language in #lounge")
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            self._automod_deletions.discard(message.id)
            log.warning("AutoMod could not delete message %s: %s", message.id, exc)
            return False

        try:
            await message.channel.send(
                f"{message.author.mention}, that message was removed because offensive language "
                "is not allowed in this channel.",
                delete_after=8,
                allowed_mentions=discord.AllowedMentions(users=True),
            )
        except (discord.Forbidden, discord.HTTPException):
            log.warning("AutoMod removed message %s but could not post its warning.", message.id)

        await self._send_server_log(
            "AutoMod Action",
            f"**Member:** {message.author} (`{message.author.id}`)\n"
            f"**Channel:** {message.channel.mention}\n"
            f"**Matched rule:** `{blocked_term}`\n"
            f"**Message:** {safe_log_text(message.content)}",
            color=DELTA_RED,
        )
        return True

    async def on_webhooks_update(self, channel) -> None:
        await self.raid_guard.on_webhooks_update(channel)

    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        """Discord audit events supply authoritative moderator attribution."""
        if entry.guild.id != GUILD_ID:
            return
        await self.raid_guard.on_audit(entry)
        action = entry.action.name
        # Bot-created DM tickets already have a dedicated creation log. Audit
        # delivery may arrive before the channel is cached, so read its original
        # topic from the audit changes or use the bot's ticket creation reason.
        if action == "channel_create" and self.user is not None:
            actor_id = getattr(entry, "user_id", None) or getattr(entry.user, "id", None)
            if actor_id == self.user.id:
                topic = getattr(entry.after, "topic", None)
                if not isinstance(topic, str):
                    topic = getattr(entry.target, "topic", None)
                if (
                    (entry.reason or "").startswith("DM HelpDesk ticket opened by ")
                    or (
                        isinstance(topic, str)
                        and (
                            get_topic_value(topic, DM_TICKET_OWNER_MARKER) is not None
                            or get_topic_value(topic, DM_TICKET_CATEGORY_MARKER) is not None
                        )
                    )
                ):
                    return
        # Message deletes have separate gateway logs; this records the moderator action.
        target = entry.target
        if is_partnership_ticket(target) or getattr(target, "topic", None) == PARTNERSHIP_ARCHIVE_TOPIC:
            return
        actor = entry.user
        details = [
            f"**Action:** {action.replace('_', ' ').title()}",
            f"**Target:** {target} (`{getattr(target, 'id', 'Unknown')}`)",
            f"**Executed by:** {actor or 'Unknown'} (`{getattr(actor, 'id', 'Unknown')}`)",
            f"**Reason:** {entry.reason or 'Not provided'}",
            f"**Audit entry:** `{entry.id}`",
        ]
        for label, diff in (("Before", entry.before), ("After", entry.after)):
            changes = ", ".join(f"{key}: {value}" for key, value in diff)
            if changes:
                details.append(f"**{label}:** {changes[:900]}")
        await self._send_server_log("Audit — " + action.replace('_', ' ').title(), "\n".join(details),
                                    color=DELTA_RED if any(x in action for x in ('delete','kick','ban','prune')) else DELTA_BLUE)

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id != GUILD_ID or self._skip_server_message_log(payload.channel_id):
            return
        await self._send_server_log("Messages Bulk Deleted",
            f"**Channel:** <#{payload.channel_id}>\n**Count:** {len(payload.message_ids)}\n"
            f"**Cached messages:** {len(payload.cached_messages)}\n"
            + "**Message IDs:** " + ", ".join(str(x) for x in sorted(payload.message_ids))[:3000],
            color=DELTA_RED)

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        if (
            payload.guild_id != GUILD_ID
            or payload.cached_message is not None
            or self._skip_server_message_log(payload.channel_id)
            or not any(field in payload.data for field in ("content", "attachments"))
        ):
            return
        channel = self.get_channel(payload.channel_id)
        author = payload.data.get("author") or {}
        if channel is not None and hasattr(channel, "fetch_message"):
            try:
                edited = await channel.fetch_message(payload.message_id)
                if await self.raid_guard.inspect(edited):
                    return
                if edited.author.bot:
                    return
                author = {"id": edited.author.id, "bot": False}
            except discord.HTTPException:
                pass
        if author.get("bot"):
            return
        content = "*(not included in event)*"
        if self._can_log_message_content(payload.channel_id):
            if "content" in payload.data:
                content = safe_log_text(payload.data["content"] or "", 1100)
            if "attachments" in payload.data:
                content += f"\n**Attachments:** {len(payload.data['attachments'] or [])}"
        else:
            content = "*(restricted channel — content not copied)*"
        author_id = author.get("id")
        member = f"<@{author_id}> (`{author_id}`)" if author_id else "Unknown"
        await self._send_server_log(
            "Message Edited (uncached)",
            f"**Member:** {member}\n"
            f"**Channel:** <#{payload.channel_id}>\n**Message ID:** `{payload.message_id}`\n"
            f"**Before:** Unavailable (not cached)\n**After:** {content}\n"
            f"[Jump to message](https://discord.com/channels/{payload.guild_id}/{payload.channel_id}/{payload.message_id})",
        )

    async def on_automod_action(self, execution: discord.AutoModAction) -> None:
        if execution.guild_id != GUILD_ID:
            return
        await self.raid_guard.on_native(execution)
        await self._send_server_log("Discord AutoMod Action",
            f"**Member:** <@{execution.user_id}>\n**Rule ID:** `{execution.rule_id}`\n"
            f"**Action:** {execution.action}\n**Channel:** <#{execution.channel_id}>",
            color=DELTA_RED)

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        if member.guild.id != GUILD_ID:
            return
        changes = []
        if before.channel != after.channel:
            changes.extend([
                f"**From:** {before.channel.mention if before.channel else 'Disconnected'}",
                f"**To:** {after.channel.mention if after.channel else 'Disconnected'}",
            ])
        for label, field in (("Server mute", "mute"), ("Server deafen", "deaf")):
            if getattr(before, field) != getattr(after, field):
                changes.append(f"**{label}:** {'Enabled' if getattr(after, field) else 'Disabled'}")
        if changes:
            await self._send_server_log(
                "Voice Channel Changed" if before.channel != after.channel else "Voice Moderation Changed",
                f"**Member:** {member.mention} (`{member.id}`)\n" + "\n".join(changes),
            )

    async def on_member_join(self, member: discord.Member) -> None:
        if member.guild.id == GUILD_ID:
            await self.raid_guard.on_join(member)
            await self._send_server_log(
                "Member Joined",
                f"**Member:** {member.mention} (`{member.id}`)\n"
                f"**Account created:** {discord.utils.format_dt(member.created_at, 'F')}",
            )

    async def on_member_remove(self, member: discord.Member) -> None:
        if member.guild.id == GUILD_ID:
            await self._send_server_log(
                "Member Left",
                f"**Member:** {member} (`{member.id}`)\n"
                "**Note:** See audit entry for any kick or ban; departure alone does not establish cause.",
                color=DELTA_RED,
            )

    async def on_member_ban(self, guild: discord.Guild, user: discord.User) -> None:
        if guild.id == GUILD_ID:
            await self._send_server_log(
                "Moderation — Member Banned",
                f"**Member:** {user} (`{user.id}`)",
                color=DELTA_RED,
            )

    async def on_member_unban(self, guild: discord.Guild, user: discord.User) -> None:
        if guild.id == GUILD_ID:
            await self._send_server_log(
                "Moderation — Member Unbanned",
                f"**Member:** {user} (`{user.id}`)",
            )

    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if after.guild.id != GUILD_ID:
            return
        changes: list[str] = []
        if before.nick != after.nick:
            changes.append(f"**Nickname:** `{before.nick or before.name}` → `{after.nick or after.name}`")
        if before.roles != after.roles:
            before_ids = {role.id for role in before.roles}
            after_ids = {role.id for role in after.roles}
            added = [role.mention for role in after.roles if role.id not in before_ids]
            removed = [role.name for role in before.roles if role.id not in after_ids]
            if added:
                changes.append(f"**Roles added:** {', '.join(added)}")
            if removed:
                changes.append(f"**Roles removed:** {', '.join(removed)}")
        if before.timed_out_until != after.timed_out_until:
            timeout = (
                discord.utils.format_dt(after.timed_out_until, "F")
                if after.timed_out_until is not None
                else "Removed"
            )
            changes.append(f"**Timeout:** {timeout}")
        if changes:
            await self._send_server_log(
                "Moderation — Member Updated",
                f"**Member:** {after.mention} (`{after.id}`)\n" + "\n".join(changes),
            )

    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if (
            before.guild is None
            or before.guild.id != GUILD_ID
            or self._skip_server_message_log(before.channel.id)
            or (
                before.content == after.content
                and [a.id for a in before.attachments] == [a.id for a in after.attachments]
            )
        ):
            return
        if await self.raid_guard.inspect(after):
            return
        if after.author.bot:
            return
        if await self._moderate_lounge_message(after):
            return
        await self._send_server_log(
            "Message Edited",
            f"**Member:** {after.author} (`{after.author.id}`)\n"
            f"**Channel:** {after.channel.mention}\n"
            f"**Message ID:** `{after.id}`\n"
            f"**Before:** {self._message_log_content(before)}\n"
            f"**After:** {self._message_log_content(after)}\n"
            f"[Jump to message]({after.jump_url})",
        )

    async def on_message_delete(self, message: discord.Message) -> None:
        if message.id in self._automod_deletions:
            self._automod_deletions.discard(message.id)
            return
        if message.guild is None or message.guild.id != GUILD_ID or self._skip_server_message_log(message.channel.id):
            return
        await self._send_server_log(
            "Message Deleted",
            f"**Member:** {message.author} (`{message.author.id}`)\n"
            f"**Channel:** {message.channel.mention}\n"
            f"**Message ID:** `{message.id}`\n"
            f"**Message:** {self._message_log_content(message)}\n"
            "**Deleted by:** Check moderation audit log; gateway does not identify the deleter.",
            color=DELTA_RED,
        )

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        """Record uncached deletions that do not produce on_message_delete."""
        if payload.cached_message is not None or payload.guild_id != GUILD_ID or self._skip_server_message_log(payload.channel_id):
            return
        if payload.message_id in self._automod_deletions:
            self._automod_deletions.discard(payload.message_id)
            return
        channel = self.get_channel(payload.channel_id)
        channel_text = getattr(channel, "mention", f"`{payload.channel_id}`")
        await self._send_server_log(
            "Message Deleted",
            f"**Message ID:** `{payload.message_id}`\n"
            f"**Channel:** {channel_text}\n"
            "**Message:** *(content was not cached)*",
            color=DELTA_RED,
        )

    async def on_raw_typing(self, payload: discord.RawTypingEvent) -> None:
        """Mirror customer DM typing into their existing private support ticket."""
        # Raw events work even when a customer's DM and user are not cached.
        # Ignore all server typing (including our own mirrored indicator).
        if payload.guild_id is not None or self.user is None or payload.user_id == self.user.id:
            return
        if getattr(payload.user, "bot", False):
            return

        guild = self.get_guild(GUILD_ID)
        if guild is None:
            return
        restriction = self.ticket_restrictions.get(payload.user_id)
        if restriction is not None:
            _, expires_at = restriction
            if expires_at is None or expires_at > time.time():
                return

        ticket = await find_existing_ticket(guild, discord.Object(id=payload.user_id))
        if (
            ticket is None
            or ticket.id in self._active_ticket_closes
            or ticket.id in self._ticket_typing_cooldown
            or ticket.permissions_for(guild.default_role).view_channel
        ):
            return

        # A single native typing signal expires automatically. Renew it only
        # when Discord sends another customer typing event; never poll drafts.
        self._ticket_typing_cooldown.add(ticket.id)
        asyncio.get_running_loop().call_later(
            4, self._ticket_typing_cooldown.discard, ticket.id
        )
        try:
            await ticket.typing()
        except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
            log.debug("Could not mirror typing in ticket %s: %s", ticket.id, exc)

    async def on_message(self, message: discord.Message) -> None:
        """Relay customer DMs and claimed support-channel replies."""
        if await self.raid_guard.inspect(message):
            return
        if message.author.bot:
            return

        if message.guild is not None and await self._moderate_lounge_message(message):
            return

        if isinstance(message.channel, discord.DMChannel):
            if message.id in self.processed_dm_messages:
                return
            self.processed_dm_messages.add(message.id)
            if len(self.processed_dm_messages) > 10_000:
                self.processed_dm_messages.pop()

            target_guild = self.get_guild(GUILD_ID)
            if target_guild is None:
                await message.channel.send(embed=error_embed("I could not connect your ticket just now. Please try again shortly."))
                return
            try:
                member = target_guild.get_member(message.author.id) or await target_guild.fetch_member(
                    message.author.id
                )
            except discord.NotFound:
                await message.channel.send(NON_MEMBER_MESSAGE, view=NonMemberView(self, message.author.id))
                return
            except discord.HTTPException as exc:
                log.warning("Could not verify server membership for %s: %s", message.author.id, exc)
                await message.channel.send(embed=error_embed("I could not verify your server membership."))
                return

            category = self.get_channel(TICKET_CATEGORY_ID)
            if (
                not isinstance(category, discord.CategoryChannel)
                or category.guild.id != target_guild.id
            ):
                await message.channel.send(embed=error_embed("I could not connect your ticket just now. Please try again shortly."))
                return

            restriction = self.ticket_restrictions.get(message.author.id)
            if restriction is not None:
                kind, expires_at = restriction
                if expires_at is None or expires_at > time.time():
                    duration = "permanently" if expires_at is None else f"for another {max(1, int((expires_at - time.time()) / 60) + 1)} minute(s)"
                    await message.channel.send(f"You have been **{kind}** from creating tickets {duration}.")
                    return
                self.ticket_restrictions.pop(message.author.id, None)

            ticket = await find_existing_ticket(category.guild, member)
            if ticket is not None:
                try:
                    await relay_customer_message(message, ticket)
                except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
                    log.error("Could not relay DM from %s: %s", message.author.id, exc)
                    await message.channel.send(embed=error_embed("I could not forward that message. Please try again."))
                return

            if message.author.id not in self._dm_prompted_users:
                self._dm_prompted_users.add(message.author.id)
                await message.channel.send(
                    PANEL_MESSAGE,
                    view=DMAssistancePanelView(self, message.author.id),
                )
            return

        if isinstance(message.channel, discord.TextChannel):
            # Ticket-channel chat is internal discussion. Only /reply deliberately
            # sends content to the customer, so ordinary staff messages receive no
            # relay, reaction, or warning.
            return



def run_health_server() -> None:
    """Tiny HTTP server so Render's free Web Service sees an open port."""
    port = int(os.getenv("PORT", "8080"))

    class Handler(BaseHTTPRequestHandler):
        _HTML = b"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Delta Air Lines HelpDesk &mdash; Status</title>
  <style>
    *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      background: #0a0a0a;
      color: #f0f0f0;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 24px;
    }
    .card {
      background: #161616;
      border: 1px solid #2a2a2a;
      border-radius: 12px;
      padding: 40px 48px;
      text-align: center;
      max-width: 440px;
      width: 90%;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: #0f2e1a;
      color: #4ade80;
      border: 1px solid #166534;
      border-radius: 999px;
      padding: 6px 16px;
      font-size: 13px;
      font-weight: 600;
      margin-bottom: 20px;
    }
    .dot {
      width: 8px; height: 8px;
      border-radius: 50%;
      background: #4ade80;
      animation: pulse 2s ease-in-out infinite;
    }
    @keyframes pulse {
      0%, 100% { opacity: 1; }
      50% { opacity: 0.3; }
    }
    h1 {
      font-size: 22px;
      font-weight: 700;
      color: #ffffff;
      margin-bottom: 8px;
    }
    .airline {
      color: #C8102E;
      font-weight: 800;
    }
    p {
      font-size: 14px;
      color: #888;
      line-height: 1.6;
    }
    .divider {
      height: 3px;
      background: linear-gradient(90deg, #C8102E, #003087);
      border-radius: 2px;
      margin-top: 28px;
    }
    footer {
      font-size: 12px;
      color: #444;
    }
  </style>
</head>
<body>
  <div class="card">
    <div class="badge"><span class="dot"></span>All Systems Operational</div>
    <h1><span class="airline">Delta Air Lines</span><br>HelpDesk Bot</h1>
    <p>The Discord support bot is running and actively serving tickets.<br>Version __BOT_VERSION__ &bull; Source __SOURCE__<br>Keep Climbing.</p>
    <div class="divider"></div>
  </div>
  <footer>Delta Air Lines &mdash; Automated Service Monitor</footer>
</body>
</html>"""

        def _body(self) -> bytes:
            return self._HTML.replace(
                b"__BOT_VERSION__", BOT_VERSION.encode("ascii")
            ).replace(b"__SOURCE__", deployed_source().encode("ascii"))

        def _send_headers(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Delta-Bot-Version", BOT_VERSION)
            self.send_header("X-Git-Commit", deployed_source())
            self.end_headers()

        def do_GET(self) -> None:
            body = self._body()
            self._send_headers(body)
            self.wfile.write(body)

        def do_HEAD(self) -> None:
            self._send_headers(self._body())

        def log_message(self, *args) -> None:
            pass  # Silence HTTP access logs

    server = HTTPServer(("0.0.0.0", port), Handler)
    server.serve_forever()


def run_bot_forever(token: str) -> None:
    """Restart the Discord client when a temporary network failure stops it."""
    while True:
        bot = DeltaBot()
        try:
            bot.run(token, log_handler=None)
        except discord.LoginFailure:
            # A revoked or malformed token requires an operator to update Render.
            raise
        except (aiohttp.ClientError, discord.HTTPException, OSError) as exc:
            delay = DISCORD_RECONNECT_DELAY
            if isinstance(exc, discord.HTTPException) and exc.status == 429:
                # Cloudflare/Discord may throttle startup requests without a JSON
                # retry_after body. Respect Retry-After and use a long cooldown.
                delay = 900
                try:
                    delay = max(delay, float(exc.response.headers.get("Retry-After", "0")))
                except (AttributeError, TypeError, ValueError):
                    pass
                log.warning("Discord rate limited the connection (HTTP 429). Cooling down for %.0f seconds.", delay)
            else:
                log.error("Discord connection stopped (%s). Restarting in %d seconds.", type(exc).__name__, delay)
            time.sleep(delay)
        else:
            log.info("Discord client shut down normally.")
            return


def main() -> None:
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError(
            "DISCORD_TOKEN is not set. Copy .env.example to .env and fill in your bot token."
        )

    # Start the health-check server in a background thread
    thread = threading.Thread(target=run_health_server, daemon=True)
    thread.start()
    log.info(
        "Starting Delta Air Lines HelpDesk %s | branch=%s | commit=%s | host=%s.",
        BOT_VERSION,
        deployed_branch(),
        deployed_source(),
        hosting_environment(),
    )
    log.info("Health-check server started.")

    run_bot_forever(token)


if __name__ == "__main__":
    main()
