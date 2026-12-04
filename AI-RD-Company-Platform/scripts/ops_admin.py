# -*- coding: utf-8 -*-
"""运维控制入口：项目暂停、权限撤销、预算检查（13 文档第八、九章）。

契约 84 端点中没有运维控制端点，这些动作走运维脚本而非 API。

用法:
  python -m scripts.ops_admin pause --project <id> --reason "<理由>" [--scope dispatch|all]
                                          [--resume-condition "<恢复条件>"]
  python -m scripts.ops_admin resume --project <id>
  python -m scripts.ops_admin paused
  python -m scripts.ops_admin revoke-access --subject <id> --scope "<范围>"
                                          [--effective-at <ISO 时间>]
  python -m scripts.ops_admin budget --project <id> [--projected <金额>]
  python -m scripts.ops_admin integrity --rule <规则> --subject <id>
                                     --object <id> --action <处置>
"""
from __future__ import annotations

import argparse
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def cmd_pause(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.ops import pause_project

    with session_scope() as session:
        try:
            result = pause_project(session, args.project, reason=args.reason,
                                   scope=args.scope,
                                   resume_condition=args.resume_condition,
                                   actor_id=args.actor_id)
        except LookupError as exc:
            print("暂停失败：%s" % exc)
            return 1
    print("已暂停项目 %s（范围 %s）" % (result["project_id"], result["scope"]))
    print("  理由：%s" % result["reason"])
    print("  恢复条件：%s" % (result["resume_condition"] or "（未设定）"))
    print("  推迟领取的作业：%d" % len(result["suspended_jobs"]))
    return 0


def cmd_resume(args) -> int:
    """恢复项目：发起项目状态迁移，迁移后暂停态自然解除。"""
    from packages.db.session import session_scope
    from packages.shared.ops import is_project_paused
    from packages.shared.projects import change_project_status

    with session_scope() as session:
        if not is_project_paused(session, args.project):
            print("项目 %s 未处于暂停态" % args.project)
            return 1
        try:
            change_project_status(session, args.project, to_status=args.status,
                                  actor_id=args.actor_id, reason=args.reason)
        except LookupError as exc:
            print("恢复失败：%s" % exc)
            return 1
    print("已恢复项目 %s（状态 %s）" % (args.project, args.status))
    return 0


def cmd_paused(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.ops import paused_projects

    with session_scope() as session:
        items = paused_projects(session)
    if not items:
        print("无暂停项目")
        return 0
    for pid, info in sorted(items.items()):
        print("%s  范围=%s  暂停于=%s  理由=%s"
              % (pid, info.get("scope", ""), info.get("paused_at", ""),
                 info.get("reason", "")))
    return 0


def cmd_revoke_access(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.ops import revoke_access

    with session_scope() as session:
        result = revoke_access(session, args.subject, scope=args.scope,
                                effective_at=args.effective_at,
                                actor_id=args.actor_id)
    print("已撤销访问：主体 %s，范围 %s，生效于 %s"
          % (result["subject_id"], result["scope"], result["effective_at"]))
    return 0


def cmd_budget(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.ops import enforce_budget

    with session_scope() as session:
        result = enforce_budget(session, args.project, projected=args.projected,
                                actor_id=args.actor_id)
    print("预算检查：%s" % result["status"])
    if result["status"] == "exceeded":
        print("  额度 %s，已用 %s，预计 %s" % (result["limit"], result["spent"],
                                          result["projected"]))
        print("  已暂停的作业：%d" % len(result["suspended_jobs"]))
    elif result["status"] == "ok":
        print("  额度 %s，已用 %s，预计 %s" % (result["limit"], result["spent"],
                                          result["projected"]))
    else:
        print("  项目不存在：%s" % result["project_id"])
        return 1
    return 0


def cmd_integrity(args) -> int:
    from packages.db.session import session_scope
    from packages.shared.ops import report_integrity_violation

    with session_scope() as session:
        result = report_integrity_violation(session, rule=args.rule,
                                            subject_id=args.subject,
                                            object_id=args.object,
                                            action=args.action,
                                            actor_id=args.actor_id,
                                            project_id=args.project)
    print("已登记诚信命中：规则 %s，主体 %s，对象 %s，处置 %s"
          % (result["rule"], result["subject_id"], result["object_id"],
             result["action"]))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="运维控制")
    ap.add_argument("--actor-id", default="service:ops")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_pause = sub.add_parser("pause", help="暂停项目派发")
    p_pause.add_argument("--project", required=True)
    p_pause.add_argument("--reason", required=True)
    p_pause.add_argument("--scope", default="dispatch", choices=["dispatch", "all"])
    p_pause.add_argument("--resume-condition", default="")
    p_pause.set_defaults(func=cmd_pause)

    p_resume = sub.add_parser("resume", help="恢复暂停项目")
    p_resume.add_argument("--project", required=True)
    p_resume.add_argument("--status", default="scheduled")
    p_resume.add_argument("--reason", default="恢复派发")
    p_resume.set_defaults(func=cmd_resume)

    p_paused = sub.add_parser("paused", help="列出暂停项目")
    p_paused.set_defaults(func=cmd_paused)

    p_revoke = sub.add_parser("revoke-access", help="撤销访问权")
    p_revoke.add_argument("--subject", required=True)
    p_revoke.add_argument("--scope", required=True)
    p_revoke.add_argument("--effective-at", default=None)
    p_revoke.set_defaults(func=cmd_revoke_access)

    p_budget = sub.add_parser("budget", help="预算检查")
    p_budget.add_argument("--project", required=True)
    p_budget.add_argument("--projected", type=float, default=0.0)
    p_budget.set_defaults(func=cmd_budget)

    p_int = sub.add_parser("integrity", help="登记研究诚信命中")
    p_int.add_argument("--rule", required=True)
    p_int.add_argument("--subject", required=True)
    p_int.add_argument("--object", required=True)
    p_int.add_argument("--action", required=True)
    p_int.add_argument("--project", default=None)
    p_int.set_defaults(func=cmd_integrity)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
