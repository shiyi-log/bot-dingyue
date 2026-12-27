"""验证阅读层级、付费商品归属及只读积分流水。"""

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from botcore.models import (
    ModuleSwitch,
    ReadingPointAccount,
    ReadingPointEntry,
    ShopProduct,
    SubscriptionService,
    TelegramBot,
    TelegramBotGroup,
    TelegramGroup,
    TelegramReadingAccess,
    TelegramReadingArticle,
    TelegramReadingSettings,
    TelegramUser,
)


ARTICLES = "/api/reading/articles/"
SETTINGS = "/api/reading/settings/"
POINTS = "/api/reading/points/"


@override_settings(BOT_BACKOFFICE_REQUIRE_AUTH=True)
class ReadingTiersAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("reading-test-admin")
        ModuleSwitch.objects.create(key="reading", enabled=True)
        cls.bot = TelegramBot.objects.create(name="阅读测试", telegram_id=7001, enabled=True)
        cls.other = TelegramBot.objects.create(name="独立机器人", telegram_id=7002, enabled=True)
        cls.channel = TelegramGroup.objects.create(telegram_id=-1007001, title="测试频道", group_type="channel")
        TelegramBotGroup.objects.create(bot=cls.bot, group=cls.channel, group_type="channel")
        cls.reader = TelegramUser.objects.create(telegram_id=9007199254740993)

    def setUp(self):
        self.client = APIClient()
        self.client.force_login(self.admin)

    def product(self, **changes):
        return ShopProduct.objects.create(**{
            "bot": self.bot, "name": "阅读套餐", "price_sun": 1_000_000, "currency": "USDT",
            "subscription_days": 30, **changes,
        })

    def patch_settings(self, **changes):
        return self.client.patch(SETTINGS, {"bot": self.bot.pk, **changes}, format="json")

    def test_legacy_creation_default_tier_updates_and_grants(self):
        response = self.client.post(ARTICLES, {
            "bot": self.bot.pk, "channel": self.channel.pk, "title": "测试", "summary": "摘要", "body": "受限正文",
        }, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["tier"], "points")
        url = f"{ARTICLES}{response.data['id']}/"
        grant = {"user": self.reader.pk, "duration_minutes": 10}
        for tier in ("free", "paid"):
            with self.subTest(tier=tier):
                self.assertEqual(self.client.patch(url, {"tier": tier}, format="json").data["tier"], tier)
                updated = self.client.patch(url, {"title": "修改标题"}, format="json")
                self.assertEqual(updated.data["tier"], tier)
                self.assertEqual(self.client.post(url + "grant/", grant, format="json").status_code, 400)
                self.assertFalse(TelegramReadingAccess.objects.exists())
        self.assertEqual(self.client.patch(url, {"tier": "unknown"}, format="json").status_code, 400)
        self.assertEqual(TelegramReadingArticle.objects.get().tier, "paid")
        self.assertEqual(self.client.get(ARTICLES, {"tier": "paid"}).data["count"], 1)
        self.assertEqual(self.client.get(ARTICLES, {"tier": "points"}).data["count"], 0)
        self.client.patch(url, {"tier": "points"}, format="json")
        self.assertEqual(self.client.post(url + "grant/", grant, format="json").status_code, 200)
        access = TelegramReadingAccess.objects.filter(bot=self.bot, user=self.reader, channel=self.channel)
        self.assertTrue(access.exists())

    def test_only_same_bot_ordinary_subscription_product_can_be_selected(self):
        service = SubscriptionService.objects.create(
            bot=self.bot, telegram_bot_id=7001, name="提醒", key="reminders", kind="reminder",
        )
        valid = self.product()
        response = self.patch_settings(paid_product=valid.pk)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["paid_product"], valid.pk)
        for product_id in (
            self.product(bot=self.other).pk, self.product(subscription_days=0).pk,
            self.product(enabled=False).pk, self.product(service=service).pk, 0, True, 2**63,
        ):
            with self.subTest(product_id=product_id):
                response = self.patch_settings(paid_product=product_id, reward_minutes=1)
                self.assertEqual(response.status_code, 400)
                self.assertIn("paid_product", response.data)
        settings = TelegramReadingSettings.objects.get()
        self.assertEqual(settings.paid_product_id, valid.pk)
        self.assertEqual(settings.reward_minutes, 360)
        ShopProduct.objects.filter(pk=valid.pk).update(enabled=False)
        self.assertEqual(self.patch_settings(paid_product=valid.pk).data["paid_product"], valid.pk)
        self.assertEqual(self.patch_settings(reward_minutes=10).data["paid_product"], valid.pk)
        self.assertIsNone(self.patch_settings(paid_product=None).data["paid_product"])
        self.assertIsNone(self.client.get(SETTINGS, {"bot": self.bot.pk}).data["paid_product"])

    def test_binding_requires_product_management_and_unambiguous_bot(self):
        valid = self.product()
        mismatched = self.client.patch(
            f"{SETTINGS}?bot={self.other.pk}", {"bot": self.bot.pk, "paid_product": valid.pk}, format="json",
        )
        self.assertEqual(mismatched.status_code, 400)
        self.assertFalse(TelegramReadingSettings.objects.exists())
        user = get_user_model().objects.create_user("reading-limited", is_superuser=True, is_staff=False)
        self.client.force_login(user)
        self.assertEqual(self.patch_settings(reward_minutes=30).status_code, 200)
        for value in (valid.pk, None):
            self.assertEqual(self.patch_settings(paid_product=value).status_code, 403)
        self.assertIsNone(TelegramReadingSettings.objects.get().paid_product_id)

    def test_paginated_points_only_show_current_bot_identity_and_mask_unsafe_integers(self):
        def checkin(bot, telegram_bot_id):
            account = ReadingPointAccount.objects.create(
                bot=bot, user=self.reader, telegram_bot_id=telegram_bot_id, points=100,
            )
            ReadingPointEntry.objects.create(
                account=account, kind="checkin", delta=2, balance_after=100, checkin_date=date(2026, 12, 1),
            )
            return account

        checkin(self.other, self.other.telegram_id)
        checkin(self.bot, 7111)
        account = checkin(self.bot, self.bot.telegram_id)
        entry = ReadingPointEntry.objects.create(
            account=account, kind="redeem", delta=-100, balance_after=0, expires_at=timezone.now() + timedelta(days=10),
        )
        query = {"bot": self.bot.pk, "page_size": 1}
        response = self.client.get(POINTS, query)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.data["count"], 2)
        self.assertTrue(response.data["next"])
        row = response.data["results"][0]
        self.assertEqual(set(row), {
            "id", "bot", "user", "telegram_user_id", "kind", "delta", "balance_after", "checkin_date",
            "expires_at", "created_at",
        })
        self.assertEqual((row["id"], row["bot"], row["user"]), (entry.pk, self.bot.pk, self.reader.pk))
        self.assertEqual(row["telegram_user_id"], str(self.reader.telegram_id))
        self.assertEqual((row["kind"], row["delta"], row["balance_after"]), ("redeem", -100, 0))
        self.assertIsNone(row["checkin_date"])
        self.assertTrue(row["expires_at"])
        second = self.client.get(POINTS, {**query, "page": 2}).data["results"][0]
        self.assertEqual(second["checkin_date"], "2026-12-01")
        self.assertIsNone(second["expires_at"])
        TelegramBot.objects.filter(pk=self.bot.pk).update(telegram_id=None)
        self.assertEqual(self.client.get(POINTS, query).data["count"], 0)

    def test_points_require_bot_permission_and_module_and_do_not_allow_writes(self):
        for query in ({}, {"bot": "x"}, {"bot": [self.bot.pk, self.other.pk]}, {"bot": 2**63}):
            self.assertEqual(self.client.get(POINTS, query).status_code, 400)
        self.assertEqual(self.client.get(POINTS, {"bot": 999999}).status_code, 404)
        for method in (self.client.post, self.client.patch, self.client.delete):
            self.assertEqual(method(POINTS, {"points": 999}, format="json").status_code, 405)
        self.assertFalse(ReadingPointEntry.objects.exists())
        query = {"bot": self.bot.pk}
        self.client.logout()
        self.assertEqual(self.client.get(POINTS, query).status_code, 401)
        self.client.force_login(get_user_model().objects.create_user("no-reading", is_staff=True))
        self.assertEqual(self.client.get(POINTS, query).status_code, 403)
        self.client.force_login(self.admin)
        ModuleSwitch.objects.filter(pk="reading").update(enabled=False)
        self.assertEqual(self.client.get(POINTS, query).status_code, 403)
