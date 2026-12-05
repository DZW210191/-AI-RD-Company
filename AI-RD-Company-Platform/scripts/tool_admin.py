# -*- coding: utf-8 -*-
"""工具登记的运维入口。

阶段 3 不新开 API 端点（06 契约 84 端点已冻结），工具版本注册与状态变更
走共享层函数，由本脚本调用。

用法:
  python -m scripts.tool_admin list
  python -m scripts.tool_admin spec tool_comm_sim
  python -m scripts.tool_admin register tool_comm_sim 1.1.0 \
      --image-digest sha256:... --toolchain-lock sha256:...
  python -m scripts.tool_admin availability tool_comm_sim available
  python -m scripts.tool_admin availability tool_comm_sim pending \
      --gap-reason "样例未覆盖越权用例"
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

ACTOR = "service:tooladmin"


def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def cmd_list(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.tool_registry import get_tool, latest_tool_version

    with session_scope() as s:
        rows = []
        for spec in sorted(_specs(), key=lambda x: x["tool_id"]):
            tool = get_tool(s, spec["tool_id"])
            if tool is None:
                rows.append({"tool_id": spec["tool_id"], "availability": "missing"})
                continue
            tv = latest_tool_version(s, tool.tool_id)
            rows.append({
                "tool_id": tool.tool_id,
                "name": tool.name,
                "layer": tool.layer,
                "availability": tool.availability,
                "version": tv.version if tv else "",
                "gap_reason": tool.gap_reason or "",
            })
    _dump(rows)
    return 0


def _specs() -> list[dict]:
    from packages.db.tool_specs import TOOL_SPECS

    return list(TOOL_SPECS)


def cmd_spec(args) -> int:
    from packages.db.tool_specs import get_spec

    spec = get_spec(args.tool_id)
    if spec is None:
        print("工具未登记: " + args.tool_id, file=sys.stderr)
        return 1
    _dump(spec)
    return 0


def cmd_register(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.tool_registry import register_tool_version

    with session_scope() as s:
        tv = register_tool_version(
            s, args.tool_id, args.version,
            actor_id=ACTOR,
            image_digest=args.image_digest,
            toolchain_lock_sha256=args.toolchain_lock,
            rng_algorithm=args.rng_algorithm,
            default_seed=args.seed,
            thread_count=args.thread_count,
            float_mode=args.float_mode,
        )
        out = {"tool_version_id": tv.tool_version_id, "tool_id": tv.tool_id,
               "version": tv.version, "availability": "pending"}
    _dump(out)
    return 0


def cmd_availability(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.tool_registry import set_availability

    with session_scope() as s:
        tool = set_availability(s, args.tool_id, args.availability,
                                actor_id=ACTOR, gap_reason=args.gap_reason)
        out = {"tool_id": tool.tool_id, "availability": tool.availability,
               "gap_reason": tool.gap_reason or ""}
    _dump(out)
    return 0


def cmd_sync_spec(args) -> int:
    """把存量库的工具接入状态对齐到当前登记规格。"""
    from packages.db.session import session_scope
    from packages.shared.tool_registry import sync_spec_availability

    with session_scope() as s:
        out = sync_spec_availability(s, actor_id=ACTOR, apply=args.apply)
    _dump({"applied": out["applied"], "diffs": out["diffs"],
           "schema_applied": out.get("schema_applied", 0)})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.tool_admin",
                                     description="工具登记运维入口")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="列出全部工具与当前状态")
    p_list.set_defaults(func=cmd_list)

    p_spec = sub.add_parser("spec", help="打印工具规格")
    p_spec.add_argument("tool_id")
    p_spec.set_defaults(func=cmd_spec)

    p_reg = sub.add_parser("register", help="登记工具新版本")
    p_reg.add_argument("tool_id")
    p_reg.add_argument("version")
    p_reg.add_argument("--image-digest", required=True)
    p_reg.add_argument("--toolchain-lock", required=True)
    p_reg.add_argument("--rng-algorithm", default="PCG64")
    p_reg.add_argument("--seed", type=int, default=None)
    p_reg.add_argument("--thread-count", type=int, default=1)
    p_reg.add_argument("--float-mode", default="IEEE754")
    p_reg.set_defaults(func=cmd_register)

    p_av = sub.add_parser("availability", help="变更工具可用性")
    p_av.add_argument("tool_id")
    p_av.add_argument("availability", choices=["available", "pending", "blocked"])
    p_av.add_argument("--gap-reason", default="")
    p_av.set_defaults(func=cmd_availability)

    p_sync = sub.add_parser(
        "sync-spec", help="把存量库的工具接入状态对齐到当前登记规格")
    p_sync.add_argument("--apply", action="store_true",
                        help="实际写入；缺省只报差异")
    p_sync.set_defaults(func=cmd_sync_spec)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
