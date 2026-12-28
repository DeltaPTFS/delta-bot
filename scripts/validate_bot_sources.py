"""Fail CI on syntax damage commonly introduced during web conflict resolution."""

from __future__ import annotations

import ast
import json
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BOT_DIR = ROOT / "bot"
LEGACY_SHIMS = {
    "delta_bot.py",
    "commands.py",
    "embeds.py",
    "tickets.py",
    "utils.py",
    "views.py",
}


def validate_python_sources() -> None:
    for filename in sorted(LEGACY_SHIMS):
        path = BOT_DIR / filename
        source = path.read_text(encoding="utf-8")
        if "LEGACY_COMPATIBILITY_SHIM = True" not in source or len(source.splitlines()) > 20:
            raise ValueError(f"{path}: legacy path must remain a small compatibility shim")

    for path in sorted(BOT_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        top_level_names = [
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        duplicates = [
            name for name, count in Counter(top_level_names).items() if count > 1
        ]
        if duplicates:
            names = ", ".join(sorted(duplicates))
            raise ValueError(f"{path}: duplicate top-level definitions: {names}")

    main_source = (BOT_DIR / "main.py").read_text(encoding="utf-8")
    if 'if __name__ == "__main__":\n    main()' not in main_source:
        raise ValueError("bot/main.py must invoke main() directly")
    if "from delta_bot" in main_source or "import delta_bot" in main_source:
        raise ValueError("bot/main.py must not redirect into delta_bot.py")

    config_tree = ast.parse(
        (BOT_DIR / "config.py").read_text(encoding="utf-8"),
        filename=str(BOT_DIR / "config.py"),
    )
    version_assignments = [
        node
        for node in config_tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and any(
            isinstance(target, ast.Name) and target.id == "BOT_VERSION"
            for target in ([node.target] if isinstance(node, ast.AnnAssign) else node.targets)
        )
    ]
    if len(version_assignments) != 1 or "BOT_VERSION =" in main_source:
        raise ValueError("BOT_VERSION must be defined exactly once in bot/config.py")


def validate_support_formats() -> None:
    path = BOT_DIR / "support_formats.json"
    formats = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(formats, dict) or not formats:
        raise ValueError(f"{path}: expected a non-empty object")
    expected = ("connected", "inactive", "unavailable", "skymiles_signup", "partnership_application", "partnership_submitted", "partnership_accepted", "partnership_denied", "leadership", "hr", "tech_ops", "direct_entry", "application_submitted", "application_accepted_hr", "application_accepted", "application_denied", "resolved")
    # Existing installations can move to the refreshed set in a later commit.
    if "application_accepted_hr" in formats and tuple(formats) != expected:
        raise ValueError(f"{path}: support formats are not in the approved order")
    for key, value in formats.items():
        if not isinstance(value, dict):
            raise ValueError(f"{path}: {key!r} must be an object")
        if not all(isinstance(value.get(field), str) and value[field] for field in ("label", "message")):
            raise ValueError(f"{path}: {key!r} requires non-empty label and message strings")
        followup = value.get("followup")
        if followup is not None and (not isinstance(followup, str) or not 0 < len(followup) <= 2000):
            raise ValueError(f"{path}: {key!r} has an invalid plain-text follow-up")
        if len(value["message"]) > 4096:
            raise ValueError(f"{path}: {key!r} exceeds Discord's embed description limit")

    if "application_accepted_hr" in formats:
        for key in ("application_accepted_hr", "application_accepted"):
            if formats[key]["message"].count("{reference}") != 1:
                raise ValueError(f"{path}: {key!r} must have one reference placeholder")
        if "HR+ Application Notice" not in formats["application_accepted_hr"]["message"] or "HR+ Application Notice" in formats["application_accepted"]["message"]:
            raise ValueError(f"{path}: internship notice must be limited to HR+")
        if not formats["partnership_accepted"]["followup"].startswith("```"):
            raise ValueError(f"{path}: partnership ad must be a copyable plain-message code block")

    for key in ("leadership", "hr"):
        message = formats[key]["message"]
        required_sections = (
            "**CV - Resume**",
            "**Statement Of Intent**",
            "**Which Department are you applying for, why?**",
            "**a bare minimum** of **3 sentences**",
        )
        if not all(section in message for section in required_sections):
            raise ValueError(f"{path}: {key!r} is missing application requirements")


def validate_messages() -> None:
    path = BOT_DIR / "messages.json"
    messages = json.loads(path.read_text(encoding="utf-8"))
    required = {"ticket_claimed"}
    if not isinstance(messages, dict) or set(messages) != required:
        raise ValueError(f"{path}: expected exactly these keys: {sorted(required)}")
    if not all(isinstance(value, str) and value for value in messages.values()):
        raise ValueError(f"{path}: every message must be a non-empty string")


def validate_automod_terms() -> None:
    path = BOT_DIR / "automod_terms.json"
    terms = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(terms, list):
        raise ValueError(f"{path}: expected a list")
    if not terms:
        return
    if not all(isinstance(term, str) and term.strip() for term in terms):
        raise ValueError(f"{path}: every AutoMod term must be a non-empty string")
    normalized = [term.casefold().strip() for term in terms]
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"{path}: AutoMod terms must be unique")


if __name__ == "__main__":
    validate_python_sources()
    validate_support_formats()
    validate_messages()
    validate_automod_terms()
    print("Bot Python syntax, definitions, support formats, messages, and disabled AutoMod config are valid.")
