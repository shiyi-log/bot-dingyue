"""两个管理员请求同时通过停机预检时，只能提交一次云端操作。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TransactionTestCase

from botcore.lightsail import service
from botcore.lightsail.client import LightsailError
from botcore.models import LightsailOperation, ModuleSwitch, NetworkSwitch
from botcore.tests.test_lightsail_api import ACCESS, INSTANCE, REGION, RESULT, SECRET


class LightsailConcurrencyTests(TransactionTestCase):
    def test_concurrent_stop_reserves_the_instance_for_only_one_request(self):
        admin = get_user_model().objects.create_superuser("lightsail-race")
        ModuleSwitch.objects.create(key="lightsail", enabled=True)
        NetworkSwitch.objects.create(key="aws_lightsail", enabled=True)
        account = service.save_account({
            "name": "并发测试", "region": REGION, "access_key_id": ACCESS, "secret_access_key": SECRET,
        })
        ready = Barrier(2, timeout=10)

        def preflight(name):
            self.assertEqual(name, INSTANCE["name"])
            ready.wait()
            return INSTANCE

        def stop(request_id):
            try:
                result = service.submit(account.pk, {
                    "request_id": request_id, "version": account.version, "region": REGION,
                    "action": "stop", "name": INSTANCE["name"], "identity": INSTANCE["identity"], "confirm": True,
                }, operator_id=admin.pk)
                self.assertEqual(result, RESULT)
                return request_id
            except LightsailError as error:
                self.assertEqual(error.status, 409)
                return None
            finally:
                connections.close_all()

        with (
            patch("botocore.httpsession.URLLib3Session.send", side_effect=AssertionError("禁止联网")),
            patch("botcore.lightsail.service.LightsailClient", autospec=True) as sdk,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            sdk.return_value.instance.side_effect = preflight
            sdk.return_value.act.return_value = RESULT
            outcomes = list(pool.map(stop, (uuid4(), uuid4())))
            sdk.return_value.act.assert_called_once_with("stop", INSTANCE["name"])

        receipt = LightsailOperation.objects.get()
        self.assertCountEqual(outcomes, [receipt.request_id, None])
        self.assertEqual(receipt.operation_id, RESULT["operation_id"])
