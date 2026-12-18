import unittest

from app.ui.web.routes import _mask_config, _restore_masked


class SecurityMaskTests(unittest.TestCase):
    def test_restore_credentials_matches_by_id_not_index(self):
        old = {
            "credentials": [
                {"id": "a", "name": "A", "secret": "SECRET_A"},
                {"id": "b", "name": "B", "secret": "SECRET_B"},
            ]
        }
        new = {
            "credentials": [
                {"id": "b", "name": "B", "secret": "********"},
                {"id": "a", "name": "A", "secret": "********"},
            ]
        }

        restored = _restore_masked(new, old)

        self.assertEqual(restored["credentials"][0]["secret"], "SECRET_B")
        self.assertEqual(restored["credentials"][1]["secret"], "SECRET_A")

    def test_restore_does_not_cross_unknown_item(self):
        new = {"credentials": [{"id": "missing", "secret": "********"}]}
        self.assertEqual(
            _restore_masked(new, {"credentials": [{"id": "known", "secret": "SECRET"}]}),
            {"credentials": [{"id": "missing", "secret": "********"}]},
        )

    def test_mask_config_uses_secret_substrings(self):
        masked = _mask_config({
            "overlay_token": "overlay",
            "admin_token": "admin",
            "bot_token": "bot",
            "password": "pass",
            "name": "normal",
        })
        self.assertEqual(
            masked,
            {
                "overlay_token": "********",
                "admin_token": "********",
                "bot_token": "********",
                "password": "********",
                "name": "normal",
            },
        )


if __name__ == "__main__":
    unittest.main()
