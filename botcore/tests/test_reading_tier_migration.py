"""阅读分层迁移保留旧授权，拒绝丢失积分、订阅期限或改变文章可见性的回退。"""

from datetime import timedelta

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone


class ReadingTierMigrationTests(TransactionTestCase):
    previous = [("botcore", "0068_lightsail_operation_tracking")]
    current = [("botcore", "0069_reading_subscription_tiers")]

    def setUp(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="阅读测试", telegram_id=7001)
        channel = old.get_model("botcore", "TelegramGroup").objects.create(telegram_id=-100123, group_type="channel")
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=101)
        old.get_model("botcore", "TelegramReadingArticle").objects.create(
            bot=bot, channel=channel, title="旧文章", summary="摘要", body="受限全文",
        )
        old.get_model("botcore", "TelegramReadingSettings").objects.create(
            bot=bot, rewards_enabled=False, reward_minutes=75,
        )
        self.expires = timezone.now() + timedelta(days=3)
        old.get_model("botcore", "TelegramReadingAccess").objects.create(
            bot=bot, channel=channel, user=user, expires_at=self.expires, source="share_reward",
        )
        self.bot_id, self.user_id = bot.pk, user.pk
        self.apps = MigrationExecutor(connection).migrate(self.current).apps

    def assert_rollback_blocked(self):
        with CaptureQueriesContext(connection) as queries, self.assertRaisesRegex(IrreversibleError, "阅读"):
            MigrationExecutor(connection).migrate(self.previous)
        for query in queries:
            self.assertNotRegex(query["sql"], r"(?i)^\s*(ALTER|DROP|CREATE|RENAME)\b")
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])

    def test_upgrade_and_safe_roundtrip_keep_legacy_channel_access(self):
        for target in (self.current, self.previous, self.current):
            apps = MigrationExecutor(connection).migrate(target).apps
            article = apps.get_model("botcore", "TelegramReadingArticle").objects.get(bot_id=self.bot_id)
            settings = apps.get_model("botcore", "TelegramReadingSettings").objects.get(bot_id=self.bot_id)
            access = apps.get_model("botcore", "TelegramReadingAccess").objects.get(
                bot_id=self.bot_id, channel_id=article.channel_id, user_id=self.user_id,
            )
            self.assertEqual((article.body, settings.rewards_enabled, settings.reward_minutes), ("受限全文", False, 75))
            self.assertEqual((access.source, access.expires_at), ("share_reward", self.expires))
            if target == self.current:
                self.assertEqual(article.tier, "points")
                self.assertIsNone(settings.paid_product_id)
                self.assertFalse(apps.get_model("botcore", "ReadingPointAccount").objects.exists())
                self.assertFalse(apps.get_model("botcore", "ReadingPointEntry").objects.exists())

    def test_identity_backfill_and_rebinding_prevent_unsafe_downgrade(self):
        latest = [("botcore", "0070_reading_identity_and_quote")]
        apps = MigrationExecutor(connection).migrate(latest).apps
        access = apps.get_model("botcore", "TelegramReadingAccess").objects.get(bot_id=self.bot_id)
        self.assertEqual(access.telegram_bot_id, 7001)
        self.assertEqual(access.expires_at, self.expires)
        apps.get_model("botcore", "TelegramBot").objects.filter(pk=self.bot_id).update(telegram_id=7002)
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(self.current)
        self.assertEqual(MigrationExecutor(connection).migration_plan(latest), [])

    def test_free_paid_and_product_binding_each_prevent_rollback(self):
        articles = self.apps.get_model("botcore", "TelegramReadingArticle").objects
        for tier in ("free", "paid"):
            articles.update(tier=tier)
            self.assert_rollback_blocked()
            self.assertEqual(articles.get().tier, tier)
        articles.update(tier="points")
        product = self.apps.get_model("botcore", "ShopProduct").objects.create(
            bot_id=self.bot_id, name="月订阅", currency="TRX", price_sun=1, subscription_days=30, row=1,
        )
        settings = self.apps.get_model("botcore", "TelegramReadingSettings").objects
        settings.update(paid_product_id=product.pk)
        self.assert_rollback_blocked()
        self.assertEqual(settings.get().paid_product_id, product.pk)

    def test_balance_expired_term_and_zero_balance_ledger_each_prevent_rollback(self):
        account = self.apps.get_model("botcore", "ReadingPointAccount").objects.create(
            bot_id=self.bot_id, telegram_bot_id=7001, user_id=self.user_id, points=2,
        )
        self.assert_rollback_blocked()
        account.refresh_from_db()
        self.assertEqual(account.points, 2)
        account.points = 0
        account.expires_at = timezone.now() - timedelta(days=1)
        account.save()
        self.assert_rollback_blocked()
        entry = self.apps.get_model("botcore", "ReadingPointEntry").objects.create(
            account=account, kind="redeem", delta=-100, balance_after=0, expires_at=account.expires_at,
        )
        account.expires_at = None
        account.save()
        self.assert_rollback_blocked()
        entry.refresh_from_db()
        self.assertEqual((entry.kind, entry.delta, entry.balance_after), ("redeem", -100, 0))
