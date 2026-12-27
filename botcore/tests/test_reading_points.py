"""从 Telegram 私聊入口核对签到、积分兑换、并发和回执重放。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import TestCase, TransactionTestCase

from botcore.bot.updates import handle_update
from botcore.models import (
    ModuleSwitch,
    ReadingPointAccount,
    ReadingPointEntry,
    TelegramBot,
    TelegramUpdateReceipt,
    TelegramUser,
)
from botcore.tests.test_reading import ReadingTransport


def command(update_id, text, user=101):
    return {"update_id": update_id, "message": {
        "message_id": update_id, "from": {"id": user}, "chat": {"id": user, "type": "private"}, "text": text,
    }}


def click(update_id, data, user=101):
    return {"update_id": update_id, "callback_query": {
        "id": f"query-{update_id}", "from": {"id": user}, "data": data,
        "message": {"message_id": 31, "chat": {"id": user, "type": "private"}},
    }}


class PointsFixture:
    def setUp(self):
        super().setUp()
        ModuleSwitch.objects.create(key="reading", enabled=True)
        self.bot = TelegramBot.objects.create(name="签到机器人", telegram_id=7001, enabled=True)
        self.now = datetime(2026, 12, 31, 15, 59, 59, tzinfo=UTC)
        self.clock = self.enterContext(patch("django.utils.timezone.now", return_value=self.now))

    def seed(self, points, *, user=101, expires_at=None):
        return ReadingPointAccount.objects.create(
            bot=self.bot, telegram_bot_id=self.bot.telegram_id, user=TelegramUser.objects.create(telegram_id=user),
            points=points, expires_at=expires_at,
        )

    def submit(self, update, *, bot=None):
        target = bot or self.bot
        transport = ReadingTransport()
        transport.telegram_bot_id = target.telegram_id
        result = handle_update(update, transport, target)
        self.assertEqual(result.replies_sent, len(transport.messages))
        return transport.messages

    def preview(self, update_id=1):
        messages = self.submit(command(update_id, "/redeem"))
        buttons = [
            button["callback_data"] for _, _, markup in messages
            for row in (markup or {}).get("inline_keyboard", []) for button in row
            if "确认兑换" in button["text"]
        ]
        self.assertEqual(len(buttons), 1)
        self.assertLessEqual(len(buttons[0].encode()), 64)
        return buttons[0]


class ReadingPointTests(PointsFixture, TestCase):
    def test_unconfigured_start_and_legacy_shortcuts_still_support_existing_commands(self):
        welcome = self.submit(command(1, "/start"))[-1]
        self.assertIn("/subscribe", welcome[1])
        self.assertFalse(welcome[2])
        self.submit(click(2, "rp:checkin"))
        self.submit(command(3, "签到"))
        self.assertEqual(ReadingPointEntry.objects.count(), 1)
        menu = self.submit(click(4, "rp:subscribe"))[-1]
        for label in ("免费订阅", "积分订阅", "付费订阅"):
            self.assertIn(label, menu[1])

    def test_old_confirmation_rejected_after_checkin_even_with_sufficient_funds(self):
        account = self.seed(200)
        token = self.preview()
        self.submit(command(2, "/checkin"))
        self.submit(click(3, token))
        account.refresh_from_db()
        self.assertGreater(account.points, 200)
        self.assertIsNone(account.expires_at)
        self.assertEqual(ReadingPointEntry.objects.get().kind, "checkin")

    def test_checkin_extremes_and_beijing_four_am_cutoff(self):
        with patch("botcore.reading.points.secrets.randbelow", side_effect=[0, 4]) as draw:
            first = command(1, "/checkin")
            self.assertTrue(self.submit(first))
            self.assertEqual(self.submit(first), [])
            for index, seconds in ((2, 1), (3, 4 * 3600)):
                self.clock.return_value = self.now + timedelta(seconds=seconds)
                self.assertTrue(self.submit(command(index, "/checkin")))
                self.assertEqual(ReadingPointAccount.objects.get().points, 1)
            self.clock.return_value += timedelta(seconds=1)
            self.assertTrue(self.submit(command(4, "/checkin")))
            self.assertEqual(draw.call_count, 2)
            draw.assert_called_with(5)
        self.assertEqual(ReadingPointAccount.objects.get().points, 6)
        self.assertEqual(list(ReadingPointEntry.objects.order_by("pk").values_list(
            "kind", "delta", "balance_after", "checkin_date",
        )), [
            ("checkin", 1, 1, date(2026, 12, 31)),
            ("checkin", 5, 6, date(2027, 1, 1)),
        ])
        messages = self.submit(command(5, "/points"))
        self.assertTrue(any(recipient == 101 and "6" in text for recipient, text, _ in messages))
        self.assertEqual(ReadingPointEntry.objects.count(), 2)

    def test_checkin_is_private_and_scoped_by_user_and_bot(self):
        group = command(1, "/checkin")
        group["message"]["chat"] = {"id": -777, "type": "group"}
        self.submit(group)
        ModuleSwitch.objects.filter(pk="reading").update(enabled=False)
        self.submit(command(2, "/checkin"))
        self.assertFalse(ReadingPointEntry.objects.exists())
        ModuleSwitch.objects.filter(pk="reading").update(enabled=True)
        other = TelegramBot.objects.create(name="另一机器人", telegram_id=7002, enabled=True)
        self.submit(command(3, "/checkin"))
        self.submit(command(4, "/checkin", user=202))
        self.submit(command(3, "/checkin"), bot=other)
        entries = ReadingPointEntry.objects.filter(kind="checkin")
        self.assertCountEqual(entries.values_list("account__telegram_bot_id", "account__user__telegram_id"), [
            (7001, 101), (7001, 202), (7002, 101),
        ])
        self.assertTrue(all(1 <= entry.delta <= 5 for entry in entries))

    def test_insufficient_points_never_issue_a_confirmation(self):
        account = self.seed(99)
        messages = self.submit(command(1, "/redeem"))
        self.assertTrue(messages)
        self.assertNotIn("确认兑换", str(messages))
        account.refresh_from_db()
        self.assertEqual(account.points, 99)
        self.assertIsNone(account.expires_at)
        self.assertFalse(ReadingPointEntry.objects.exists())

    def test_confirmation_is_personal_versioned_and_valid_for_ten_minutes(self):
        owner = self.seed(200)
        other = self.seed(200, user=202)
        token = self.preview()
        self.submit(click(2, token, user=202))
        wrong_chat = click(3, token)
        wrong_chat["callback_query"]["message"]["chat"]["id"] = 202
        self.submit(wrong_chat)
        self.clock.return_value += timedelta(minutes=10, seconds=1)
        self.submit(click(4, token))
        self.assertFalse(ReadingPointEntry.objects.exists())
        other.refresh_from_db()
        self.assertEqual(other.points, 200)
        first, second = self.preview(5), self.preview(6)
        owner.refresh_from_db()
        self.assertEqual(owner.points, 200)
        self.assertTrue(self.submit(click(7, first)))
        self.assertEqual(self.submit(click(7, first)), [])
        self.submit(click(8, first))
        self.submit(click(9, second))
        owner.refresh_from_db()
        self.assertEqual(owner.points, 100)
        self.assertEqual(owner.expires_at, self.clock.return_value + timedelta(days=10))
        entry = ReadingPointEntry.objects.get()
        self.assertEqual(
            (entry.account_id, entry.kind, entry.delta, entry.balance_after, entry.expires_at),
            (owner.pk, "redeem", -100, 100, owner.expires_at),
        )
        self.submit(click(11, self.preview(10)))
        owner.refresh_from_db()
        self.assertEqual(owner.points, 0)
        self.assertEqual(owner.expires_at, self.clock.return_value + timedelta(days=20))

    def test_pending_reply_failure_rolls_back_spend_and_replay_can_finish(self):
        account = self.seed(100, expires_at=self.now - timedelta(days=2))
        update = click(2, self.preview())
        save = TelegramUpdateReceipt.save

        def interrupt(receipt, *args, **kwargs):
            if receipt.pending_replies:
                raise RuntimeError("回执写入中断")
            return save(receipt, *args, **kwargs)

        with patch.object(TelegramUpdateReceipt, "save", interrupt), self.assertRaises(RuntimeError):
            self.submit(update)
        account.refresh_from_db()
        self.assertEqual(account.points, 100)
        self.assertEqual(account.expires_at, self.now - timedelta(days=2))
        self.assertFalse(ReadingPointEntry.objects.exists())
        self.assertFalse(self.bot.update_receipts.filter(update_id=2).exists())
        self.assertTrue(self.submit(update))
        account.refresh_from_db()
        self.assertEqual(account.points, 0)
        self.assertEqual(account.expires_at, self.now + timedelta(days=10))

    def test_send_timeout_replays_reply_without_redraw_or_second_debit(self):
        self.seed(100)
        self._interrupt_delivery(command(1, "/checkin"))
        balance = ReadingPointAccount.objects.get().points
        self.assertIn(balance, range(101, 106))
        self._interrupt_delivery(click(3, self.preview(2)))
        account = ReadingPointAccount.objects.get()
        self.assertEqual(account.points, balance - 100)
        self.assertEqual(account.expires_at, self.now + timedelta(days=10))
        self.assertCountEqual(ReadingPointEntry.objects.values_list("kind", flat=True), ["checkin", "redeem"])

    def _interrupt_delivery(self, update):
        with (
            patch.object(ReadingTransport, "send_message", side_effect=TimeoutError),
            patch.object(ReadingTransport, "edit_message_text", side_effect=TimeoutError),
            self.assertRaises(TimeoutError),
        ):
            self.submit(update)
        receipt = self.bot.update_receipts.get(update_id=update["update_id"])
        self.assertTrue(receipt.pending_replies)
        self.assertIsNone(receipt.send_lease_id)
        self.assertTrue(self.submit(update))
        self.assertEqual(self.submit(update), [])


class ReadingPointConcurrencyTests(PointsFixture, TransactionTestCase):
    def _race(self, first, second):
        barrier = Barrier(2, timeout=10)

        def submit(update):
            try:
                bot = TelegramBot.objects.get(pk=self.bot.pk)
                barrier.wait()
                return self.submit(update, bot=bot)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertTrue(all(pool.map(submit, (first, second))))

    def test_two_checkins_only_credit_once(self):
        self._race(command(1, "/checkin"), command(2, "/checkin"))
        entry = ReadingPointEntry.objects.get(kind="checkin")
        self.assertIn(entry.delta, range(1, 6))
        self.assertEqual(ReadingPointAccount.objects.get().points, entry.delta)

    def test_double_click_cannot_spend_twice_even_with_two_hundred_points(self):
        account = self.seed(200)
        token = self.preview()
        self._race(click(2, token), click(3, token))
        account.refresh_from_db()
        self.assertEqual(account.points, 100)
        self.assertEqual(account.expires_at, self.now + timedelta(days=10))
        self.assertEqual(ReadingPointEntry.objects.get(kind="redeem").delta, -100)
