import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.platforms.livevk.chat import LiveVKChatClient
from app.platforms.twitch.chat import TwitchIRCClient
from app.platforms.youtube.chat import YouTubeChatClient


class EventBus:
    def __init__(self):
        self.events = []

    def emit(self, name, payload):
        self.events.append((name, payload))


class PlatformChatEventTests(unittest.TestCase):
    def test_twitch_usernotice_is_emitted_as_multichat_only_event(self):
        bus = EventBus()
        client = TwitchIRCClient(SimpleNamespace(instance_id="twitch"))
        line = (
            "@badge-info=subscriber/1;badges=subscriber/0;display-name=TestUser;"
            "id=event123;login=testuser;msg-id=resub;"
            "msg-param-cumulative-months=3;room-id=1;tmi-sent-ts=1700000000000 "
            ":tmi.twitch.tv USERNOTICE #channel :Спасибо!"
        )

        with patch("app.core.service_container.container.get", return_value=bus):
            client._parse_line(line, "channel")

        name, payload = bus.events[0]
        self.assertEqual(name, "chat.message_received")
        self.assertTrue(payload["is_event"])
        self.assertTrue(payload["hide_from_overlay"])
        self.assertEqual(payload["event_type"], "resub")
        self.assertIn("3 мес.", payload["text"])
        self.assertIn("Спасибо!", payload["text"])

    def test_vkvideo_event_is_emitted_as_multichat_only_event(self):
        bus = EventBus()
        client = LiveVKChatClient(SimpleNamespace(instance_id="livevk"))
        message = client._parse_chat_message({
            "id": "vk-event-1",
            "type": "paid_message",
            "author": {"id": "42", "displayName": "Viewer"},
            "text": "Отличный стрим!",
            "amount": "100 ₽",
            "timestamp": 1700000000,
        })

        with patch("app.core.service_container.container.get", return_value=bus):
            client._emit_chat_message(message)

        name, payload = bus.events[0]
        self.assertEqual(name, "chat.message_received")
        self.assertTrue(payload["is_event"])
        self.assertTrue(payload["hide_from_overlay"])
        self.assertEqual(payload["event_type"], "paid_message")
        self.assertIn("Донат (100 ₽):", payload["text"])
        self.assertIn("Отличный стрим!", payload["text"])

    def test_youtube_superchat_is_emitted_as_multichat_only_event(self):
        bus = EventBus()
        plugin = SimpleNamespace(
            instance_id="youtube",
            _broadcast_owner_id="",
            token_data={},
            _chat_history_cache={},
        )
        client = YouTubeChatClient(plugin)
        message = client._parse_api_message({
            "id": "youtube-event-1",
            "snippet": {
                "type": "superChatEvent",
                "publishedAt": "2023-11-14T22:13:20Z",
                "superChatDetails": {
                    "amountDisplayString": "$5.00",
                    "userComment": "Привет!",
                },
            },
            "authorDetails": {
                "channelId": "viewer-1",
                "displayName": "Viewer",
            },
        })

        with patch("app.core.service_container.container.get", return_value=bus):
            client._emit_message(message)

        name, payload = bus.events[0]
        self.assertEqual(name, "chat.message_received")
        self.assertTrue(payload["is_event"])
        self.assertTrue(payload["hide_from_overlay"])
        self.assertEqual(payload["event_type"], "superChatEvent")
        self.assertIn("$5.00", payload["text"])
        self.assertIn("Привет!", payload["text"])


if __name__ == "__main__":
    unittest.main()
