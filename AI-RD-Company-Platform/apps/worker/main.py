# -*- coding: utf-8 -*-
"""worker 服务入口（13 文档第四章表 54）。

worker 承担模型调用、工具作业、调度派发、资料抓取。进程内两条循环：
  - 作业循环：从队列领取作业，执行工具，提交运行结果
  - 回收循环：租约到期的作业回队（对应 run.timeout 事件）

环境变量缺失在生产环境下拒绝启动（见 packages/shared/config_check.py）。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from packages.shared.config_check import assert_startup_config  # noqa: E402
from packages.shared.core import settings  # noqa: E402


def _session_scope():
    from packages.db.session import session_scope

    return session_scope()


def run_forever(max_jobs: int = 0, idle_sleep: float = 1.0,
                reclaim_every: int = 30, review_every: int = 5) -> None:
    """作业循环 + 回收循环 + 自动复核循环，直到收到终止信号。

    自动复核放在作业循环之后：作业提交后任务才可能处于 submitted，
    复核才有依据可判。复核每 review_every 轮做一次 —— 复核不是热路径，
    太频繁会把轮询窗口压在数据库上。
    """
    from packages.adapters.worker import Worker
    from packages.shared.jobs import reclaim_expired
    from packages.shared.reviews import auto_review_submitted

    worker = Worker(worker_id="worker-" + os.environ.get("HOSTNAME", "local"))
    last_reclaim = 0.0
    rounds = 0
    print("[worker] 启动，租约时长 %ds" % (worker.lease_seconds or settings.job_lease_seconds))
    while True:
        try:
            with _session_scope() as session:
                if time.monotonic() - last_reclaim >= reclaim_every:
                    reclaimed = reclaim_expired(session)
                    if reclaimed:
                        print("[worker] 回收超时作业 %d 个" % len(reclaimed))
                    last_reclaim = time.monotonic()
                results = worker.run_loop(session, max_jobs=max_jobs or 10**9,
                                         idle_sleep=idle_sleep)
                for r in results:
                    print("[worker] 作业 %s → %s%s" % (
                        r.job_id, r.status,
                        ("（" + r.failure_reason + "）") if r.failure_reason else ""))
                rounds += 1
                if rounds % review_every == 0:
                    reviews = auto_review_submitted(session)
                    for r in reviews:
                        print("[worker] 自动复核 %s → %s（复核人 %s）" % (
                            r["task_id"], r["decision"], r["reviewer_id"]))
                        # 复核通过会自动组包并复验 —— 待签收的包就在这里出现
                        delivery = r.get("delivery") or {}
                        if delivery.get("ok"):
                            print("[worker] 自动交付 %s → 待签收（发布 %s）" % (
                                r["task_id"], delivery.get("release_id")))
                        elif delivery:
                            print("[worker] 自动交付 %s 未完成：%s" % (
                                r["task_id"], delivery.get("reason") or "未知"))
        except KeyboardInterrupt:
            print("[worker] 收到终止信号，退出")
            return
        except Exception as exc:  # 循环不得因单次异常退出
            import traceback

            print("[worker] 循环异常：%s: %s" % (type(exc).__name__, exc))
            traceback.print_exc()


def main() -> None:
    assert_startup_config("worker", settings=settings)
    run_forever()


if __name__ == "__main__":
    main()
