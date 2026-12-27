"""阅读键盘只补缺项，保留人工排版和停用状态。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import DatabaseError, connections
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient, APITestCase

from botcore.api.operator_access import OPERATOR_GROUP, READ_ONLY_GROUP
from botcore.bot.admin_operations import add_reading_keyboard
from botcore.models import ModuleSwitch, OperationLog, TelegramBot, TelegramBotButton


URL = "/api/bot-buttons/reading-keyboard/"


class ReadingKeyboardAPITests(APITestCase):
    def setUp(self):
        self.bot = TelegramBot.objects.create(name="阅读", enabled=True)
        ModuleSwitch.objects.create(key="reading", enabled=True)

    def install(self):
        return self.client.post(URL, {"bot": self.bot.pk}, format="json")

    def test_default_layout_is_replayable_and_isolated_per_bot(self):
        other = TelegramBot.objects.create(name="其他")
        other.buttons.create(text="每日签到", placement="keyboard", module="checkin")
        self.assertEqual(self.install().json(), {"created": 4, "existing": 0})
        self.assertEqual(list(self.bot.buttons.values_list("module", "text", "row", "position")), [
            ("checkin", "每日签到", 1, 1), ("points", "我的积分", 1, 2),
            ("redeem", "积分兑换", 2, 1), ("subscribe", "阅读订阅", 2, 2),
        ])
        self.assertEqual(self.bot.buttons.filter(placement="keyboard", parent=None, enabled=True).count(), 4)
        before = list(self.bot.buttons.values())
        self.assertEqual(self.install().json(), {"created": 0, "existing": 4})
        self.assertEqual(list(self.bot.buttons.values()), before)
        self.assertEqual(other.buttons.count(), 1)
        self.assertEqual(OperationLog.objects.filter(resource="bot-buttons", action="create", status_code=200).count(), 2)

    def test_renamed_nested_disabled_and_inline_buttons_are_preserved(self):
        self.bot.buttons.create(text="首页", module="menu", placement="keyboard", row=1, enabled=False)
        parent = self.bot.buttons.create(text="菜单", module="menu", placement="keyboard", row=2)
        self.bot.buttons.create(
            text="自定义积分", module="points", placement="keyboard", parent=parent, enabled=False,
        )
        self.bot.buttons.create(text="阅读订阅", module="subscribe", placement="inline")
        before = list(self.bot.buttons.values())
        self.assertEqual(self.install().json(), {"created": 3, "existing": 1})
        self.assertEqual(list(self.bot.buttons.filter(pk__in=[b["id"] for b in before]).values()), before)
        self.assertEqual(self.bot.buttons.filter(module="points").count(), 1)
        self.assertEqual(list(self.bot.buttons.exclude(pk__in=[b["id"] for b in before]).values_list(
            "module", "row", "position",
        )), [("checkin", 3, 1), ("redeem", 3, 2), ("subscribe", 4, 1)])

    def test_conflicting_text_and_full_keyboard_never_leave_a_partial_install(self):
        existing = self.bot.buttons.create(text="阅读订阅", placement="keyboard", module="menu")
        self.assertEqual(self.install().status_code, 409)
        self.assertEqual(list(self.bot.buttons.all()), [existing])
        existing.delete()
        TelegramBotButton.objects.bulk_create([
            TelegramBotButton(bot=self.bot, text=f"菜单-{i}", placement="keyboard", module="menu",
                              row=i // 8 + 1, position=i % 8 + 1)
            for i in range(157)
        ])
        self.assertEqual(self.install().status_code, 409)
        self.assertEqual(self.bot.buttons.count(), 157)
        self.bot.buttons.filter(text="菜单-156").delete()
        self.assertEqual(self.install().json(), {"created": 4, "existing": 0})
        self.assertEqual(self.bot.buttons.count(), 160)

    def test_invalid_inputs_and_disabled_dependencies_cannot_install(self):
        for body in ({}, [], {"bot": True}, {"bot": "1"}, {"bot": 0}, {"bot": 2**63}, {"bot": self.bot.pk, "row": 2}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post(URL, body, format="json").status_code, 400)
        self.assertEqual(self.client.post(URL, '{"bot":1,"bot":2}', content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(URL, {"bot": self.bot.pk + 100}, format="json").status_code, 404)
        ModuleSwitch.objects.create(key="telegram", enabled=False)
        self.assertEqual(self.install().status_code, 403)
        ModuleSwitch.objects.filter(key="telegram").delete()
        ModuleSwitch.objects.filter(key="reading").update(enabled=False)
        self.assertEqual(self.install().status_code, 403)
        self.assertFalse(self.bot.buttons.exists())

    def test_interrupted_batch_rolls_back_before_retry(self):
        def interrupt(buttons):
            buttons[0].save(force_insert=True)
            raise DatabaseError("private detail")

        with patch.object(TelegramBotButton.objects, "bulk_create", side_effect=interrupt):
            response = self.install()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private detail", response.content.decode())
        self.assertFalse(self.bot.buttons.exists())
        self.assertEqual(self.install().json(), {"created": 4, "existing": 0})

    @override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
    def test_requires_button_management_and_csrf(self):
        self.assertEqual(self.install().status_code, 401)
        user = get_user_model().objects.create_user("keyboard-operator", is_staff=True)
        user.groups.add(Group.objects.get(name=READ_ONLY_GROUP))
        self.client.force_login(user)
        self.assertEqual(self.install().status_code, 403)
        user.groups.add(Group.objects.get(name=OPERATOR_GROUP))
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.force_login(user)
        self.assertEqual(self.install().status_code, 403)
        self.assertFalse(self.bot.buttons.exists())
        token = self.client.get("/api/backoffice/session/").json()["csrf_token"]
        response = self.client.post(URL, {"bot": self.bot.pk}, format="json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)


class ReadingKeyboardConcurrencyTests(TransactionTestCase):
    def test_concurrent_install_only_adds_four_buttons(self):
        bot = TelegramBot.objects.create(name="阅读")
        ModuleSwitch.objects.create(key="reading", enabled=True)
        ready = Barrier(2, timeout=10)

        def submit():
            try:
                ready.wait()
                return add_reading_keyboard(bot.pk)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(submit) for _ in range(2)]
            self.assertCountEqual([write.result(timeout=15) for write in writes], [(4, 0), (0, 4)])
        self.assertEqual(bot.buttons.count(), 4)
