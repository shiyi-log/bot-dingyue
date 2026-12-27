"""升级只扩充按钮类型，不能覆盖旧布局或把新按钮交给不识别它们的旧程序。"""

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ReadingKeyboardMigrationTests(TransactionTestCase):
    previous = [("botcore", "0070_reading_identity_and_quote")]
    current = [("botcore", "0071_reading_button_modules")]

    def test_legacy_layout_survives_and_even_inactive_new_buttons_block_rollback(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.migrate(self.previous).apps
        bot = old.get_model("botcore", "TelegramBot").objects.create(name="旧版机器人")
        old.get_model("botcore", "TelegramBotButton").objects.create(
            bot=bot, text="原有入口", module="profile", placement="keyboard", row=3, position=2,
        )
        apps = MigrationExecutor(connection).migrate(self.current).apps
        buttons = apps.get_model("botcore", "TelegramBotButton").objects
        self.assertEqual(buttons.get().text, "原有入口")
        new_button = buttons.create(
            bot_id=bot.pk, text="自定义", module="checkin", placement="inline", enabled=False,
        )
        with self.assertRaisesRegex(IrreversibleError, "阅读功能按钮"):
            MigrationExecutor(connection).migrate(self.previous)
        self.assertEqual(MigrationExecutor(connection).migration_plan(self.current), [])
        new_button.delete()
        reverted = MigrationExecutor(connection).migrate(self.previous).apps
        legacy = reverted.get_model("botcore", "TelegramBotButton").objects.get()
        self.assertEqual((legacy.text, legacy.module, legacy.row, legacy.position), ("原有入口", "profile", 3, 2))
