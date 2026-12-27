"""独立开发库的免登录身份不应改变正式会话、CSRF 和业务模块边界。"""

import os
from pathlib import Path
from runpy import run_module
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.models import Session
from django.test import Client, SimpleTestCase, TestCase, override_settings

from botcore.api.operator_access import READ_ONLY_GROUP, backoffice_user_capabilities
from botcore.models import ModuleSwitch
from config import settings as base_settings


_SESSION = "/api/backoffice/session/"
_ADMIN_MIDDLEWARE = "scripts.dev_admin.LocalAdminMiddleware"
_MIDDLEWARE = list(settings.MIDDLEWARE)
_MIDDLEWARE.insert(
    _MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1,
    _ADMIN_MIDDLEWARE,
)


class LocalDevSettingsTests(SimpleTestCase):
    def test_only_the_explicit_development_database_loads_the_middleware(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            selected = root / "dev.sqlite3"
            selected.touch()
            default = root / "db.sqlite3"
            default.touch()
            database = {"ENGINE": "django.db.backends.sqlite3", "NAME": selected}
            env = {"BOT_DEV_SUPERUSER": "test-admin", "BOT_DEV_SUPERUSER_SQLITE": str(selected)}

            def enabled(*, changes=None, **overrides):
                values = dict(
                    BASE_DIR=root, DATABASES={"default": database}, DJANGO_ENV="development",
                    BOT_BACKOFFICE_REQUIRE_AUTH=False, BOT_LOCAL_SUPPORT_SETTINGS=True,
                )
                with patch.dict(os.environ, {**env, **(changes or {})}, clear=True), patch.multiple(
                    base_settings, **{**values, **overrides},
                ):
                    return _ADMIN_MIDDLEWARE in run_module("scripts.dev_settings")["MIDDLEWARE"]

            self.assertTrue(enabled())
            self.assertNotIn(_ADMIN_MIDDLEWARE, base_settings.MIDDLEWARE)
            self.assertFalse(enabled(changes={"BOT_DEV_SUPERUSER": ""}))
            self.assertFalse(enabled(changes={"BOT_DEPLOY_ROOT": str(root)}))
            self.assertFalse(enabled(changes={"BOT_DEV_SUPERUSER_SQLITE": str(default)}))
            self.assertFalse(enabled(DJANGO_ENV="production"))
            self.assertFalse(enabled(BOT_BACKOFFICE_REQUIRE_AUTH=True))
            self.assertFalse(enabled(BOT_LOCAL_SUPPORT_SETTINGS=False))
            database["ENGINE"] = "django.db.backends.mysql"
            self.assertFalse(enabled())
            database.update(ENGINE="django.db.backends.sqlite3", NAME=default)
            self.assertFalse(enabled(changes={"BOT_DEV_SUPERUSER_SQLITE": str(default)}))


@override_settings(
    MIDDLEWARE=_MIDDLEWARE, DJANGO_ENV="development", BOT_DEV_SUPERUSER="test-admin",
    BOT_LOCAL_SUPPORT_SETTINGS=True, BOT_BACKOFFICE_REQUIRE_AUTH=False,
    ALLOWED_HOSTS=["localhost", "127.0.0.1", "[::1]", "console.example.test", "testserver"],
)
class LocalDevAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("test-admin")

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST="localhost:2004")

    def test_direct_api_uses_current_admin_without_creating_a_login(self):
        for host, peer in (("localhost:2004", "127.0.0.1"), ("127.0.0.1:2005", "127.0.0.1"), ("[::1]:2001", "::1")):
            with self.subTest(host=host):
                state = self.client.get(_SESSION, HTTP_HOST=host, REMOTE_ADDR=peer).json()
                self.assertTrue(state["authenticated"])
                self.assertFalse(state["local_access"])
                self.assertEqual(state["user"]["id"], str(self.admin.pk))
                self.assertEqual(state["capabilities"], sorted(backoffice_user_capabilities(self.admin)))
        self.assertTrue(self.client.get("/api/staff/").json()["can_manage_subscription_grants"])
        self.assertNotIn(settings.SESSION_COOKIE_NAME, self.client.cookies)
        self.assertFalse(Session.objects.exists())
        self.admin.refresh_from_db()
        self.assertIsNone(self.admin.last_login)
        self.assertEqual(self.client.get("/admin/").status_code, 302)

    def test_rejects_nonlocal_and_forwarded_requests_and_disabled_configuration(self):
        for headers in (
            {"REMOTE_ADDR": "192.0.2.1"}, {"HTTP_HOST": "console.example.test"}, {"HTTP_HOST": "testserver"},
            {"HTTP_X_FORWARDED_FOR": "127.0.0.1"}, {"HTTP_FORWARDED": "for=127.0.0.1"}, {"HTTP_VIA": "proxy"},
        ):
            with self.subTest(headers=headers):
                self.assertFalse(self.client.get(_SESSION, **headers).json()["authenticated"])
        for config in (
            {"BOT_DEV_SUPERUSER": ""}, {"BOT_DEV_SUPERUSER": "missing"}, {"BOT_LOCAL_SUPPORT_SETTINGS": False},
            {"DJANGO_ENV": "production"}, {"BOT_BACKOFFICE_REQUIRE_AUTH": True},
        ):
            with self.subTest(config=config), override_settings(**config):
                self.assertFalse(Client(HTTP_HOST="localhost").get(_SESSION).json()["authenticated"])
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_rechecks_account_on_each_request(self):
        self.assertTrue(self.client.get(_SESSION).json()["authenticated"])
        account = get_user_model().objects.filter(pk=self.admin.pk)
        for field in ("is_active", "is_staff", "is_superuser"):
            with self.subTest(field=field):
                account.update(**{field: False})
                self.assertFalse(self.client.get(_SESSION).json()["authenticated"])
                account.update(**{field: True})

    def test_explicit_account_and_inactive_session_never_inherit_admin(self):
        user = get_user_model().objects.create_user("ordinary")
        self.client.force_login(user)
        self.assertEqual(self.client.get(_SESSION).json()["capabilities"], [])
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.assertEqual(self.client.get(_SESSION).json()["capabilities"], [])

    def test_writes_still_require_csrf_and_disabled_modules_still_block(self):
        token = self.client.get(_SESSION).json()["csrf_token"]
        self.assertEqual(self.client.patch("/api/settings/", {}, content_type="application/json").status_code, 403)
        self.assertEqual(self.client.patch(
            "/api/settings/", {}, content_type="application/json", HTTP_X_CSRFTOKEN=token,
        ).status_code, 200)
        ModuleSwitch.objects.create(key="staff", enabled=False)
        blocked = self.client.get("/api/staff/")
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["code"], "module_disabled")

    def test_logout_allows_manual_login_and_only_affects_current_browser(self):
        credentials = {"username": "reader", "password": "synthetic-test"}
        reader = get_user_model().objects.create_user(**credentials)
        reader.groups.add(Group.objects.get(name=READ_ONLY_GROUP))
        token = self.client.get(_SESSION).json()["csrf_token"]
        self.assertEqual(self.client.delete(_SESSION, HTTP_X_CSRFTOKEN=token).status_code, 200)
        after = self.client.get(_SESSION).json()
        self.assertFalse(after["authenticated"])
        self.assertTrue(Client(HTTP_HOST="localhost").get(_SESSION).json()["authenticated"])
        signed_in = self.client.post(
            _SESSION, credentials, content_type="application/json", HTTP_X_CSRFTOKEN=after["csrf_token"],
        )
        self.assertEqual(signed_in.status_code, 200)
        self.assertEqual(self.client.get(_SESSION).json()["user"]["id"], str(reader.pk))
