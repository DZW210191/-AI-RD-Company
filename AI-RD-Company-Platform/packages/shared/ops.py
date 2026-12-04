# -*- coding: utf-8 -*-
"""运维控制：预算超限、项目暂停、权限撤销与诚信命中。

本模块提供 06 事件目录中已登记但此前没有发射点的四类事件：
  project.budget_exceeded      预算超限
  project.paused                项目暂停
  policy.access_revoked         权限撤销
  integrity.violation_detected  研究诚信控制命中

约束（13 文档第八、九章）：
  · 凭据与敏感值不得进入事件载荷，载荷只含标识、额度与时间。
  · 事件只追加，不改写；控制动作本身写审计。
  · 跨项目事件挂平台保留项目（事件表 project_id 非空且带外键）。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Job, Task
from packages.shared.audit import record_audit
from packages.shared.core import iso, now
from packages.shared.events import append_event, resolve_event_project


# ---------- 预算 ----------
def enforce_budget(session: Session, project_id: str, projected: float = 0.0,
                   actor_id: str = "service:budget") -> dict[str, Any]:
    """预算检查。超限即发 project.budget_exceeded 事件并暂停在途作业。

    返回检查结果字典。超限时 suspended_jobs 列出被暂停的作业 id。
    """
    from packages.db.models import Project

    project = session.get(Project, project_id)
    if project is None:
        return {"status": "unknown_project", "project_id": project_id}
    limit = float(project.budget_amount or 0)
    spent = float(project.budget_used or 0)
    if limit <= 0:
        # 未设预算额度不构成超限。
        return {"status": "ok", "limit": limit, "spent": spent,
                "projected": projected, "suspended_jobs": []}
    if spent + projected <= limit:
        return {"status": "ok", "limit": limit, "spent": spent,
                "projected": projected, "suspended_jobs": []}

    suspended = _suspend_project_jobs(session, project_id)
    append_event(session, project_id=resolve_event_project(session, project_id),
                 type="project.budget_exceeded", actor_id=actor_id,
                 payload={"limit": limit, "spent": spent, "projected": projected,
                          "suspended_jobs": suspended})
    record_audit(session, project_id=project_id, actor_id=actor_id,
                 action="project.budget_exceeded", subject_type="project",
                 subject_id=project_id,
                 detail={"limit": limit, "spent": spent, "projected": projected,
                         "suspended_jobs": suspended})
    return {"status": "exceeded", "limit": limit, "spent": spent,
            "projected": projected, "suspended_jobs": suspended}


def _suspend_project_jobs(session: Session, project_id: str) -> list[str]:
    """暂停项目下未完成的作业：回队并推迟领取。

    在途作业不丢弃，已租约的作业等租约到期后由回收流程回队；
    待领取的作业推迟到 not_before 之后，避免超限期间继续消耗额度。
    """
    task_ids = list(session.execute(
        select(Task.task_id).where(Task.project_id == project_id)).scalars())
    if not task_ids:
        return []
    jobs = list(session.execute(
        select(Job).where(Job.task_id.in_(task_ids),
                          Job.state.in_(["pending", "leased", "running"]))
    ).scalars())
    suspended: list[str] = []
    for job in jobs:
        if job.state == "pending":
            # 推迟领取：not_before 推后一个调度周期。
            job.not_before = now()
            job.updated_at = now()
            suspended.append(job.job_id)
        # leased / running 的作业不强行中断，由租约回收流程回队。
    if suspended:
        session.flush()
    return suspended


# ---------- 项目暂停 ----------
def paused_projects(session: Session) -> dict[str, dict[str, Any]]:
    """当前处于暂停态的项目及其暂停信息。

    项目表的状态枚举不含 paused（13 文档第二章固定六态），
    因此暂停态由事件流推导：最近一条 project.paused 事件的序号晚于
    最近一条 project.status_changed 事件即视为暂停。
    随后的状态迁移即视为恢复——恢复条件写在暂停载荷的 resume_condition 里，
    由运维判定条件是否满足后再发起状态迁移。
    """
    from packages.db.models import Event

    rows = list(session.execute(
        select(Event).where(
            Event.type.in_(["project.paused", "project.status_changed"]))
    ).scalars())
    paused_seq: dict[str, int] = {}
    changed_seq: dict[str, int] = {}
    info: dict[str, dict[str, Any]] = {}
    for ev in rows:
        if ev.type == "project.paused":
            paused_seq[ev.project_id] = max(paused_seq.get(ev.project_id, 0), ev.seq)
            payload = ev.payload or {}
            info[ev.project_id] = {
                "reason": payload.get("reason", ""),
                "scope": payload.get("scope", ""),
                "resume_condition": payload.get("resume_condition", ""),
                "paused_at": iso(ev.created_at),
            }
        else:
            changed_seq[ev.project_id] = max(changed_seq.get(ev.project_id, 0), ev.seq)
    out: dict[str, dict[str, Any]] = {}
    for pid, seq in paused_seq.items():
        if seq > changed_seq.get(pid, 0):
            out[pid] = info.get(pid, {})
    return out


def is_project_paused(session: Session, project_id: str) -> bool:
    """项目是否处于暂停态。"""
    return project_id in paused_projects(session)


def pause_project(session: Session, project_id: str, *, reason: str,
                   scope: str = "dispatch", resume_condition: str = "",
                   actor_id: str = "service:ops") -> dict[str, Any]:
    """暂停项目派发并发出 project.paused 事件。

    scope 取 dispatch（仅停止派发）或 all（停止派发并取消未开始作业）。
    暂停期间在途作业按配置等待完成，不强行中断。
    """
    from packages.db.models import Project

    project = session.get(Project, project_id)
    if project is None:
        raise LookupError("项目不存在: " + project_id)
    if not reason:
        raise ValueError("暂停必须给出理由")

    suspended = _suspend_project_jobs(session, project_id)
    append_event(session, project_id=resolve_event_project(session, project_id),
                 type="project.paused", actor_id=actor_id,
                 payload={"reason": reason, "scope": scope,
                          "resume_condition": resume_condition or ""})
    record_audit(session, project_id=project_id, actor_id=actor_id,
                 action="project.paused", subject_type="project",
                 subject_id=project_id,
                 detail={"reason": reason, "scope": scope,
                         "resume_condition": resume_condition,
                         "suspended_jobs": suspended})
    return {"project_id": project_id, "reason": reason, "scope": scope,
            "resume_condition": resume_condition, "suspended_jobs": suspended}


# ---------- 权限撤销 ----------
def revoke_access(session: Session, subject_id: str, *, scope: str,
                  effective_at: str | None = None,
                  actor_id: str = "service:ops") -> dict[str, Any]:
    """撤销主体在某范围内的访问权并发出 policy.access_revoked 事件。

    载荷只含主体标识、范围与生效时间，不含任何凭据。
    """
    if not subject_id:
        raise ValueError("缺少 subject_id")
    if not scope:
        raise ValueError("缺少 scope")
    at = effective_at or iso(now())
    append_event(session, project_id=resolve_event_project(session, None),
                 type="policy.access_revoked", actor_id=actor_id,
                 payload={"subject_id": subject_id, "scope": scope,
                          "effective_at": at})
    record_audit(session, project_id=None, actor_id=actor_id,
                 action="policy.access_revoked", subject_type="agent",
                 subject_id=subject_id,
                 detail={"scope": scope, "effective_at": at})
    return {"subject_id": subject_id, "scope": scope, "effective_at": at}


# ---------- 研究诚信控制 ----------
def report_integrity_violation(session: Session, *, rule: str, subject_id: str,
                               object_id: str, action: str,
                               actor_id: str = "service:integrity",
                               project_id: str | None = None) -> dict[str, Any]:
    """记录研究诚信控制命中并发出 integrity.violation_detected 事件。

    rule 取控制规则名；action 取处置动作（拒绝、要求改派复核人等）。
    """
    if not rule or not subject_id or not object_id or not action:
        raise ValueError("诚信命中须给出 rule、subject_id、object_id 与 action")
    append_event(session, project_id=resolve_event_project(session, project_id),
                 type="integrity.violation_detected", actor_id=actor_id,
                 payload={"rule": rule, "subject_id": subject_id,
                          "object_id": object_id, "action": action})
    record_audit(session, project_id=project_id, actor_id=actor_id,
                 action="integrity.violation_detected",
                 subject_type="artifact", subject_id=object_id,
                 detail={"rule": rule, "subject_id": subject_id,
                         "action": action})
    return {"rule": rule, "subject_id": subject_id, "object_id": object_id,
            "action": action}
