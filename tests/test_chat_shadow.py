import unittest
from unittest.mock import patch

from app.services.chat_service import ChatService, is_shadowed_identity


class ChatShadowTests(unittest.TestCase):
    def test_shadow_rules_match_platform_and_case_insensitive_name(self):
        rules = [{"platform": "twitch", "user_id": "", "username": "SomeViewer"}]

        self.assertTrue(is_shadowed_identity("twitch__2", "123", "someviewer", rules))
        self.assertFalse(is_shadowed_identity("kick", "123", "someviewer", rules))

    def test_user_id_takes_precedence_over_a_different_name_match(self):
        rules = [{"platform": "youtube", "user_id": "known-id", "username": "oldname"}]

        self.assertTrue(is_shadowed_identity("youtube", "known-id", "renamed", rules))
        self.assertFalse(is_shadowed_identity("youtube", "other-id", "oldname", rules))

    def test_adding_and_removing_a_shadow_rule_persists_profile(self):
        service = ChatService.__new__(ChatService)
        service.config = {"overlay": {"shadowed_users": []}}

        with patch("app.utils.profile_manager.save_current_profile_config") as save_profile:
            self.assertTrue(service.set_shadowed_user("kick__2", "42", "Viewer", True))
            self.assertTrue(service.is_shadowed_user("kick", "42", "AnotherName"))
            self.assertTrue(service.set_shadowed_user("kick", "42", "Viewer", False))
            self.assertFalse(service.is_shadowed_user("kick", "42", "Viewer"))

        self.assertEqual(save_profile.call_count, 2)


if __name__ == "__main__":
    unittest.main()
