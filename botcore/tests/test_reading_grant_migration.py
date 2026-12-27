"""旧卡片保留证据，不猜测归属。新身份或授权回执存在时不得回退。"""

from datetime import UTC, datetime
from uuid import uuid4

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class GrantIdentityMigrationTests(TransactionTestCase):
    prior = [("botcore", "0072_reading_article_publication")]
    current = [("botcore", "0073_reading_identity_and_grant_receipts")]

    def test_unknown_legacy_owner_and_safe_rollback(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.migrate(self.prior).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="原账号", telegram_id=7002)
        channel = old.get_model("botcore", "TelegramGroup").objects.create(telegram_id=-100123, group_type="channel")
        article = old.get_model("botcore", "TelegramReadingArticle").objects.create(bot=bot, channel=channel)
        user = old.get_model("botcore", "TelegramUser").objects.create(telegram_id=101)
        fields = dict(bot_id=bot.pk, article_id=article.pk, sharer_id=user.pk, result_id="article:1:group")
        card = old.get_model("botcore", "TelegramReadingShareCard").objects.create(**fields, inline_message_id="card")
        now = datetime(2027, 1, 1, tzinfo=UTC)
        old.get_model("botcore", "TelegramReadingReward").objects.create(
            bot=bot, channel=channel, sharer=user, clicker=user, card=card,
            target_chat_instance="group", reward_date=now.date(), minutes=60,
        )
        apps = MigrationExecutor(connection).migrate(self.current).apps
        cards = apps.get_model("botcore", "TelegramReadingShareCard").objects
        rewards = apps.get_model("botcore", "TelegramReadingReward").objects
        self.assertEqual((cards.get().telegram_bot_id, rewards.get().telegram_bot_id), (0, 0))
        new = cards.create(**fields, inline_message_id="card", telegram_bot_id=7002)
        with self.assertRaisesRegex(IrreversibleError, "机器人身份"):
            MigrationExecutor(connection).migrate(self.prior)
        new.delete()
        receipt = apps.get_model("botcore", "ReadingGrantReceipt").objects.create(
            request_id=uuid4(), bot_id=bot.pk, telegram_bot_id=7002, channel_id=channel.pk,
            article_id=article.pk, user_id=user.pk, duration_minutes=10, expires_at=now,
        )
        with self.assertRaisesRegex(IrreversibleError, "授权回执"):
            MigrationExecutor(connection).migrate(self.prior)
        receipt.delete()
        reverted = MigrationExecutor(connection).migrate(self.prior).apps
        self.assertEqual(reverted.get_model("botcore", "TelegramReadingReward").objects.get().card_id, card.pk)
