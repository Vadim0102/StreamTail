import unittest

from app.utils.platform_preview import get_platform_preview_url


class PlatformPreviewTests(unittest.TestCase):
    def test_twitch_live_channel_gets_preview(self):
        self.assertEqual(
            get_platform_preview_url(
                "twitch",
                "Example_Channel",
                "",
                True,
                {"is_live": True},
            ),
            "https://static-cdn.jtvnw.net/previews-ttv/live_user_example_channel-320x180.jpg",
        )

    def test_youtube_live_broadcast_gets_preview(self):
        self.assertEqual(
            get_platform_preview_url(
                "youtube",
                "",
                "abcDEF_1234",
                True,
                {"is_live": True},
            ),
            "https://i.ytimg.com/vi/abcDEF_1234/hqdefault.jpg",
        )

    def test_disabled_or_offline_platform_has_no_preview(self):
        for enabled, status in (
            (False, {"is_live": True}),
            (True, {"is_live": False}),
        ):
            with self.subTest(enabled=enabled, status=status):
                self.assertEqual(
                    get_platform_preview_url("twitch", "example", "", enabled, status),
                    "",
                )

    def test_only_trusted_https_thumbnail_hosts_are_used(self):
        self.assertEqual(
            get_platform_preview_url(
                "custom",
                "",
                "",
                True,
                {"is_live": True, "thumbnail_url": "https://cdn.kick.com/preview.jpg"},
            ),
            "",
        )
        self.assertEqual(
            get_platform_preview_url(
                "kick",
                "",
                "",
                True,
                {"is_live": True, "thumbnail_url": "https://images.kick.com/preview.jpg"},
            ),
            "https://images.kick.com/preview.jpg",
        )

    def test_malformed_thumbnail_url_is_ignored(self):
        self.assertEqual(
            get_platform_preview_url(
                "custom",
                "",
                "",
                True,
                {"is_live": True, "thumbnail_url": "https://["},
            ),
            "",
        )


if __name__ == "__main__":
    unittest.main()
