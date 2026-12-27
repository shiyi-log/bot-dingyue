"""仅用假 HTTP 响应验证免费文章的关注校验。"""

import json
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs

from django.test import SimpleTestCase

from botcore.bot.transport import (
    TelegramBotAPITransport,
    TelegramNetworkDisabled,
    TelegramRateLimited,
)


CHANNEL = -1007001000001
READER = 9007199254740993
USER = {"id": READER, "is_bot": False, "first_name": "合成读者"}


class ReadingMembershipTests(SimpleTestCase):
    def setUp(self):
        self.bot = TelegramBotAPITransport("7001:offline", api_base="https://example.invalid")
        self.enabled = self.enterContext(patch("botcore.network.network_enabled", return_value=True))
        self.runtime = self.enterContext(patch("botcore.bot.transport.check_telegram_runtime"))
        self.open = self.enterContext(patch("botcore.bot.transport.urllib.request.urlopen"))

    def reply(self, result):
        self.open.return_value = BytesIO(json.dumps({"ok": True, "result": result}).encode())
        return self.bot.is_channel_member(CHANNEL, READER)

    def test_live_membership_uses_exact_channel_and_reader_and_observes_unfollow(self):
        for fields, expected in (
            ({"status": "creator"}, True), ({"status": "administrator"}, True), ({"status": "member"}, True),
            ({"status": "restricted", "is_member": True}, True),
            ({"status": "restricted", "is_member": False}, False),
            ({"status": "left"}, False), ({"status": "kicked"}, False),
        ):
            with self.subTest(fields=fields):
                self.assertIs(self.reply({"user": USER, **fields}), expected)
        self.assertEqual(self.open.call_count, 7)
        url, = self.open.call_args.args
        self.assertTrue(url.endswith("/getChatMember"))
        self.assertEqual(parse_qs(self.open.call_args.kwargs["data"].decode()), {
            "chat_id": [str(CHANNEL)], "user_id": [str(READER)],
        })

    def test_ambiguous_membership_and_mismatched_identity_do_not_grant_access(self):
        for result in (
            None, [], {}, {"user": USER, "status": "sensitive"},
            {"user": USER, "status": "restricted"}, {"user": USER, "status": "restricted", "is_member": 1},
            {"user": {**USER, "id": READER + 1}, "status": "member"},
            {"user": {**USER, "is_bot": True}, "status": "administrator"},
            {"user": {"id": READER}, "status": "member"},
            {"user": {**USER, "id": str(READER)}, "status": "member"},
        ):
            with self.subTest(result=result), self.assertRaises(ValueError) as caught:
                self.reply(result)
            self.assertNotIn("sensitive", str(caught.exception))
            self.assertNotIn(str(READER), str(caught.exception))

    def test_invalid_targets_and_revoked_network_are_rejected_before_http(self):
        for target in ((0, READER), (1, READER), (CHANNEL, True), (CHANNEL, -1), (CHANNEL, 2**63)):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.bot.is_channel_member(*target)
        self.enabled.return_value = False
        with self.assertRaises(TelegramNetworkDisabled):
            self.bot.is_channel_member(CHANNEL, READER)
        self.enabled.assert_called_once_with("telegram")
        self.enabled.return_value = True
        self.bot.polling_permitted = lambda: False
        with self.assertRaises(TelegramNetworkDisabled):
            self.bot.is_channel_member(CHANNEL, READER)
        self.runtime.assert_called_once()
        self.open.assert_not_called()

    def test_rate_limit_and_timeout_are_not_membership_results(self):
        self.open.return_value = BytesIO(b'{"ok": false, "error_code": 429, "parameters": {"retry_after": 30}}')
        with self.assertRaises(TelegramRateLimited) as caught:
            self.bot.is_channel_member(CHANNEL, READER)
        self.assertEqual(caught.exception.retry_after, 30)
        self.open.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.bot.is_channel_member(CHANNEL, READER)
