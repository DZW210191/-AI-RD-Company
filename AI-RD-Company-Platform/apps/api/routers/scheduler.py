# -*- coding: utf-8 -*-
"""调度队列、人工改派、岗位画像、主体列表与摘要、审计查询、发布与签收。"""
from __future__ import annotations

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
    Signoff,
    Task,
    ToolVersion,
)
from packages.db.session import get_db
from packages.shared.audit import record_audit
from packages.shared.core import iso, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.permissions import Principal, check_signoff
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


# ---------- 调度队列 ----------
@router.post("/scheduler/queue")
def post_scheduler_queue(payload: dict[str, Any], session: Session = Depends(get_db),
                         principal: Principal = Depends(require_member)) -> dict:
    """调度队列视图。返回待调度任务与各岗位负载分布。"""
    lim = limit_of(payload.get("limit"), default=50, maximum=200)
    project_id = payload.get("project_id")
    state = payload.get("state")
    reason = payload.get("reason")

    stmt = select(Task).where(Task.status.in_(["draft", "ready", "blocked"]))
    if project_id:
        principal.require_project(project_id)
        stmt = stmt.where(Task.project_id == project_id)
    if state:
        stmt = stmt.where(Task.status == state)
    tasks = list(session.execute(
        stmt.order_by(Task.priority.desc(), Task.created_at).limit(lim)).scalars())
    if reason:
        tasks = [t for t in tasks if (t.block_reason or "") == reason]

    items = []
    for t in tasks:
        last = session.execute(
            select(DispatchDecision).where(DispatchDecision.task_id == t.task_id)
            .order_by(DispatchDecision.created_at.desc()).limit(1)).scalar_one_or_none()
        items.append({"task_id": t.task_id, "project_id": t.project_id,
                      "key": t.key, "title": t.title, "status": t.status,
                      "priority": t.priority, "owner_id": t.owner_agent_id,
                      "block_reason": t.block_reason,
                      "blocked_reason": last.blocked_reason if last else None,
                      "required_capabilities": list(t.required_capabilities or []),
                      "required_tools": list(t.allowed_tools or []),
                      "review_only": bool(t.review_only)})

    load = []
    for c in load_candidates(session):
        load.append({"agent_id": c.agent_id, "role": c.role,
                     "current_load": c.current_load,
                     "max_concurrency": c.max_concurrency,
                     "availability": c.availability,
                     "load_ratio": round(c.load_ratio(), 4)})
    return {"items": items, "load": load, "total": len(items)}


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

    job = Job(
        job_id="job_" + task_id.split("_", 1)[-1][:12],
        task_id=task_id, state="pending", priority=t.priority, attempt=0,
        required_tool_id=(list(t.allowed_tools or []) or [None])[0],
        required_tool_version=None, max_attempts=3, not_before=now(),
        created_at=now(), updated_at=now())
    session.add(job)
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
    """创建发布候选并冻结版本。"""
    from packages.db.models import ReleaseItem
    project_id = (payload.get("project_id") or "").strip()
    if not project_id:
        raise ApiError("VALIDATION_FAILED", "缺少 project_id")
    principal.require_project(project_id)
    requirement_version = (payload.get("requirement_version") or "").strip()
    if not requirement_version:
        raise ApiError("VALIDATION_FAILED", "缺少 requirement_version")
    items = payload.get("items") or []
    if not items:
        raise ApiError("VALIDATION_FAILED", "items 不得为空")
    from packages.shared.state_machine import RELEASE_TRANSITIONS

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
            role=it.get("role") or "output", sha256=it.get("sha256") or "",
            entry_no=i))
    session.flush()
    release.status = "frozen"
    session.flush()
    append_event(session, project_id=project_id,
                 type="release.candidate_created", actor_id=principal.actor_id,
                 payload={"release_id": release.release_id, "item_count": len(items)})
    return {"release_id": release.release_id, "status": release.status,
            "zip_sha256": release.zip_sha256, "item_count": len(items)}


@releases_router.get("/releases/{release_id}")
def get_release(release_id: str, session: Session = Depends(get_db),
                principal: Principal = Depends(require_member)) -> dict:
    from packages.db.models import ReleaseItem
    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)
    items = list(session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release_id)
        .order_by(ReleaseItem.entry_no)).scalars())
    so = session.execute(
        select(Signoff).where(Signoff.release_id == release_id)
        .order_by(Signoff.signed_at.desc()).limit(1)).scalar_one_or_none()
    return {"release_id": r.release_id, "status": r.status,
            "requirement_version": r.requirement_version_id,
            "items": [{"release_item_id": i.release_item_id,
                       "artifact_version_id": i.artifact_version_id,
                       "media_type": i.media_type, "role": i.role,
                       "sha256": i.sha256, "entry_no": i.entry_no}
                      for i in items],
            "zip_sha256": r.zip_sha256, "target_os": r.target_os,
            "verification": None,
            "signoff": {"signoff_id": so.signoff_id, "decision": so.decision,
                        "reason": so.reason, "signed_at": iso(so.signed_at)}
            if so is not None else None}


@releases_router.get("/releases/{release_id}/bundle")
def get_release_bundle(release_id: str, session: Session = Depends(get_db),
                       principal: Principal = Depends(require_member)) -> dict:
    """获取交付包。返回下载凭据与 manifest，manifest 不含自身条目。"""
    import datetime

    from packages.db.models import ArtifactVersion, ReleaseItem, Run
    from packages.shared.core import settings

    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)
    items = list(session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release_id)
        .order_by(ReleaseItem.entry_no)).scalars())
    if not items:
        raise ApiError("NOT_FOUND", "发布无交付项")

    # 复现绑定取自产出该交付项的运行；无运行来源时取工具版本登记值。
    entries = []
    image_digest = ""
    toolchain_lock_sha256 = ""
    rng_algorithm = ""
    thread_count = 0
    float_mode = ""
    for i in items:
        av = session.get(ArtifactVersion, i.artifact_version_id)
        entry = {"entry_no": i.entry_no, "role": i.role,
                 "artifact_version_id": i.artifact_version_id,
                 "media_type": i.media_type, "sha256": i.sha256}
        if av is not None:
            entry["object_key"] = av.object_key
            entry["size_bytes"] = av.size_bytes
            entry["data_level"] = av.data_level
            run = (session.get(Run, av.produced_by_run_id)
                   if av.produced_by_run_id else None)
            if run is not None:
                entry["run_id"] = run.run_id
                entry["tool_id"] = run.tool_id
                entry["tool_version"] = run.tool_version
                entry["rng_algorithm"] = run.rng_algorithm
                entry["seed"] = run.seed
                entry["runtime_digest"] = run.runtime_digest
                image_digest = image_digest or run.runtime_digest
                rng_algorithm = rng_algorithm or run.rng_algorithm
            tv = session.execute(
                select(ToolVersion).where(
                    ToolVersion.tool_id == entry.get("tool_id", ""),
                    ToolVersion.version == entry.get("tool_version", ""))
            ).scalars().first() if entry.get("tool_id") else None
            if tv is not None:
                image_digest = image_digest or tv.image_digest
                toolchain_lock_sha256 = toolchain_lock_sha256 or tv.toolchain_lock_sha256
                rng_algorithm = rng_algorithm or tv.rng_algorithm
                thread_count = thread_count or tv.thread_count
                float_mode = float_mode or tv.float_mode
        entries.append(entry)

    manifest = {
        "release_id": r.release_id,
        "requirement_version_id": r.requirement_version_id,
        "target_os": r.target_os,
        "created_at": iso(r.created_at),
        "entries": entries,
        "image_digest": image_digest,
        "toolchain_lock_sha256": toolchain_lock_sha256,
        "rng_algorithm": rng_algorithm,
        "thread_count": thread_count,
        "float_mode": float_mode,
    }
    expires = now() + datetime.timedelta(seconds=300)
    ticket = sign_ticket({"release_id": release_id,
                          "object_key": "releases/%s/manifest.json" % release_id,
                          "media_type": "application/json",
                          "exp": iso(expires)})
    return {"download_url": "/api/v1/downloads?ticket=" + ticket,
            "zip_sha256": r.zip_sha256,
            "manifest": manifest,
            "expires_at": iso(expires)}


@releases_router.post("/releases/{release_id}/verify")
def post_release_verify(release_id: str, payload: dict[str, Any],
                        session: Session = Depends(get_db),
                        principal: Principal = Depends(require_qa)) -> dict:
    """登记成品包复验结果。"""
    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)
    results = payload.get("results") or []
    failed = [x.get("criterion_id") for x in results
              if isinstance(x, dict) and x.get("status") == "failed"
              and x.get("criterion_id")]
    verified = not failed
    r.status = "release.ready" if verified else "frozen"
    session.flush()
    append_event(session, project_id=r.project_id,
                 type="release.verification_recorded", actor_id=principal.actor_id,
                 payload={"release_id": release_id, "verified": verified,
                          "failed_criterion_ids": failed})
    return {"release_id": release_id, "verified": verified, "status": r.status,
            "failed_criterion_ids": failed, "verified_at": iso(now())}


@releases_router.post("/releases/{release_id}/signoff")
def post_release_signoff(release_id: str, payload: dict[str, Any],
                         session: Session = Depends(get_db),
                         principal: Principal = Depends(require_ceo)) -> dict:
    """CEO 签收冻结版本。签收须 human 身份且具 CEO 权限。"""
    r = session.get(Release, release_id)
    if r is None:
        raise ApiError("NOT_FOUND", "发布不存在: " + release_id)
    principal.require_project(r.project_id)
    check_signoff(principal)
    decision = payload.get("decision")
    if decision not in ("signed", "rejected"):
        raise ApiError("VALIDATION_FAILED", "decision 只能是 signed 或 rejected",
                       {"decision": decision})
    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise ApiError("VALIDATION_FAILED", "签收必须提供理由")
    so = Signoff(release_id=release_id, decision=decision, reason=reason,
                 signer_agent_id=principal.actor_id,
                 required_changes=list(payload.get("required_changes") or []),
                 signed_at=now())
    session.add(so)
    session.flush()
    r.status = "signed" if decision == "signed" else "frozen"
    session.flush()
    append_event(session, project_id=r.project_id,
                 type="release.signed_off" if decision == "signed"
                 else "release.rejected",
                 actor_id=principal.actor_id,
                 payload={"release_id": release_id, "decision": decision,
                          "reason": reason})
    record_audit(session, project_id=r.project_id, actor_id=principal.actor_id,
                 action="release.signoff", subject_type="release",
                 subject_id=release_id, detail={"decision": decision})
    return {"release_id": release_id, "signoff_id": new_id("so_"),
            "status": r.status, "signed_at": iso(so.signed_at)}
