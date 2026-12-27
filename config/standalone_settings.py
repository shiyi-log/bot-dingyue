"""独立运行管理命令时，仅在环境与 .env 都未指定的情况下默认离线。"""

import os

from config.settings import *  # noqa: F403


# settings 已加载 .env。监督进程的子进程继承这些初值，数据库已保存的许可仍然优先。
for _network in ("TELEGRAM", "TELEGRAM_ACCOUNT", "TRON", "BARK", "PRIVATE_NOTICE"):
    os.environ.setdefault(f"ENABLE_{_network}_NETWORK", "0")
ENABLE_PRICE_888_NETWORK = os.environ.get("ENABLE_PRICE_888_NETWORK", os.environ["ENABLE_TELEGRAM_NETWORK"]) == "1"
