# -*- coding: utf-8 -*-
"""scheduler 服务入口（13 文档第四章表 54）。

scheduler 承担派发循环、租约回收、超时检查（11 文档第三章）。
api 健康前只做租约回收不做派发（13 文档第六章启动顺序第四步）。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from packages.shared.config_check import assert_startup_config  # noqa: E402
from packages.shared.core import settings  # noqa: E402


def _api_ready() -> bool:
    """探测 api 是否就绪；未就绪时 scheduler 只做租约回收。"""
    import urllib.error
    import urllib.request

    base = os.environ.get("API_BASE_URL", "http://api:8000")
    try:
        with urllib.request.urlopen(base + "/readyz", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def dispatch_ready_tasks(session, actor_id: str) -> int:
    """对处于 ready 态且依赖已满足的任务做派发。返回派发条数。

    派发顺序遵守 11 文档第四章：优先级覆盖与老任务优先。
    """
    from packages.shared.scheduler import dispatch_and_place, pending_task_ids
    from packages.shared.errors import ApiError

    count = 0
    for task_id in pending_task_ids(session):
        try:
            dispatch_and_place(session, task_id, actor_id=actor_id,
                               trigger_source="timer")
            count += 1
        except ApiError:
            # 阻塞是正常状态，由 scheduler.dispatch_blocked 事件记录
            continue
    return count


def promote_rework(session, actor_id: str) -> int:
    """把返工态任务推回就绪态。返回推进条数。

    返工的路径是 rework → ready → queued → running。推进到 ready 就停 ——
    再往后是派发与执行的事。放在派发之前，让返工的轮次本轮就能排上队。
    """
    from packages.shared.autonomy import promote_rework_tasks

    return len(promote_rework_tasks(session, actor_id=actor_id))


def decompose_requirements(session, actor_id: str) -> int:
    """分解尚未分解的冻结需求版本。返回新建任务数。

    分解在建任务之前发生：需求拆出的任务先是 draft，落到派发队列时
    由调度器正常处理。模型不可用时本步不建任务，也不打断其余步骤 ——
    没有模型只是这一轮没有新研究，不是系统停摆。
    """
    from packages.shared.decomposition import (
        decompose_requirement,
        pending_requirement_versions,
    )

    created = 0
    for rv in pending_requirement_versions(session):
        try:
            outcome = decompose_requirement(session, rv.requirement_version_id,
                                            actor_id=actor_id)
        except Exception as exc:  # 分解失败不拖垮调度循环
            print("[scheduler] 分解需求 %s 失败：%s: %s"
                  % (rv.requirement_version_id, type(exc).__name__, exc))
            continue
        status = outcome.get("status")
        if status == "decomposed":
            created += len(outcome.get("task_ids") or [])
            print("[scheduler] 分解需求 %s → 新建任务 %d 个"
                  % (rv.requirement_version_id, len(outcome.get("task_ids") or [])))
        elif status != "already_decomposed":
            print("[scheduler] 分解需求 %s 未建任务（%s）"
                  % (rv.requirement_version_id, status))
    return created


def understand_directions(session, actor_id: str) -> int:
    """理解 CEO 提交的指令。返回被理解的指令数。

    这是研究闭环的第一环：CEO 只提需求，理解、澄清、拆解、派发都是
    公司自己的事。模型不可用时本步不动 —— 指令留在队列里，下一轮再来，
    不打断其余步骤。
    """
    from packages.shared.intake import analyze_direction, pending_directions

    count = 0
    for d in pending_directions(session):
        try:
            outcome = analyze_direction(session, d.direction_id, actor_id=actor_id)
        except Exception as exc:
            print("[scheduler] 理解指令 %s 失败：%s: %s"
                  % (d.direction_id, type(exc).__name__, exc))
            continue
        status = outcome.get("status")
        if status in ("analyzed", "clarifying"):
            count += 1
        if status == "analyzed":
            print("[scheduler] 理解指令 %s → 需求版本 %s"
                  % (d.direction_id, outcome.get("requirement_version_id")))
        elif status == "clarifying":
            print("[scheduler] 理解指令 %s → 待澄清 %d 个，等 CEO 答复"
                  % (d.direction_id, outcome.get("pending_count") or 0))
        elif status not in ("already_frozen",):
            print("[scheduler] 理解指令 %s 未推进（%s）"
                  % (d.direction_id, status))
    return count


def archive_due(session, actor_id: str) -> int:
    """归档已签收且过了保留期的项目。返回归档条数。

    归档是总部职责：CEO 签收之后项目就该由公司自己收尾。放在调度循环里
    周期执行 —— 归档的触发条件是时间，不是谁点了按钮。
    """
    from packages.shared.retention import archive_due_projects

    archived = archive_due_projects(session, actor_id=actor_id)
    for pid in archived:
        print("[scheduler] 项目 %s 归档" % pid)
    return len(archived)


def dispose_expired_logs(session, actor_id: str) -> int:
    """按各项目策略处置到期的运行日志。返回清理掉的日志数。

    07 文档表 8「运行日志 180 天，到期清理」与项目归档并行 —— 日志到期
    就该清理，不必等项目先归档。交付包与产物不参与处置。
    """
    from packages.shared.retention import dispose_expired_logs as _dispose

    summary = _dispose(session, actor_id=actor_id)
    if summary.get("removed"):
        print("[scheduler] 清理到期运行日志 %d 份" % summary["removed"])
    for failed in summary.get("failed") or []:
        print("[scheduler] 处置项目 %s 日志失败：%s"
              % (failed.get("project_id"), failed.get("reason")))
    return int(summary.get("removed") or 0)


def run_forever(interval: float | None = None) -> None:
    from packages.db.session import session_scope
    from packages.shared.jobs import reclaim_expired

    interval = interval or float(settings.scheduler_interval)
    actor_id = "service:scheduler"
    print("[scheduler] 启动，循环间隔 %ss" % interval)
    while True:
        try:
            with session_scope() as session:
                reclaimed = reclaim_expired(session)
                if reclaimed:
                    print("[scheduler] 回收超时作业 %d 个" % len(reclaimed))
                promoted = promote_rework(session, actor_id)
                if promoted:
                    print("[scheduler] 返工任务回到就绪态 %d 个" % promoted)
                # 提交后再调模型。
                #
                # 需求理解与分解都要调外部模型，本机端点单次往返普遍在
                # 100–400 秒。SQLite 只有一个写锁，攥着事务不放，api 的
                # 写请求就全线撞「database is locked」。理解与分解各自
                # 独立落库，先提交不会丢状态。
                session.commit()
                understood = understand_directions(session, actor_id)
                if understood:
                    print("[scheduler] 理解 CEO 指令 %d 条" % understood)
                session.commit()
                decomposed = decompose_requirements(session, actor_id)
                if decomposed:
                    print("[scheduler] 需求分解新建任务 %d 个" % decomposed)
                # 留存处置放在派发之前 —— 清理是重活，派发不能被拖住。
                disposed = dispose_expired_logs(session, actor_id)
                if disposed:
                    print("[scheduler] 到期运行日志已清理 %d 份" % disposed)
                archived = archive_due(session, actor_id)
                if archived:
                    print("[scheduler] 已归档项目 %d 个" % archived)
                if _api_ready():
                    n = dispatch_ready_tasks(session, actor_id)
                    if n:
                        print("[scheduler] 派发 %d 个任务" % n)
                else:
                    print("[scheduler] api 未就绪，本轮只做租约回收")
        except KeyboardInterrupt:
            print("[scheduler] 收到终止信号，退出")
            return
        except Exception as exc:
            print("[scheduler] 循环异常：%s: %s" % (type(exc).__name__, exc))
        time.sleep(interval)


def main() -> None:
    assert_startup_config("scheduler", settings=settings)
    run_forever()


if __name__ == "__main__":
    main()
