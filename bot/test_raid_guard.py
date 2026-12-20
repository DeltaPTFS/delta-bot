import unittest
from raid_guard import content_flood, privilege_changes, security_format, alert_icon
from types import SimpleNamespace

class RaidContentTests(unittest.TestCase):
    def test_emoji_flood(self):
        self.assertIsNotNone(content_flood(("Repeated message " + "😍"*12 + "⚠"*12)*6))
    def test_phrase_flood(self):
        self.assertIsNotNone(content_flood("we need to repeat this sentence over and over "*8))
    def test_normal(self):
        for text in ["Hello, welcome to Delta! 😊", "We look forward to seeing everybody at the next training session. Please read the instructions and send questions to your team lead.", "Thank you! ❤️"*2]:
            self.assertIsNone(content_flood(text))
    def test_no_punishment_for_short_emoji_response(self):
        self.assertIsNone(content_flood("😍"*10))

class SecurityEmojiTests(unittest.TestCase):
    class Emoji:
        def __init__(self, name, id, usable=True, available=True):
            self.name, self.id, self.usable, self.available = name, id, usable, available
        def is_usable(self):
            return self.usable
        def __str__(self):
            return f"<:{self.name}:{self.id}>"

    def test_main_guild_icons_and_unicode_fallbacks(self):
        guild = SimpleNamespace(id=1538738611988467782, name="Delta Main", emojis=[
            self.Emoji("Warning", 1540926913445494814),
            self.Emoji("Connection", 1540927881683669013),
            self.Emoji("Nametag", 1541175704622993428),
            self.Emoji("WingPinLogo", 1540927847709802607),
            self.Emoji("CheckMark", 1544505870904459264, usable=False),
            self.Emoji("XMark", 12, available=False),
        ])
        result = security_format(123, "raider", "Repeated ping", "@everyone hello", guild=guild)
        self.assertIn("<:Warning:1540926913445494814>", result)
        self.assertIn("<:Connection:1540927881683669013>", result)
        self.assertIn("<:Nametag:1541175704622993428>", result)
        self.assertIn("✅ **Yes.**", result)
        self.assertIn("❌ **No.**", result)
        self.assertIn("@/everyone hello", result)
        self.assertNotIn("155832", result)
        self.assertEqual(alert_icon(guild, "CheckMark"), "✅")

    def test_empty_emoji_cache(self):
        text = security_format(123, "user", "spam", guild=None)
        self.assertIn("⚠️ SECURITY ALERT", text)
        self.assertNotIn("<:", text)


if __name__ == "__main__":
    unittest.main()
