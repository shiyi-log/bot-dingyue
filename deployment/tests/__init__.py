"""托管部署的隔离测试数据。"""

import json


def mark_installed(folder):
    folder.mkdir(exist_ok=True)
    (folder / ".installed.json").write_text(json.dumps({
        "project": "bot-dingyue", "version": folder.name, "revision": "a" * 40, "manifest_sha256": "b" * 64,
    }))
