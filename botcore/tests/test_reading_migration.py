"""验证旧分享记录升级和回退不改写既有授权。"""

from datetime import UTC, date, datetime, timedelta

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ReadingMigrationTests(TransactionTestCase):
    previous = [("botcore", "0066_alter_telegramreadingsharecard_target_chat_type")]
    current = [("botcore", "0067_reading_share_rewards")]

    def test_settings_rewards_and_missing_message_ids_survive_upgrade_and_rollback(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="历史机器人")
        old.get_model("botcore", "TelegramReadingSettings").objects.create(bot=bot, rewards_enabled=False)
        channel = old.get_model("botcore", "TelegramGroup").objects.create(telegram_id=-100123, group_type="channel")
        article = old.get_model("botcore", "TelegramReadingArticle").objects.create(bot=bot, channel=channel)
        users = old.get_model("botcore", "TelegramUser").objects
        sharer, clicker = users.create(telegram_id=101), users.create(telegram_id=202)
        cards = old.get_model("botcore", "TelegramReadingShareCard").objects
        fields = dict(bot_id=bot.pk, article_id=article.pk, sharer_id=sharer.pk, result_id="article:1:group")
        for _ in range(2):
            cards.create(**fields, inline_message_id="")
        selected = datetime(2026, 12, 30, 19, 59, tzinfo=UTC)
        card = cards.create(**fields, inline_message_id="historical", selected_at=selected, rewarded_at=selected)
        reward = old.get_model("botcore", "TelegramReadingReward").objects.create(
            bot=bot, channel=channel, sharer=sharer, clicker=clicker, card=card,
            target_chat_instance="group", reward_date=date(2026, 12, 31), minutes=60,
        )
        access = old.get_model("botcore", "TelegramReadingAccess").objects.create(
            bot=bot, channel=channel, user=sharer, source="share_reward", expires_at=selected + timedelta(hours=1),
        )

        new = MigrationExecutor(connection).migrate(self.current).apps
        settings = new.get_model("botcore", "TelegramReadingSettings").objects
        other = new.get_model("botcore", "TelegramBot").objects.create(name="新机器人")
        self.assertTrue(settings.create(bot=other).rewards_enabled)
        upgraded = new.get_model("botcore", "TelegramReadingShareCard").objects
        self.assertEqual(upgraded.filter(inline_message_id__isnull=True).count(), 2)
        with self.assertRaises(IntegrityError), transaction.atomic():
            upgraded.create(**fields, inline_message_id="historical")

        for target in (self.previous, self.current):
            apps = MigrationExecutor(connection).migrate(target).apps
            settings = apps.get_model("botcore", "TelegramReadingSettings").objects
            self.assertFalse(settings.get(bot_id=bot.pk).rewards_enabled)
            self.assertTrue(settings.get(bot_id=other.pk).rewards_enabled)
            empty = "" if target == self.previous else None
            self.assertEqual(cards.filter(inline_message_id=empty).count(), 2)
            self.assertEqual(cards.get(pk=card.pk).selected_at, selected)
            reward.refresh_from_db()
            access.refresh_from_db()
            self.assertEqual((reward.card_id, reward.reward_date, reward.minutes), (card.pk, date(2026, 12, 31), 60))
            self.assertEqual(access.expires_at, selected + timedelta(hours=1))
