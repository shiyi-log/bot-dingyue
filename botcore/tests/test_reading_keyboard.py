"""按 Telegram 底部键盘实际发送的文字测试阅读入口。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import TestCase, TransactionTestCase

from botcore.models import ModuleSwitch, ReadingPointAccount, ReadingPointEntry, TelegramBot, TelegramBotButton
from botcore.tests.test_reading import ReadingTransport
from botcore.tests.test_reading_points import PointsFixture, click, command


Module = TelegramBotButton.Module


class ReadingKeyboardFixture(PointsFixture):
    def button(self, module, row=1, position=1, **kwargs):
        return TelegramBotButton.objects.create(
            bot=self.bot, module=module, text=kwargs.pop("text", module.label),
            placement="keyboard", row=row, position=position, **kwargs,
        )

    def layout(self, update_id, text="/start"):
        messages = self.submit(command(update_id, text))
        keyboard = next((markup["keyboard"] for _, _, markup in messages if markup and "keyboard" in markup), [])
        return [[item["text"] for item in row] for row in keyboard]


class ReadingKeyboardTests(ReadingKeyboardFixture, TestCase):
    def test_configured_text_takes_priority_over_legacy_checkin_alias(self):
        button = self.button(Module.POINTS, text="签到")
        welcome = self.submit(command(1, "/start"))[-1]
        self.assertNotIn("/checkin", welcome[1])
        self.assertIn("当前积分 0", self.submit(command(2, "签到"))[0][1])
        button.enabled = False
        button.save()
        self.submit(command(3, "签到"))
        self.assertFalse(ReadingPointEntry.objects.exists())
        self.submit(command(4, "/checkin"))
        self.assertEqual(ReadingPointEntry.objects.count(), 1)

    def test_custom_inline_entry_checks_current_private_sender_and_button(self):
        button = self.bot.buttons.create(
            text="打卡", placement="inline", module=Module.CHECKIN, callback_text="早上好！\n{content}",
        )
        welcome = self.submit(command(1, "/start"))[-1]
        data = welcome[2]["inline_keyboard"][0][0]["callback_data"]
        group = click(2, data)
        group["callback_query"]["message"]["chat"] = {"type": "supergroup", "id": -1234}
        self.submit(group)
        other = click(3, data, user=102)
        other["callback_query"]["message"]["chat"]["id"] = 101
        self.submit(other)
        self.assertFalse(ReadingPointEntry.objects.exists())
        self.assertIn("早上好！\n签到成功", self.submit(click(4, data))[0][1])
        self.assertEqual(self.submit(click(4, data)), [])
        self.submit(command(5, "/start", user=102))
        button.enabled = False
        button.save()
        self.submit(click(6, data, user=102))
        self.assertEqual(ReadingPointEntry.objects.get().account.user.telegram_id, 101)

    def test_current_layout_follows_renames_moves_and_deletions(self):
        self.button(Module.SUBSCRIBE, 2, 2)
        redeem = self.button(Module.REDEEM, 2, 1)
        points = self.button(Module.POINTS, 1, 2)
        checkin = self.button(Module.CHECKIN)
        self.assertEqual(self.layout(1), [["每日签到", "我的积分"], ["积分兑换", "阅读订阅"]])

        checkin.text, checkin.row = "打卡领奖", 3
        checkin.save()
        points.enabled = False
        points.save()
        redeem.delete()
        self.assertEqual(self.layout(2), [["阅读订阅"], ["打卡领奖"]])
        self.submit(command(3, "每日签到"))
        self.assertFalse(ReadingPointEntry.objects.exists())
        self.submit(command(4, "打卡领奖"))
        self.assertEqual(ReadingPointEntry.objects.count(), 1)
        self.bot.buttons.all().delete()
        self.assertEqual(self.layout(5), [])
        self.assertFalse(self.bot.buttons.exists())

    def test_custom_entries_share_command_balance_and_require_explicit_redemption(self):
        account = self.seed(100)
        self.button(Module.CHECKIN, text="领取今日奖励", callback_text="欢迎打卡\n{content}")
        self.button(Module.POINTS, 1, 2, text="我的余额")
        self.button(Module.REDEEM, 2, 1, text="续十天")
        self.button(Module.SUBSCRIBE, 2, 2, text="阅读中心")
        self.submit(command(1, "/start"))
        update = command(2, "领取今日奖励")
        with patch("botcore.reading.points.secrets.randbelow", return_value=4) as draw:
            reply = self.submit(update)[0]
            self.assertEqual(reply[0], 101)
            self.assertIn("欢迎打卡\n签到成功", reply[1])
            self.assertEqual(self.submit(update), [])
            self.submit(command(3, "领取今日奖励"))
            self.submit(command(4, "/checkin"))
            draw.assert_called_once_with(5)

        self.assertIn("105", self.submit(command(5, "我的余额"))[0][1])
        menu = self.submit(command(6, "阅读中心"))[0][1]
        for label in ("免费订阅", "积分订阅", "付费订阅"):
            self.assertIn(label, menu)
        preview = self.submit(command(7, "续十天"))[0]
        [token] = [
            button["callback_data"] for row in preview[2]["inline_keyboard"] for button in row
            if "确认兑换" in button["text"]
        ]
        account.refresh_from_db()
        self.assertEqual((account.points, account.expires_at), (105, None))
        self.submit(click(8, token))
        self.submit(click(9, token))
        account.refresh_from_db()
        self.assertEqual((account.points, account.expires_at), (5, self.now + timedelta(days=10)))
        self.assertEqual(list(account.entries.order_by("pk").values_list("delta", flat=True)), [5, -100])

    def test_parent_keyboard_must_be_open_and_still_enabled(self):
        parent = self.button(Module.MENU, text="我的阅读")
        self.button(Module.CHECKIN, parent=parent, text="领取积分")
        self.assertEqual(self.layout(1), [["我的阅读"]])
        self.submit(command(2, "领取积分"))
        self.assertFalse(ReadingPointEntry.objects.exists())
        self.assertEqual(self.layout(3, "我的阅读"), [["领取积分"], [TelegramBotButton.BACK_TEXT]])
        parent.enabled = False
        parent.save()
        self.submit(command(4, "领取积分"))
        self.assertFalse(ReadingPointEntry.objects.exists())
        parent.enabled = True
        parent.save()
        self.layout(5, "我的阅读")
        self.submit(command(6, "领取积分"))
        self.assertEqual(ReadingPointEntry.objects.count(), 1)

    def test_only_a_direct_private_message_for_an_enabled_keyboard_can_credit(self):
        checkin = self.button(Module.CHECKIN)
        group = command(1, checkin.text)
        group["message"]["chat"] = {"id": -1234, "type": "supergroup"}
        self.submit(group)
        forwarded = command(2, checkin.text)
        forwarded["message"]["forward_origin"] = {"type": "user", "sender_user": {"id": 303}}
        self.submit(forwarded)
        no_receipt = command(3, checkin.text)
        del no_receipt["update_id"]
        self.submit(no_receipt)
        other = TelegramBot.objects.create(name="另一个机器人", telegram_id=7002, enabled=True)
        self.submit(command(4, checkin.text), bot=other)
        self.assertFalse(ReadingPointEntry.objects.exists())
        self.bot.reply_keyboard_visible = False
        self.bot.save()
        self.assertEqual(self.layout(5), [])
        self.submit(command(6, checkin.text))
        self.bot.reply_keyboard_visible = True
        self.bot.save()
        ModuleSwitch.objects.filter(pk="reading").update(enabled=False)
        self.assertEqual(self.layout(7), [])
        self.submit(command(8, checkin.text))
        ModuleSwitch.objects.filter(pk="reading").update(enabled=True)
        checkin.enabled = False
        checkin.save()
        self.submit(command(9, checkin.text))
        self.assertFalse(ReadingPointEntry.objects.exists())

    def test_reply_retry_reuses_original_credit_after_button_edit(self):
        button = self.button(Module.CHECKIN)
        self.submit(command(1, "/start"))
        update = command(2, button.text)
        with patch.object(ReadingTransport, "send_message", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            self.submit(update)
        entry = ReadingPointEntry.objects.get()
        button.delete()
        messages = self.submit(update)
        self.assertIn(f"{entry.delta} 积分", messages[0][1])
        self.assertEqual(self.submit(update), [])
        self.assertEqual(ReadingPointEntry.objects.get().pk, entry.pk)


class ReadingKeyboardConcurrencyTests(ReadingKeyboardFixture, TransactionTestCase):
    def test_two_independent_clicks_reply_but_credit_once(self):
        button = self.button(Module.CHECKIN, text="打卡")
        self.submit(command(1, "/start"))
        barrier = Barrier(2, timeout=10)

        def press(update_id):
            try:
                bot = TelegramBot.objects.get(pk=self.bot.pk)
                barrier.wait()
                return self.submit(command(update_id, button.text), bot=bot)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(press, (2, 3)))
        self.assertTrue(all(any(chat == 101 and "积分" in text for chat, text, _ in rows) for rows in responses))
        entry = ReadingPointEntry.objects.get()
        self.assertEqual(entry.kind, "checkin")
        self.assertEqual(ReadingPointAccount.objects.get().points, entry.delta)
