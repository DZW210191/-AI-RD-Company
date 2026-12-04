# -*- coding: utf-8 -*-
"""生成前端订阅用的事件类型清单。

服务端按 SSE 规范发送 `event: <事件类型>` 的具名帧，浏览器 EventSource 只把
无类型帧交给 onmessage，具名帧必须按类型逐个注册监听。因此前端需要事件类型
全集 —— 这份清单由 06 契约的事件目录生成，不手写、不在运行时拉取。

来源：packages/contracts/events/events.yaml（由 06 文档生成）
输出：apps/web/src/data/eventTypes.json

用法：python scripts/gen_event_types.py
"""
from __future__ import annotations

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "packages", "contracts", "events", "events.yaml")
OUT = os.path.join(ROOT, "apps", "web", "src", "data", "eventTypes.json")


def event_types() -> list[str]:
    """从事件目录读出类型全集，按目录顺序保留。"""
    import yaml

    with open(SRC, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return [e["type"] for e in data["events"]]


def main() -> None:
    types = event_types()
    payload = {"count": len(types), "types": types}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    print("事件类型数:", len(types))
    print("写出", OUT)


if __name__ == "__main__":
    main()
