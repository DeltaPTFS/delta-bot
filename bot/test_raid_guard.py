import unittest
from raid_guard import content_flood, privilege_changes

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

if __name__ == "__main__":
    unittest.main()
