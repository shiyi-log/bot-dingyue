"""升级前签发的光帆回执没有账号范围，不参与新列表，仍然可用于防重。"""

from datetime import timedelta
from uuid import uuid4

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone

from botcore.lightsail.service import _receipt, _scope


class LightsailMigrationTests(TransactionTestCase):
    def test_old_receipts_keep_their_identity_and_lease_across_roundtrip(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = [("botcore", "0067_reading_share_rewards")]
        new = [("botcore", "0068_lightsail_operation_tracking")]
        legacy = executor.migrate(old).apps.get_model("botcore", "LightsailOperation")
        receipt = legacy.objects.create(
            request_id=uuid4(), fingerprint="1" * 64, active_target="2" * 64,
            reserved_until=timezone.now() + timedelta(minutes=1), operation_id="old", status="Started",
        )
        for target in (new, old, new):
            model = MigrationExecutor(connection).migrate(target).apps.get_model("botcore", "LightsailOperation")
            current = model.objects.get(pk=receipt.pk)
            for key in ("fingerprint", "active_target", "reserved_until", "operation_id", "status"):
                self.assertEqual(getattr(current, key), getattr(receipt, key))
            if target == new:
                self.assertIsNone(current.scope_digest)
                self.assertFalse(model.objects.filter(scope_digest=_scope(1, 1, "us-east-1")).exists())
                self.assertEqual(_receipt(receipt.pk, receipt.fingerprint), {"operation_id": "old", "status": "Started"})
