"""仅供两个 Web 端口都绑定在回环地址的开发启动器使用。"""

import os
from pathlib import Path

from config.settings import *  # noqa: F403


def _local_admin() -> str:
    username = os.getenv("BOT_DEV_SUPERUSER", "").strip()
    expected = Path(os.getenv("BOT_DEV_SUPERUSER_SQLITE", ""))
    db = DATABASES["default"]
    if (
        not username or not BOT_LOCAL_SUPPORT_SETTINGS or BOT_BACKOFFICE_REQUIRE_AUTH
        or DJANGO_ENV != "development" or os.getenv("BOT_DEPLOY_ROOT")
        or db["ENGINE"] != "django.db.backends.sqlite3" or not expected.is_absolute()
        or not expected.is_file() or expected.is_symlink()
    ):
        return ""
    # 切换工作目录、恢复默认库或指定其他库时，不沿用此前的调试授权。
    actual = Path(db["NAME"]).resolve()
    if actual != expected.resolve() or actual.parent != BASE_DIR or actual.name == "db.sqlite3":
        return ""
    return username


BOT_DEV_SUPERUSER = _local_admin()
if BOT_DEV_SUPERUSER:
    MIDDLEWARE = MIDDLEWARE.copy()
    MIDDLEWARE.insert(
        MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1,
        "scripts.dev_admin.LocalAdminMiddleware",
    )
