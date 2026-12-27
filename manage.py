#!/usr/bin/env python
import os
import sys

WORKER_COMMANDS = {
    "run_bot", "supervise_network_workers", "process_private_messages", "deliver_tron_notifications",
    "monitor_tron", "scan_tron_blocks", "monitor_freeze_sources", "request_testnet_tokens",
    "deliver_bark_notifications", "deliver_private_notices",
}


def default_settings(command: str) -> str:
    # 完整启动器和托管进程显式传递设置，单独执行的后台命令使用离线初值。
    return "config.standalone_settings" if command in WORKER_COMMANDS else "config.settings"


def main() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", default_settings(sys.argv[1] if len(sys.argv) > 1 else ""))
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
