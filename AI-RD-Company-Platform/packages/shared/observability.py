# -*- coding: utf-8 -*-
"""调度观测（11 文档第九章表 8）。

六项观测项：
  1. 队列视图       —— 待调度任务、等待时长、阻塞原因
  2. 负载分布       —— 各智能体的在途任务数与并发上限占比
  3. 派发失败原因   —— 按原因分类的拒绝计数
  4. 等待时长分布   —— 任务从入队到被派发的时长分布
  5. 抢占与超时计数 —— 超时回收与强制改派的次数
  6. 独立性拒绝计数 —— 因独立约束排除候选的次数

约束（11 文档第九章注）：观测数据不得成为对智能体的评价依据。
成功率仅用于派发打分，不进入人员档案的展示。本模块因此不导出成功率。

**项目级成功率的口径**

本模块导出 `project_metrics`，给出的是**项目级**成功率：任务从
submitted 到 accepted 的比例、运行的退出码成功率、交付包的复验通过率。
这些是项目健康度的指标，不是对任何人的评价 —— 因此不按 agent 维度
拆分，也不出现在任何人员档案里。人员维度的成功率仍然只留在派发打分
（scheduler.py 的 hist_term）里。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import DispatchDecision, Job, Release, Run, Task
from packages.shared.core import as_utc, now

# 等待时长分布的桶（秒）
WAIT_BUCKETS = (0, 30, 60, 300, 900, 3600, float("inf"))
WAIT_BUCKET_LABELS = ("0-30s", "30-60s", "1-5m", "5-15m", "15-60m", "60m+")


@dataclass
class ObservabilityReport:
    """一次调度观测快照。"""
    generated_at: str
    queue: list[dict] = field(default_factory=list)
    load: list[dict] = field(default_factory=list)
    rejection_reasons: list[dict] = field(default_factory=list)
    wait_distribution: list[dict] = field(default_factory=list)
    preempt_timeout_count: int = 0
    independence_rejection_count: int = 0
    manual_override_count: int = 0
    total_waiting: int = 0
    total_blocked: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "queue": self.queue,
            "load": self.load,
            "rejection_reasons": self.rejection_reasons,
            "wait_distribution": self.wait_distribution,
            "preempt_timeout_count": self.preempt_timeout_count,
            "independence_rejection_count": self.independence_rejection_count,
            "manual_override_count": self.manual_override_count,
            "total_waiting": self.total_waiting,
            "total_blocked": self.total_blocked,
        }


def _bucket_of(seconds: float) -> str:
    for i in range(len(WAIT_BUCKETS) - 1):
        if seconds < WAIT_BUCKETS[i + 1]:
            return WAIT_BUCKET_LABELS[i]
    return WAIT_BUCKET_LABELS[-1]


def collect(session: Session, *, project_id: str | None = None) -> ObservabilityReport:
    """采集六项观测指标。"""
    report = ObservabilityReport(generated_at=now().isoformat())

    # 1) 队列视图：待调度任务、等待时长、阻塞原因
    stmt = select(Task).where(Task.status.in_(["draft", "ready", "blocked"]))
    if project_id:
        stmt = stmt.where(Task.project_id == project_id)
    tasks = list(session.execute(
        stmt.order_by(Task.priority.desc(), Task.created_at)).scalars())

    decisions: dict[str, DispatchDecision] = {}
    for t in tasks:
        last = session.execute(
            select(DispatchDecision).where(DispatchDecision.task_id == t.task_id)
            .order_by(DispatchDecision.created_at.desc()).limit(1)
        ).scalar_one_or_none()
        if last is not None:
            decisions[t.task_id] = last

    now_dt = now()
    for t in tasks:
        waiting_since = as_utc(t.created_at)
        waiting_seconds = max(0.0, (now_dt - waiting_since).total_seconds()) if waiting_since else 0.0
        last = decisions.get(t.task_id)
        candidate_count = 0
        if last is not None and isinstance(last.candidates, dict):
            candidate_count = int(last.candidates.get("considered") or 0)
        report.queue.append({
            "task_id": t.task_id,
            "project_id": t.project_id,
            "key": t.key,
            "title": t.title,
            "state": _queue_state(t),
            "status": t.status,
            "priority": t.priority,
            "owner_id": t.owner_agent_id,
            "waiting_since": waiting_since.isoformat() if waiting_since else None,
            "waiting_seconds": round(waiting_seconds, 1),
            "blocked_reason": t.block_reason or (last.blocked_reason if last else None),
            "candidate_count": candidate_count,
            "blocked_scope": _blocked_scope(t),
            "required_capabilities": list(t.required_capabilities or []),
            "required_tools": list(t.allowed_tools or []),
            "review_only": bool(t.review_only),
        })
    report.total_waiting = sum(1 for x in report.queue if x["state"] == "waiting")
    report.total_blocked = sum(1 for x in report.queue if x["state"] == "blocked")

    # 2) 负载分布：在途任务数与并发上限占比
    from packages.shared.scheduler import load_candidates

    for c in load_candidates(session):
        report.load.append({
            "agent_id": c.agent_id,
            "role": c.role,
            "current_load": c.current_load,
            "max_concurrency": c.max_concurrency,
            "utilization": round(c.load_ratio(), 4),
            "load_ratio": round(c.load_ratio(), 4),
            "availability": c.availability,
        })

    # 3) 派发失败原因：按原因分类的拒绝计数
    reason_stmt = select(DispatchDecision.blocked_reason, func.count())
    if project_id:
        reason_stmt = reason_stmt.join(Task, Task.task_id == DispatchDecision.task_id) \
            .where(Task.project_id == project_id)
    reason_stmt = reason_stmt.where(DispatchDecision.blocked_reason.isnot(None)) \
        .group_by(DispatchDecision.blocked_reason)
    for reason, count in session.execute(reason_stmt):
        report.rejection_reasons.append({
            "reason_code": reason, "count": int(count),
        })
    report.rejection_reasons.sort(key=lambda x: (-x["count"], x["reason_code"]))

    # 4) 等待时长分布：任务从入队到被派发的时长
    buckets: dict[str, int] = {label: 0 for label in WAIT_BUCKET_LABELS}
    for t in tasks:
        created = as_utc(t.created_at)
        if created is None:
            continue
        waited = max(0.0, (now_dt - created).total_seconds())
        buckets[_bucket_of(waited)] += 1
    report.wait_distribution = [
        {"bucket": label, "count": buckets[label]} for label in WAIT_BUCKET_LABELS
    ]

    # 5) 抢占与超时计数：超时回收的作业数
    timeout_events = session.execute(
        select(func.count()).select_from(Job).where(Job.state == "pending")
    ).scalar_one()
    report.preempt_timeout_count = int(timeout_events or 0)

    override_stmt = select(func.count()).select_from(DispatchDecision) \
        .where(DispatchDecision.manual_override.is_(True))
    if project_id:
        override_stmt = override_stmt.join(
            Task, Task.task_id == DispatchDecision.task_id) \
            .where(Task.project_id == project_id)
    report.manual_override_count = int(session.execute(override_stmt).scalar_one() or 0)

    # 6) 独立性拒绝计数：因独立约束排除候选的次数
    independence_stmt = select(func.count()).select_from(DispatchDecision) \
        .where(DispatchDecision.blocked_reason == "DISPATCH_REJECTED")
    if project_id:
        independence_stmt = independence_stmt.join(
            Task, Task.task_id == DispatchDecision.task_id) \
            .where(Task.project_id == project_id)
    report.independence_rejection_count = int(
        session.execute(independence_stmt).scalar_one() or 0)

    return report


def project_metrics(session: Session, project_id: str) -> dict[str, Any]:
    """项目级健康指标。成功率口径是项目级的，不是对人的评价。

    六项：
      1. 任务成功率     —— accepted / (accepted + rework + blocked)
      2. 运行成功率     —— exit_code == 0 的运行占比
      3. 复核通过率     —— accepted 结论占复核结论的比例
      4. 交付复验通过率 —— release.ready 的发布占比
      5. 重跑率         —— attempt > 1 的运行占比（返工代价的直接度量）
      6. 平均运行耗时   —— duration_ms 的均值

    全部按项目过滤，不按 agent 拆分 —— 观测不得成为对智能体的评价依据。
    """
    from packages.db.models import Review

    task_rows = list(session.execute(
        select(Task.status).where(Task.project_id == project_id)).scalars())
    task_total = len(task_rows)
    task_accepted = sum(1 for s in task_rows if s == "accepted")
    task_failed = sum(1 for s in task_rows if s in ("rework", "blocked"))

    run_stmt = select(Run.exit_code, Run.attempt, Run.duration_ms).join(
        Task, Task.task_id == Run.task_id).where(Task.project_id == project_id)
    runs = list(session.execute(run_stmt).all())
    run_total = len(runs)
    run_ok = sum(1 for r in runs if r[0] == 0)
    retried = sum(1 for r in runs if (r[1] or 1) > 1)
    durations = [int(r[2]) for r in runs if r[2] is not None]

    review_rows = list(session.execute(
        select(Review.decision).join(Task, Task.task_id == Review.task_id)
        .where(Task.project_id == project_id)).scalars())
    review_total = len(review_rows)
    review_accepted = sum(1 for d in review_rows if d == "accepted")

    release_rows = list(session.execute(
        select(Release.status).where(Release.project_id == project_id)).scalars())
    release_total = len(release_rows)
    release_ready = sum(1 for s in release_rows if s == "release.ready")

    def _ratio(num: int, den: int) -> float:
        return round(num / den, 4) if den else 0.0

    return {
        "project_id": project_id,
        "task_total": task_total,
        "task_accepted": task_accepted,
        "task_failed": task_failed,
        "task_success_rate": _ratio(task_accepted, task_accepted + task_failed),
        "run_total": run_total,
        "run_success_rate": _ratio(run_ok, run_total),
        "review_total": review_total,
        "review_accept_rate": _ratio(review_accepted, review_total),
        "release_total": release_total,
        "release_ready_rate": _ratio(release_ready, release_total),
        "retry_rate": _ratio(retried, run_total),
        "avg_duration_ms": int(sum(durations) / len(durations)) if durations else 0,
    }


def _queue_state(t: Task) -> str:
    """队列状态。契约取值：waiting、dispatched、blocked、leased。"""
    if t.status == "blocked":
        return "blocked"
    if t.status in ("queued", "running"):
        return "dispatched"
    return "waiting"


def _blocked_scope(t: Task) -> str:
    """阻塞范围：说明阻塞发生在能力、工具、依赖还是资源上。"""
    if t.status != "blocked":
        return ""
    reason = t.block_reason or ""
    if reason in ("DEPENDENCY_NOT_MET", "DEPENDENCY_CYCLE"):
        return "dependency"
    if reason == "TOOL_NOT_REGISTERED":
        return "tool"
    if reason == "NO_CAPABLE_AGENT":
        return "capability"
    if reason == "MODEL_NOT_CONFIGURED":
        return "model"
    if reason == "DISPATCH_REJECTED":
        return "independence"
    if reason == "BUDGET_EXCEEDED":
        return "budget"
    return "other"
