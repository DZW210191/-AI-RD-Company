# -*- coding: utf-8 -*-
"""调度队列、人工改派、岗位画像、主体列表与摘要、审计查询、发布与签收。"""
from __future__ import annotations

import os
from typing import Any

from fastapi import Depends

from ._contract import contract_router
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import (
    Agent,
    AgentProfile,
    AuditEntry,
    Department,
    DispatchDecision,
    Job,
    ModelProfile,
    Release,
    Role,
    Run,
    Task,
    ToolVersion,
)
from packages.db.session import get_db
from packages.shared.audit import record_audit
from packages.shared.core import as_utc, iso, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.permissions import Principal, check_signoff, require_known_agent
from packages.shared.scheduler import (
    dispatch_and_place,
    load_candidates,
    profile_weights,
)

from ._deps import (
    decode_cursor,
    encode_cursor,
    limit_of,
    require_ceo,
    require_auditor,
    require_member,
    require_qa,
    require_supervisor,
    sign_ticket,
)

router = contract_router(tags=["调度与工具"])

# 契约的队列态 → 任务状态集合。契约 state 取 waiting、dispatched、blocked、leased。
_TASK_STATUSES_BY_QUEUE_STATE = {
    "waiting": ["draft", "ready"],
    "dispatched": ["queued", "running"],
    "blocked": ["blocked"],
    "leased": ["running"],
}


# ---------- 调度队列 ----------
@router.post("/scheduler/queue")
def post_scheduler_queue(payload: dict[str, Any], session: Session = Depends(get_db),
                         principal: Principal = Depends(require_member)) -> dict:
    """调度队列视图。返回待调度任务与各岗位负载分布。"""
    lim = limit_of(payload.get("limit"), default=100, maximum=500)
    project_id = payload.get("project_id")
    state = payload.get("state")
    reason = payload.get("reason")

    stmt = select(Task).where(Task.status.in_(["draft", "ready", "blocked"]))
    if project_id:
        principal.require_project(project_id)
        stmt = stmt.where(Task.project_id == project_id)
    if state:
        # 契约的 state 取队列态而非任务态：waiting/dispatched/blocked/leased。
        mapped = _TASK_STATUSES_BY_QUEUE_STATE.get(state)
        if mapped is None:
            raise ApiError("VALIDATION_FAILED",
                           "state 取值须为 waiting、dispatched、blocked 或 leased",
                           {"state": state})
        stmt = stmt.where(Task.status.in_(mapped))
    tasks = list(session.execute(
        stmt.order_by(Task.priority.desc(), Task.created_at).limit(lim)).scalars())
    if reason:
        tasks = [t for t in tasks if (t.block_reason or "") == reason]

    items = []
    now_dt = now()
    for t in tasks:
        last = session.execute(
            select(DispatchDecision).where(DispatchDecision.task_id == t.task_id)
            .order_by(DispatchDecision.created_at.desc()).limit(1)).scalar_one_or_none()
        candidate_count = 0
        if last is not None and isinstance(last.candidates, dict):
            candidate_count = int(last.candidates.get("considered") or 0)
        created = as_utc(t.created_at)
        waiting_seconds = (max(0.0, (now_dt - created).total_seconds())
                           if created else 0.0)
        items.append({"task_id": t.task_id, "project_id": t.project_id,
                      "key": t.key, "title": t.title, "status": t.status,
                      "state": _queue_state(t),
                      "priority": t.priority, "owner_id": t.owner_agent_id,
                      "waiting_since": iso(t.created_at),
                      "waiting_seconds": round(waiting_seconds, 1),
                      "block_reason": t.block_reason,
                      "blocked_reason": last.blocked_reason if last else None,
                      "blocked_scope": _blocked_scope(t),
                      "candidate_count": candidate_count,
                      "required_capabilities": list(t.required_capabilities or []),
                      "required_tools": list(t.allowed_tools or []),
                      "review_only": bool(t.review_only)})

    load = []
    for c in load_candidates(session):
        load.append({"agent_id": c.agent_id, "role": c.role,
                     "current_load": c.current_load,
                     "max_concurrency": c.max_concurrency,
                     "availability": c.availability,
                     "utilization": round(c.load_ratio(), 4),
                     "load_ratio": round(c.load_ratio(), 4)})
    # 六项观测指标（11 文档第九章表 8）。观测是项目健康度的度量，
    # 不是对任何人的评价 —— 因此不含 agent 维度的成功率。
    from packages.shared.observability import collect

    report = collect(session, project_id=project_id)
    out = {"items": items, "load": load, "total": len(items),
           "observability": report.to_dict()}
    if project_id:
        from packages.shared.observability import project_metrics

        out["metrics"] = project_metrics(session, project_id)
    return out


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


@router.post("/tasks/{task_id}/dispatch")
def post_task_dispatch(task_id: str, payload: dict[str, Any],
                       session: Session = Depends(get_db),
                       principal: Principal = Depends(require_supervisor)) -> dict:
    """人工改派。仍受硬过滤与独立性约束，拒绝后给出阻塞码。"""
    t = session.get(Task, task_id)
    if t is None:
        raise ApiError("NOT_FOUND", "任务不存在: " + task_id)
    principal.require_project(t.project_id)
    agent_id = (payload.get("agent_id") or "").strip()
    if not agent_id:
        raise ApiError("VALIDATION_FAILED", "缺少 agent_id")
    expected = payload.get("expected_revision")
    if expected is None:
        raise ApiError("VALIDATION_FAILED", "缺少 expected_revision")
    if t.revision != int(expected):
        raise ApiError("REVISION_CONFLICT", "任务已被他人修改",
                       {"current_revision": t.revision})
    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise ApiError("VALIDATION_FAILED", "改派必须提供理由")

    from packages.shared.scheduler import (
        Candidate,
        DispatchTask,
        hard_filter,
        independence_violation,
        load_dispatch_task,
        soft_score,
    )

    task_ctx = load_dispatch_task(session, task_id)
    candidates = load_candidates(session)
    target = next((c for c in candidates if c.agent_id == agent_id), None)
    if target is None:
        raise ApiError("NO_CAPABLE_AGENT", "指定主体不在候选集内",
                       {"agent_id": agent_id})
    violation = independence_violation(task_ctx, target)
    if violation:
        raise ApiError("DISPATCH_REJECTED", "违反独立性约束: " + violation,
                       {"agent_id": agent_id, "constraint": violation})
    passed, rejected = hard_filter(task_ctx, [target])
    if not passed:
        raise ApiError("NO_CAPABLE_AGENT", "指定主体不满足硬过滤条件",
                       {"agent_id": agent_id, "rejected": len(rejected)})

    weights = profile_weights(session, target.agent_id)
    scored = soft_score(task_ctx, passed, weights)
    selected, score = scored[0]

    from_owner = t.owner_agent_id
    t.owner_agent_id = selected.agent_id
    t.status = "queued"
    t.revision += 1
    t.updated_at = now()
    session.flush()

    # 人工改派同样要解引用入参里的跨任务引用 —— 人工改派常常正是
    # 为了「参数形状不对、改完重跑」，引用没解开的话改完还是跑不了。
    from packages.shared.references import apply_resolved_inputs

    apply_resolved_inputs(session, t)

    tool_id = (list(t.allowed_tools or []) or [None])[0]
    tool_version = None
    if tool_id:
        from packages.shared.tool_registry import latest_tool_version

        tv = latest_tool_version(session, tool_id)
        tool_version = tv.version if tv is not None else None

    # 一个任务只对应一个作业（job 表对 task_id 有唯一约束）。已有作业
    # 时复用并重置 —— 人工改派是「推翻自动停止的决定、重新跑一遍」的
    # 显式动作：作业从 cancelled 复活，人已经改了参数或换了人，原来的
    # 返工上限不该再拦住它。
    #
    # attempt **不回退**：运行记录以 (task_id, attempt) 唯一，回退到 0
    # 会与历史运行撞唯一约束，下一次领取建不出运行记录，作业领了也
    # 交不了结果。改为在历史 attempt 之上继续，并放宽一次上限。
    existing = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().first()
    if existing is not None:
        existing.state = "pending"
        existing.priority = t.priority
        existing.required_tool_id = tool_id or existing.required_tool_id
        existing.required_tool_version = tool_version or existing.required_tool_version
        # attempt 至少要高于历史运行记录的最大 attempt —— 否则下一次
        # 领取建出的运行记录会与历史撞 (task_id, attempt) 唯一约束。
        last_run_attempt = session.execute(
            select(func.max(Run.attempt)).where(Run.task_id == task_id)
        ).scalar() or 0
        existing.attempt = max(int(existing.attempt or 0), int(last_run_attempt))
        existing.max_attempts = max(int(existing.max_attempts or 3),
                                    existing.attempt + 1)
        existing.not_before = now()
        existing.updated_at = now()
        session.flush()
        job = existing
    else:
        job = Job(
            job_id="job_" + task_id.split("_", 1)[-1][:12],
            task_id=task_id, state="pending", priority=t.priority, attempt=0,
            required_tool_id=tool_id,
            required_tool_version=tool_version, max_attempts=3, not_before=now(),
            created_at=now(), updated_at=now())
        session.add(job)
        session.flush()

    # 人工解阻：清掉返工上限的判定标记，让任务回到正常推进轨道。
    if t.block_reason:
        from packages.shared.autonomy import REWORK_LIMIT_MARKER

        t.block_reason = t.block_reason.replace(REWORK_LIMIT_MARKER, "").strip()
        session.flush()

    dispatch_id = new_id("dsp_")
    session.add(DispatchDecision(
        dispatch_id=dispatch_id, task_id=task_id, trigger_source="manual",
        candidates={"considered": 1, "rejected": len(rejected),
                    "manual_agent_id": agent_id},
        selected_agent_id=selected.agent_id, score=score,
        blocked_reason=None, manual_override=True,
        created_by=principal.actor_id, created_at=now()))
    session.flush()

    append_event(session, project_id=t.project_id, type="scheduler.task_dispatched",
                 actor_id=principal.actor_id,
                 payload={"task_id": task_id, "agent_id": selected.agent_id,
                          "candidate_count": 1, "score": round(score, 4),
                          "manual_override": True})
    record_audit(session, project_id=t.project_id, actor_id=principal.actor_id,
                 action="task.dispatch", subject_type="task", subject_id=task_id,
                 detail={"from_owner": from_owner, "to_owner": selected.agent_id,
                         "reason": reason})
    return {"task_id": task_id, "owner_id": selected.agent_id,
            "revision": t.revision, "dispatch_id": dispatch_id}


# ---------- 岗位画像 ----------
@router.get("/agents/{agent_id}/profile")
def get_agent_profile(agent_id: str, session: Session = Depends(get_db),
                      principal: Principal = Depends(require_member)) -> dict:
    """岗位能力画像。能力、工具与数据等级由岗位授权决定，不由模型自述。"""
    from ._deps import assert_self_or_supervisor
    assert_self_or_supervisor(principal, agent_id)
    a = session.get(Agent, agent_id)
    if a is None:
        raise ApiError("NOT_FOUND", "主体不存在: " + agent_id)
    p = session.get(AgentProfile, agent_id)
    from packages.db.models import Membership
    from packages.shared.core import DATA_LEVEL_ORDER
    levels = list((p.data_levels if p else []) or ["public"])
    max_level = max(levels, key=lambda lv: DATA_LEVEL_ORDER.get(lv, 0))
    project_ids = sorted({
        m.project_id for m in session.execute(
            select(Membership).where(Membership.agent_id == agent_id)).scalars()})
    stats = None
    if p is not None:
        stats = {"max_concurrency": p.max_concurrency,
                 "current_load": p.current_load,
                 "load_ratio": round(
                     min(1.0, (p.current_load or 0) / max(1, p.max_concurrency or 1)), 4),
                 "weights": p.weights or {}}
    return {"agent_id": agent_id, "role": a.role_id,
            "department": a.department_id, "manager_id": a.manager_agent_id,
            "capabilities": list((p.capabilities or {}).keys()) if p and isinstance(
                p.capabilities, dict) else list((p.capabilities or []) if p else []),
            "tools": list(p.tools or []) if p else [],
            "model_profile_id": a.model_profile_id,
            "max_data_level": max_level, "project_ids": project_ids,
            "availability": p.availability if p else "available",
            "max_concurrency": p.max_concurrency if p else 0,
            "current_load": p.current_load if p else 0,
            "stats": stats}


# ---------- 主体列表与摘要 ----------
@router.get("/agents")
def get_agents(org_id: str | None = None, role: str | None = None,
               session: Session = Depends(get_db),
               principal: Principal = Depends(require_member)) -> dict:
    stmt = select(Agent)
    if org_id:
        stmt = stmt.where(Agent.org_id == org_id)
    if role:
        stmt = stmt.where(Agent.role_id == role)
    rows = list(session.execute(stmt.order_by(Agent.agent_id)).scalars())
    items = [{"agent_id": a.agent_id, "display_name": a.display_name,
              "actor_type": a.actor_type, "role": a.role_id,
              "department": a.department_id, "status": a.status} for a in rows]
    return {"items": items, "total": len(items)}


@router.get("/agents/{agent_id}")
def get_agent_summary(agent_id: str, session: Session = Depends(get_db),
                      principal: Principal = Depends(require_member)) -> dict:
    a = session.get(Agent, agent_id)
    if a is None:
        raise ApiError("NOT_FOUND", "主体不存在: " + agent_id)
    role = session.get(Role, a.role_id) if a.role_id else None
    dept = session.get(Department, a.department_id) if a.department_id else None
    mp = session.get(ModelProfile, a.model_profile_id) if a.model_profile_id else None
    p = session.get(AgentProfile, agent_id)
    return {"agent_id": a.agent_id, "display_name": a.display_name,
            "role": role.name if role else a.role_id,
            "department": dept.name if dept else a.department_id,
            "manager_id": a.manager_agent_id,
            "model_profile": {"id": mp.model_profile_id, "name": mp.name,
                              "model_id": mp.model_id,
                              "max_data_level": mp.max_data_level} if mp else None,
            "availability": p.availability if p else "available"}


@router.get("/agents/{agent_id}/timeline")
def get_agent_timeline(agent_id: str, cursor: str | None = None,
                        kind: str | None = None, session: Session = Depends(get_db),
                        principal: Principal = Depends(require_member)) -> dict:
    """模型调用、任务、会议、记忆变更摘要。

    条目含 occurred_at、kind、entity_id、summary、actor_id。
    kind 取 model、task、meeting、memory；缺省时四类全给。
    """
    from ._deps import assert_self_or_supervisor
    assert_self_or_supervisor(principal, agent_id)
    from packages.db.models import (
        Event, MemoryEntry, Meeting, ModelInvocation, Task,
    )
    offset = int(decode_cursor(cursor).get("offset", 0))

    items = []
    if kind in (None, "model"):
        for mi in session.execute(
                select(ModelInvocation).where(ModelInvocation.agent_id == agent_id)
                .order_by(ModelInvocation.created_at.desc())).scalars():
            items.append({"kind": "model", "entity_id": mi.invocation_id,
                          "summary": "%s schema_valid=%s" % (
                              mi.model_id, mi.schema_valid),
                          "actor_id": agent_id,
                          "occurred_at": iso(mi.created_at)})
    if kind in (None, "memory"):
        for me in session.execute(
                select(MemoryEntry).where(MemoryEntry.agent_id == agent_id)
                .order_by(MemoryEntry.updated_at.desc())).scalars():
            items.append({"kind": "memory", "entity_id": me.entry_id,
                          "summary": "%s %s" % (me.kind, me.status),
                          "actor_id": agent_id,
                          "occurred_at": iso(me.updated_at)})
    if kind in (None, "task"):
        for t in session.execute(
                select(Task).where(Task.owner_agent_id == agent_id)
                .order_by(Task.updated_at.desc())).scalars():
            items.append({"kind": "task", "entity_id": t.task_id,
                          "summary": "%s %s" % (t.key, t.status),
                          "actor_id": agent_id,
                          "occurred_at": iso(t.updated_at)})
    if kind in (None, "meeting"):
        # participants 为 JSON 数组，跨库一致做法是取回后在内存中过滤。
        for m in session.execute(
                select(Meeting).order_by(Meeting.created_at.desc())).scalars():
            if agent_id not in list(m.participants or []):
                continue
            items.append({"kind": "meeting", "entity_id": m.meeting_id,
                          "summary": "%s %s" % (m.status, m.round_index),
                          "actor_id": agent_id,
                          "occurred_at": iso(m.created_at)})
    if kind in (None, "event"):
        for ev in session.execute(
                select(Event).where(Event.actor_id == agent_id)
                .order_by(Event.created_at.desc()).limit(200)).scalars():
            items.append({"kind": "event", "entity_id": ev.event_id,
                          "summary": ev.type, "actor_id": ev.actor_id,
                          "occurred_at": iso(ev.created_at)})
    items.sort(key=lambda i: i["occurred_at"] or "", reverse=True)
    total = len(items)
    page = items[offset:offset + 100]
    return {"items": page, "total": total,
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(page)})}}


# ---------- 审计 ----------
@router.get("/audit")
def get_audit(project_id: str | None = None, actor_id: str | None = None,
              artifact_id: str | None = None, from_: str | None = None,
              to: str | None = None, format: str | None = None,
              session: Session = Depends(get_db),
              principal: Principal = Depends(require_auditor)) -> dict:
    """审计查询与导出。"""
    stmt = select(AuditEntry)
    if project_id:
        stmt = stmt.where(AuditEntry.project_id == project_id)
    if actor_id:
        stmt = stmt.where(AuditEntry.actor_id == actor_id)
    if artifact_id:
        stmt = stmt.where(AuditEntry.subject_id == artifact_id)
    if from_:
        stmt = stmt.where(AuditEntry.created_at >= _parse(from_))
    if to:
        stmt = stmt.where(AuditEntry.created_at <= _parse(to))
    total = session.execute(
        select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = list(session.execute(
        stmt.order_by(AuditEntry.created_at.desc()).limit(500)).scalars())
    items = [{"audit_id": a.audit_id, "project_id": a.project_id,
              "actor_id": a.actor_id, "action": a.action,
              "subject_type": a.subject_type, "subject_id": a.subject_id,
              "detail": a.detail, "created_at": iso(a.created_at)} for a in rows]
    return {"items": items, "total": int(total), "export_url": None}


def _parse(text: str):
    import datetime
    from packages.shared.errors import ApiError

    try:
        dt = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        raise ApiError("VALIDATION_FAILED", "时间戳格式无效: " + str(text))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


# ---------- 发布与签收 ----------
releases_router = contract_router(tags=["交付 签收与审计"])


@releases_router.post("/releases")
def post_releases(payload: dict[str, Any], session: Session = Depends(get_db),
                  principal: Principal = Depends(require_qa)) -> dict:
    """创建发布候选并冻结版本。

    冻结时真实组装交付包：生成 ZIP、README.docx 与 manifest.json，
    交付包整体哈希写入 release.zip_sha256。
    """
    from packages.db.models import ReleaseItem, RequirementVersion
    from packages.shared.releases import assemble_release

    requirement_version = (payload.get("requirement_version") or "").strip()
    if not requirement_version:
        raise ApiError("VALIDATION_FAILED", "缺少 requirement_version")
    # 发布必须归属项目：契约的请求字段表未列 project_id，
    # 因此缺省时按冻结的需求版本反查所属项目。
    project_id = (payload.get("project_id") or "").strip()
    if not project_id:
        rv = session.get(RequirementVersion, requirement_version)
        if rv is None:
            raise ApiError("NOT_FOUND", "需求版本不存在: " + requirement_version)
        project_id = rv.project_id
    principal.require_project(project_id)
    items = payload.get("items") or []
    if not items:
        raise ApiError("VALIDATION_FAILED", "items 不得为空")
    delivery_format = payload.get("delivery_format") or ["zip"]
    if list(delivery_format) != ["zip"]:
        raise ApiError("VALIDATION_FAILED", "delivery_format 目前仅支持 zip",
                       {"delivery_format": delivery_format})

    # release.created_by 外键指向 agent 表：主体不在册写进去就是 FK 违约。
    require_known_agent(session, principal.actor_id, field="created_by")
    release = Release(
        release_id=new_id("rel_"), project_id=project_id,
        requirement_version_id=requirement_version, status="draft",
        target_os=payload.get("target_os") or "", zip_sha256="",
        created_by=principal.actor_id, created_at=now())
    session.add(release)
    session.flush()
    for i, it in enumerate(items, start=1):
        session.add(ReleaseItem(
            release_item_id=new_id("ri_"), release_id=release.release_id,
            artifact_version_id=it.get("artifact_version_id") or "",
            media_type=it.get("media_type") or "application/octet-stream",
            role=it.get("role") or "data", sha256=it.get("sha256") or "",
            entry_no=i))
    session.flush()

    # 组装交付包并冻结。组装失败即整单失败，不产生半成品发布。
    assembled = assemble_release(session, release)
    release.status = "frozen"
    session.flush()
    append_event(session, project_id=project_id,
                 type="release.candidate_created", actor_id=principal.actor_id,
                 payload={"release_id": release.release_id,
                          "requirement_version_id": requirement_version,
                          "zip_sha256": release.zip_sha256,
                          "item_count": len(items)})
    record_audit(session, project_id=project_id, actor_id=principal.actor_id,
                 action="release.assemble", subject_type="release",
                 subject_id=release.release_id,
                 detail={"zip_sha256": release.zip_sha256,
                         "item_count": len(items)})
    return {"release_id": release.release_id, "status": release.status,
            "zip_sha256": release.zip_sha256, "item_count": len(items)}


@releases_router.get("/releases/{release_id}")
def get_release(release_id: str, session: Session = Depends(get_db),
                principal: Principal = Depends(require_member)) -> dict:
    from packages.db.models import ReleaseItem
    from packages.shared.releases import (
        latest_signoff,
        load_manifest,
        verification_of,
    )

    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)
    items = list(session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release_id)
        .order_by(ReleaseItem.entry_no)).scalars())
    so = latest_signoff(session, release_id)
    verification = verification_of(load_manifest(release_id))
    return {"release_id": r.release_id, "status": r.status,
            "requirement_version": r.requirement_version_id,
            "items": [{"release_item_id": i.release_item_id,
                       "artifact_version_id": i.artifact_version_id,
                       "media_type": i.media_type, "role": i.role,
                       "sha256": i.sha256, "entry_no": i.entry_no}
                      for i in items],
            "zip_sha256": r.zip_sha256, "target_os": r.target_os,
            "verification": verification,
            "signoff": {"signoff_id": so.signoff_id, "decision": so.decision,
                        "reason": so.reason, "signed_at": iso(so.signed_at),
                        "required_changes": list(so.required_changes or [])}
            if so is not None else None}


@releases_router.get("/releases/{release_id}/bundle")
def get_release_bundle(release_id: str, session: Session = Depends(get_db),
                       principal: Principal = Depends(require_member)) -> dict:
    """获取交付包。返回下载凭据与 manifest，manifest 不含自身条目。"""
    import datetime

    from packages.shared.core import settings
    from packages.shared.releases import load_manifest, release_zip_path

    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)
    if not r.zip_sha256:
        raise ApiError("CONFLICT", "发布尚未冻结交付包，无可下载的包")

    manifest = load_manifest(release_id)
    if manifest is None:
        raise ApiError("ARTIFACT_MISSING", "交付包清单缺失: " + release_id)

    expires = now() + datetime.timedelta(seconds=settings.download_ticket_ttl)
    zip_ticket = sign_ticket({"release_id": release_id,
                               "object_key": os.path.relpath(
                                   release_zip_path(release_id),
                                   settings.storage_root).replace("\\", "/"),
                               "media_type": "application/zip",
                               "actor_id": principal.actor_id,
                               "sha256": r.zip_sha256,
                               "exp": iso(expires)})
    manifest_ticket = sign_ticket({"release_id": release_id,
                                   "object_key": "releases/%s/manifest.json" % release_id,
                                   "media_type": "application/json",
                                   "actor_id": principal.actor_id,
                                   "exp": iso(expires)})
    zip_url = "/api/v1/downloads?ticket=" + zip_ticket
    return {"download_url": zip_url,
            "zip_download_url": zip_url,
            "manifest_download_url": "/api/v1/downloads?ticket=" + manifest_ticket,
            "zip_sha256": r.zip_sha256,
            "manifest": manifest,
            "expires_at": iso(expires)}


@releases_router.post("/releases/{release_id}/verify")
def post_release_verify(release_id: str, payload: dict[str, Any],
                        session: Session = Depends(get_db),
                        principal: Principal = Depends(require_qa)) -> dict:
    """登记成品包复验结果。

    复验绑定「下载后的同一个包」：请求的 zip_sha256 必须与冻结值一致。
    复验方须与产出方不同主体（独立性由服务端强制）。
    全部强制验收项通过则进入 release.ready（待签收），否则退回 draft。
    """
    from packages.shared.releases import (
        assert_verification_independence,
        persist_verification,
        record_verification,
        transition_release,
    )

    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)

    zip_sha256 = (payload.get("zip_sha256") or "").strip()
    if not zip_sha256:
        raise ApiError("VALIDATION_FAILED", "缺少 zip_sha256")
    target_environment = (payload.get("target_environment") or "").strip()
    if not target_environment:
        raise ApiError("VALIDATION_FAILED", "缺少 target_environment")
    results = payload.get("results") or []
    if not isinstance(results, list) or not results:
        raise ApiError("VALIDATION_FAILED", "results 不得为空")

    if r.status not in ("frozen", "release.ready"):
        raise ApiError("CONFLICT",
                       "发布当前状态不可复验，须为 frozen 或 release.ready",
                       {"status": r.status})

    # 独立性：复验人不得是产出者，也不得是产出者的直属上级或下级。
    assert_verification_independence(session, r, principal.actor_id)

    record = record_verification(session, r, zip_sha256=zip_sha256,
                                 target_environment=target_environment,
                                 results=results, recorded_by=principal.actor_id)
    persist_verification(release_id, record)

    if record.verified:
        transition_release(r, "release.ready", "强制验收项全部通过")
    else:
        transition_release(r, "draft", "强制验收项未通过，退回重做")
    session.flush()

    criterion_results = [
        {"criterion_id": x.get("criterion_id"),
         "status": x.get("status"),
         "expected": x.get("expected"),
         "actual": x.get("actual")}
        for x in results if isinstance(x, dict)]
    append_event(session, project_id=r.project_id,
                 type="release.verification_recorded",
                 actor_id=principal.actor_id,
                 payload={"release_id": release_id,
                          "zip_sha256": zip_sha256,
                          "target_environment": target_environment,
                          "passed": record.verified})
    if record.verified:
        append_event(session, project_id=r.project_id, type="release.ready",
                     actor_id=principal.actor_id,
                     payload={"release_id": release_id,
                              "zip_sha256": zip_sha256,
                              "criterion_results": criterion_results})
    record_audit(session, project_id=r.project_id, actor_id=principal.actor_id,
                 action="release.verify", subject_type="release",
                 subject_id=release_id,
                 detail={"verified": record.verified,
                         "failed_criterion_ids": record.failed_criterion_ids,
                         "target_environment": target_environment})
    return {"release_id": release_id, "verified": record.verified,
            "status": r.status,
            "failed_criterion_ids": record.failed_criterion_ids,
            "verified_at": record.verified_at}


@releases_router.post("/releases/{release_id}/signoff")
def post_release_signoff(release_id: str, payload: dict[str, Any],
                         session: Session = Depends(get_db),
                         principal: Principal = Depends(require_ceo)) -> dict:
    """CEO 签收冻结版本。签收须 human 身份且具 CEO 权限。

    decision 取契约枚举 accepted / rejected：
    accepted → 发布进入 signed；rejected → 退回 draft，已冻结内容不改写，
    改动须生成新版本重新验收。
    """
    from packages.shared.releases import sign_release, transition_release
    from packages.shared.retention import close_project_on_signoff

    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)
    check_signoff(principal)

    decision = payload.get("decision")
    if decision not in ("accepted", "rejected"):
        raise ApiError("VALIDATION_FAILED",
                       "decision 只能是 accepted 或 rejected",
                       {"decision": decision})
    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise ApiError("VALIDATION_FAILED", "签收必须提供理由")
    if len(reason) > 2000:
        raise ApiError("VALIDATION_FAILED", "签收理由不得超过 2000 字符",
                       {"length": len(reason)})

    # 签收绑定不可变发布 ID 与冻结的 ZIP 哈希：只允许签收待签收的发布。
    if r.status != "release.ready":
        raise ApiError("CONFLICT", "仅待签收的发布可签收",
                       {"status": r.status})

    required_changes = list(payload.get("required_changes") or [])
    so = sign_release(session, r, decision=decision, reason=reason,
                      required_changes=required_changes,
                      signer_agent_id=principal.actor_id)
    if decision == "accepted":
        transition_release(r, "signed", "CEO 签收通过")
    else:
        transition_release(r, "draft", "CEO 退回修改")
    session.flush()

    if decision == "accepted":
        append_event(session, project_id=r.project_id, type="release.signed_off",
                     actor_id=principal.actor_id,
                     payload={"release_id": release_id,
                              "signoff_id": so.signoff_id,
                              "decision": decision, "reason": reason})
    else:
        append_event(session, project_id=r.project_id, type="release.rejected",
                     actor_id=principal.actor_id,
                     payload={"release_id": release_id, "decision": decision,
                              "reason": reason,
                              "required_changes": required_changes})
    record_audit(session, project_id=r.project_id, actor_id=principal.actor_id,
                 action="release.signoff", subject_type="release",
                 subject_id=release_id,
                 detail={"decision": decision, "signoff_id": so.signoff_id,
                         "zip_sha256": r.zip_sha256})
    # 签收即收尾：签收通过 → 项目推进到已签收；退回 → 项目退回联调。
    # 收尾失败不推翻签收结论 —— 结论已经成立，项目状态没跟上另有审计可查。
    closeout = close_project_on_signoff(session, r, decision,
                                        actor_id=principal.actor_id)
    if not closeout.get("ok"):
        record_audit(session, project_id=r.project_id, actor_id=principal.actor_id,
                     action="project.signoff_closeout_failed",
                     subject_type="project", subject_id=r.project_id,
                     detail={"release_id": release_id,
                             "reason": closeout.get("reason", "")})
    return {"release_id": release_id, "signoff_id": so.signoff_id,
            "status": "signed" if decision == "accepted" else "rejected",
            "signed_at": iso(so.signed_at)}
