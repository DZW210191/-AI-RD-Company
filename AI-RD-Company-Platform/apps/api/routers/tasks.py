# -*- coding: utf-8 -*-
"""需求版本、验收项、任务、依赖、状态迁移。"""
from __future__ import annotations

from typing import Any

from fastapi import Depends

from ._contract import contract_router
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import (
    AcceptanceCriterion,
    Approval,
    Event,
    RequirementVersion,
    Task,
    TaskCriterion,
    TaskDependency,
)
from packages.db.session import get_db
from packages.shared.audit import record_audit
from packages.shared.core import iso
from packages.shared.errors import ApiError
from packages.shared.permissions import Principal, require_known_agent
from packages.shared.projects import (
    create_task,
    freeze_requirement,
    get_project,
    get_task,
    transition_task,
)

from ._deps import (
    decode_cursor,
    encode_cursor,
    require_ceo,
    require_member,
    require_pm,
    require_supervisor,
)

router = contract_router(tags=["需求 任务与验收"])


# ---------- 需求版本 ----------
@router.get("/projects/{project_id}/requirements")
def get_requirements(project_id: str, cursor: str | None = None,
                     session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    principal.require_project(project_id)
    offset = int(decode_cursor(cursor).get("offset", 0))
    stmt = select(RequirementVersion).where(RequirementVersion.project_id == project_id)
    total = session.execute(
        select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = list(session.execute(
        stmt.order_by(RequirementVersion.version_no.desc())
        .offset(offset).limit(50)).scalars())
    return {"items": [_rv_item(rv) for rv in rows], "total": int(total),
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(rows)})}}


def _rv_item(rv: RequirementVersion) -> dict:
    return {"requirement_version_id": rv.requirement_version_id,
            "version_no": rv.version_no,
            "base_version": rv.base_version_id,
            "intent_summary": rv.intent_summary,
            "status": rv.status, "frozen_at": iso(rv.frozen_at)}


@router.post("/projects/{project_id}/requirements")
def post_requirements(project_id: str, payload: dict[str, Any],
                      session: Session = Depends(get_db),
                      principal: Principal = Depends(require_pm)) -> dict:
    deliverables = payload.get("deliverables") or []
    criteria = payload.get("acceptance_criteria") or []
    if not deliverables:
        raise ApiError("VALIDATION_FAILED", "deliverables 不得为空")
    if not criteria:
        raise ApiError("VALIDATION_FAILED", "acceptance_criteria 不得为空")
    rv = freeze_requirement(
        session, project_id=project_id, actor_id=principal.actor_id,
        deliverables=deliverables, constraints=payload.get("constraints") or {},
        acceptance_criteria=criteria,
        base_version=payload.get("base_version"),
        intent_summary=payload.get("intent_summary") or "")
    cids = session.execute(
        select(AcceptanceCriterion.criterion_id)
        .where(AcceptanceCriterion.requirement_version_id == rv.requirement_version_id)
    ).scalars().all()
    record_audit(session, project_id=project_id, actor_id=principal.actor_id,
                 action="requirement.freeze", subject_type="requirement_version",
                 subject_id=rv.requirement_version_id,
                 detail={"version_no": rv.version_no, "criteria": len(cids)})
    return {"requirement_version_id": rv.requirement_version_id,
            "version_no": rv.version_no, "frozen_at": iso(rv.frozen_at),
            "criterion_ids": list(cids), "base_version": rv.base_version_id}


@router.get("/requirements/{requirement_version_id}")
def get_requirement(requirement_version_id: str, session: Session = Depends(get_db),
                    principal: Principal = Depends(require_member)) -> dict:
    rv = session.get(RequirementVersion, requirement_version_id)
    if rv is None:
        raise ApiError("NOT_FOUND", "需求版本不存在: " + requirement_version_id)
    principal.require_project(rv.project_id)
    crits = list(session.execute(
        select(AcceptanceCriterion)
        .where(AcceptanceCriterion.requirement_version_id == requirement_version_id)
        .order_by(AcceptanceCriterion.criterion_no)).scalars())
    return {"requirement_version_id": rv.requirement_version_id,
            "version_no": rv.version_no, "base_version": rv.base_version_id,
            "deliverables": list(rv.deliverables or []),
            "constraints": rv.constraints or {},
            "acceptance_criteria": [_criterion_item(c) for c in crits],
            "frozen_at": iso(rv.frozen_at), "revision": 1}


def _criterion_item(c: AcceptanceCriterion) -> dict:
    return {"criterion_id": c.criterion_id, "key": c.description,
            "description": c.description, "expected": c.expected,
            "procedure": c.procedure, "mandatory": c.mandatory,
            "status": c.status, "target_environment": c.target_environment,
            "verification_level": c.verification_level,
            "tolerance_ref": c.tolerance_ref, "revision": c.revision}


@router.get("/requirements/{requirement_version_id}/diff")
def get_requirement_diff(requirement_version_id: str, base_version: str | None = None,
                         session: Session = Depends(get_db),
                         principal: Principal = Depends(require_member)) -> dict:
    rv = session.get(RequirementVersion, requirement_version_id)
    if rv is None:
        raise ApiError("NOT_FOUND", "需求版本不存在: " + requirement_version_id)
    principal.require_project(rv.project_id)
    base_id = base_version or rv.base_version_id
    if not base_id:
        raise ApiError("VALIDATION_FAILED", "该需求版本无基线可比较")
    base = session.get(RequirementVersion, base_id)
    if base is None:
        raise ApiError("NOT_FOUND", "基线版本不存在: " + base_id)

    def _crit_map(version_id: str) -> dict[str, AcceptanceCriterion]:
        rows = session.execute(
            select(AcceptanceCriterion)
            .where(AcceptanceCriterion.requirement_version_id == version_id)
        ).scalars().all()
        return {c.description: c for c in rows}

    cur_map = _crit_map(rv.requirement_version_id)
    base_map = _crit_map(base.requirement_version_id)
    added = [cur_map[k].criterion_id for k in cur_map if k not in base_map]
    removed = [base_map[k].criterion_id for k in base_map if k not in cur_map]
    modified = []
    for k in cur_map:
        if k in base_map:
            a, b = cur_map[k], base_map[k]
            if a.expected != b.expected or a.procedure != b.procedure:
                modified.append({"criterion_id": a.criterion_id,
                                 "before": {"expected": b.expected,
                                            "procedure": b.procedure},
                                 "after": {"expected": a.expected,
                                           "procedure": a.procedure}})
    cur_deliv = list(rv.deliverables or [])
    base_deliv = list(base.deliverables or [])
    changes = []
    for item in cur_deliv:
        if item not in base_deliv:
            changes.append({"change": "added", "item": item})
    for item in base_deliv:
        if item not in cur_deliv:
            changes.append({"change": "removed", "item": item})
    return {"requirement_version_id": rv.requirement_version_id,
            "base_version": base_id, "added_criteria": added,
            "removed_criteria": removed, "modified_criteria": modified,
            "deliverable_changes": changes}


# ---------- 变更审批 ----------
@router.post("/requirements/{requirement_version_id}/approvals")
def post_approvals(requirement_version_id: str, payload: dict[str, Any],
                   session: Session = Depends(get_db),
                   principal: Principal = Depends(require_supervisor)) -> dict:
    rv = session.get(RequirementVersion, requirement_version_id)
    if rv is None:
        raise ApiError("NOT_FOUND", "需求版本不存在: " + requirement_version_id)
    summary = (payload.get("change_summary") or "").strip()
    if not summary:
        raise ApiError("VALIDATION_FAILED", "change_summary 不得为空")
    from packages.db.models import Approval as ApprovalModel
    from packages.shared.core import new_id, now

    a = ApprovalModel(
        approval_id=new_id("apv_"), project_id=rv.project_id,
        target_type="requirement_version", target_id=requirement_version_id,
        change_summary=summary,
        affected_criterion_ids=list(payload.get("affected_criterion_ids") or []),
        status="pending", approver_agent_id=None, decided_at=None, created_at=now())
    session.add(a)
    session.flush()
    return {"approval_id": a.approval_id, "status": a.status,
            "requested_by": principal.actor_id, "created_at": iso(a.created_at)}


@router.get("/requirements/{requirement_version_id}/approvals")
def get_approvals(requirement_version_id: str, session: Session = Depends(get_db),
                  principal: Principal = Depends(require_member)) -> dict:
    rv = session.get(RequirementVersion, requirement_version_id)
    if rv is None:
        raise ApiError("NOT_FOUND", "需求版本不存在: " + requirement_version_id)
    principal.require_project(rv.project_id)
    rows = list(session.execute(
        select(Approval).where(Approval.target_id == requirement_version_id)
        .order_by(Approval.created_at.desc())).scalars())
    return {"items": [{"approval_id": a.approval_id, "status": a.status,
                        "change_summary": a.change_summary,
                        "affected_criterion_ids": list(a.affected_criterion_ids or []),
                        "approver_agent_id": a.approver_agent_id,
                        "decided_at": iso(a.decided_at),
                        "created_at": iso(a.created_at)} for a in rows]}


# ---------- 验收矩阵 ----------
@router.get("/projects/{project_id}/criteria")
def get_criteria(project_id: str, mandatory_only: bool = False,
                 status: str | None = None, session: Session = Depends(get_db),
                 principal: Principal = Depends(require_member)) -> dict:
    principal.require_project(project_id)
    rv_ids = session.execute(
        select(RequirementVersion.requirement_version_id)
        .where(RequirementVersion.project_id == project_id)).scalars().all()
    stmt = select(AcceptanceCriterion).where(
        AcceptanceCriterion.requirement_version_id.in_(rv_ids or [""]))
    if mandatory_only:
        stmt = stmt.where(AcceptanceCriterion.mandatory.is_(True))
    if status:
        stmt = stmt.where(AcceptanceCriterion.status == status)
    rows = list(session.execute(
        stmt.order_by(AcceptanceCriterion.criterion_no)).scalars())
    return {"items": [_criterion_item(c) for c in rows], "total": len(rows)}


@router.get("/projects/{project_id}/criteria/{criterion_id}")
def get_criterion(project_id: str, criterion_id: str,
                   session: Session = Depends(get_db),
                   principal: Principal = Depends(require_member)) -> dict:
    principal.require_project(project_id)
    c = session.get(AcceptanceCriterion, criterion_id)
    if c is None:
        raise ApiError("NOT_FOUND", "验收项不存在: " + criterion_id)
    from packages.db.models import TestResult
    results = list(session.execute(
        select(TestResult).where(TestResult.criterion_id == criterion_id)
        .order_by(TestResult.created_at.desc())).scalars())
    item = _criterion_item(c)
    item["results"] = [{"test_result_id": r.test_result_id,
                         "expected": r.expected, "actual": r.actual,
                         "status": r.status,
                         "tolerance_applied": r.tolerance_applied,
                         "evidence_ids": list(r.evidence_ids or []),
                         "created_at": iso(r.created_at)} for r in results]
    return item


# ---------- 任务 ----------
@router.get("/projects/{project_id}/tasks")
def get_tasks(project_id: str, status: str | None = None,
              owner_id: str | None = None, criterion_ids: str | None = None,
              cursor: str | None = None, session: Session = Depends(get_db),
              principal: Principal = Depends(require_member)) -> dict:
    principal.require_project(project_id)
    offset = int(decode_cursor(cursor).get("offset", 0))
    stmt = select(Task).where(Task.project_id == project_id)
    if status:
        stmt = stmt.where(Task.status == status)
    if owner_id:
        stmt = stmt.where(Task.owner_agent_id == owner_id)
    if criterion_ids:
        wanted = [c.strip() for c in criterion_ids.split(",") if c.strip()]
        matched = session.execute(
            select(TaskCriterion.task_id).where(
                TaskCriterion.criterion_id.in_(wanted or [""]))).scalars().all()
        stmt = stmt.where(Task.task_id.in_(matched or [""]))
    total = session.execute(
        select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = list(session.execute(
        stmt.order_by(Task.priority.desc(), Task.created_at)
        .offset(offset).limit(100)).scalars())
    return {"items": [_task_item(session, t) for t in rows], "total": int(total),
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(rows)})}}


def _task_item(session: Session, t: Task) -> dict:
    deps = session.execute(
        select(TaskDependency).where(TaskDependency.task_id == t.task_id)
    ).scalars().all()
    crits = session.execute(
        select(TaskCriterion.criterion_id).where(TaskCriterion.task_id == t.task_id)
    ).scalars().all()
    return {"task_id": t.task_id, "key": t.key, "title": t.title,
            "status": t.status, "owner_id": t.owner_agent_id,
            "revision": t.revision, "priority": t.priority,
            "depends_on": [d.depends_on_task_id for d in deps],
            "criterion_ids": list(crits)}


@router.post("/projects/{project_id}/tasks")
def post_tasks(project_id: str, payload: dict[str, Any],
               session: Session = Depends(get_db),
               principal: Principal = Depends(require_pm)) -> dict:
    key = (payload.get("key") or "").strip()
    if not key:
        raise ApiError("VALIDATION_FAILED", "key 不得为空")
    title = (payload.get("title") or key).strip()
    t = create_task(
        session, project_id=project_id, actor_id=principal.actor_id, key=key,
        title=title,
        requirement_version_id=payload.get("requirement_version_id"),
        parent_id=payload.get("parent_id"),
        owner_id=payload.get("owner_id"),
        inputs=payload.get("inputs") or [],
        outputs=payload.get("outputs") or [],
        depends_on=payload.get("depends_on") or [],
        criterion_ids=payload.get("criterion_ids") or [],
        priority=int(payload.get("priority") or 100),
        required_capabilities=payload.get("required_capabilities") or [],
        required_tools=payload.get("required_tools") or [],
        required_data_level=payload.get("required_data_level") or "public",
        review_only=bool(payload.get("review_only") or False),
        producer_agent_id=payload.get("producer_agent_id"),
        prefer_role=payload.get("prefer_role"))
    record_audit(session, project_id=project_id, actor_id=principal.actor_id,
                 action="task.create", subject_type="task", subject_id=t.task_id,
                 detail={"key": key})
    return {"task_id": t.task_id, "status": t.status, "revision": t.revision}


@router.get("/tasks/{task_id}")
def get_task_detail(task_id: str, session: Session = Depends(get_db),
                    principal: Principal = Depends(require_member)) -> dict:
    t = get_task(session, task_id)
    principal.require_project(t.project_id)
    deps = session.execute(
        select(TaskDependency).where(TaskDependency.task_id == task_id)
    ).scalars().all()
    crits = session.execute(
        select(TaskCriterion.criterion_id).where(TaskCriterion.task_id == task_id)
    ).scalars().all()
    return {"task_id": t.task_id, "project_id": t.project_id, "key": t.key,
            "title": t.title, "status": t.status, "owner_id": t.owner_agent_id,
            "priority": t.priority, "inputs": list(t.inputs or []),
            "outputs": list(t.outputs or []),
            "depends_on": [d.depends_on_task_id for d in deps],
            "criterion_ids": list(crits),
            "required_capabilities": list(t.required_capabilities or []),
            "review_only": bool(t.review_only),
            "blocked_reason": t.block_reason, "revision": t.revision}


@router.patch("/tasks/{task_id}")
def patch_task(task_id: str, payload: dict[str, Any],
               session: Session = Depends(get_db),
               principal: Principal = Depends(require_supervisor)) -> dict:
    t = get_task(session, task_id)
    expected = payload.get("expected_revision")
    if expected is None:
        raise ApiError("VALIDATION_FAILED", "缺少 expected_revision")
    if t.revision != int(expected):
        raise ApiError("REVISION_CONFLICT", "任务已被他人修改",
                       {"current_revision": t.revision})
    if payload.get("owner_id") is not None:
        require_known_agent(session, payload["owner_id"], field="owner_id")
        t.owner_agent_id = payload["owner_id"]
    if payload.get("priority") is not None:
        t.priority = int(payload["priority"])
    if payload.get("title"):
        t.title = str(payload["title"]).strip()
    if payload.get("inputs") is not None:
        t.inputs = list(payload["inputs"])
    if payload.get("outputs") is not None:
        t.outputs = list(payload["outputs"])
    t.revision += 1
    from packages.shared.core import now as _now
    t.updated_at = _now()
    session.flush()
    record_audit(session, project_id=t.project_id, actor_id=principal.actor_id,
                 action="task.update", subject_type="task", subject_id=task_id,
                 detail={"fields": sorted(payload.keys())})
    return {"task_id": task_id, "revision": t.revision,
            "owner_id": t.owner_agent_id}


@router.post("/tasks/{task_id}/transitions")
def post_transitions(task_id: str, payload: dict[str, Any],
                     session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    """受控状态变更。权限按目标状态判定：终态与复核相关需复核人权限。"""
    t = get_task(session, task_id)
    principal.require_project(t.project_id)
    to_status = payload.get("to_status")
    if not to_status:
        raise ApiError("VALIDATION_FAILED", "缺少 to_status")
    expected = payload.get("expected_revision")
    if expected is None:
        raise ApiError("VALIDATION_FAILED", "缺少 expected_revision")
    _check_transition_permission(principal, t, to_status)
    result = transition_task(
        session, task_id=task_id, to_status=to_status,
        expected_revision=int(expected), actor_id=principal.actor_id,
        reason=payload.get("reason"),
        evidence_refs=payload.get("evidence_refs"))
    record_audit(session, project_id=t.project_id, actor_id=principal.actor_id,
                 action="task.transition", subject_type="task", subject_id=task_id,
                 detail={"to": to_status, "from": result.status})
    return {"task_id": task_id, "from_status": result.status,
            "to_status": to_status, "revision": result.revision,
            "transition_id": "tr_%s_%d" % (task_id, result.revision)}


def _check_transition_permission(principal: Principal, t: Task, to_status: str) -> None:
    """按状态判定权限。复核结论只能由复核人提交。"""
    from packages.shared.permissions import PERM_REVIEW

    if to_status in ("accepted", "rework"):
        if not (principal.has(PERM_REVIEW) or principal.has("ceo")
                or principal.has("pm")):
            raise ApiError("PERMISSION_DENIED",
                           "复核结论只能由独立复核人或主管提交",
                           {"actor_id": principal.actor_id, "to_status": to_status})
        return
    if to_status == "running":
        if not principal.has("service"):
            raise ApiError("PERMISSION_DENIED", "运行态只能由服务身份推进",
                           {"actor_id": principal.actor_id})
        return
    if t.owner_agent_id and principal.actor_id == t.owner_agent_id:
        return
    if principal.has("ceo") or principal.has("pm") or principal.has("service"):
        return
    raise ApiError("PERMISSION_DENIED", "主体无权推进该任务",
                   {"actor_id": principal.actor_id, "to_status": to_status})


@router.get("/tasks/{task_id}/dependencies")
def get_task_dependencies(task_id: str, session: Session = Depends(get_db),
                          principal: Principal = Depends(require_member)) -> dict:
    t = get_task(session, task_id)
    principal.require_project(t.project_id)
    preds = session.execute(
        select(TaskDependency).where(TaskDependency.task_id == task_id)
    ).scalars().all()
    succs = session.execute(
        select(TaskDependency).where(TaskDependency.depends_on_task_id == task_id)
    ).scalars().all()
    return {"predecessors": [_dep_item(session, d) for d in preds],
            "successors": [_dep_item(session, d) for d in succs]}


def _dep_item(session: Session, d: TaskDependency) -> dict:
    up = session.get(Task, d.depends_on_task_id)
    return {"task_id": d.task_id, "depends_on_task_id": d.depends_on_task_id,
            "kind": d.kind,
            "predecessor_status": up.status if up else None}


@router.get("/tasks/{task_id}/history")
def get_task_history(task_id: str, cursor: str | None = None,
                     session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    """可重放的状态历史。历史只追加不修改，按事件序号升序返回。"""
    t = get_task(session, task_id)
    principal.require_project(t.project_id)
    offset = int(decode_cursor(cursor).get("offset", 0))
    stmt = select(Event).where(
        Event.project_id == t.project_id,
        Event.type.in_(TASK_EVENT_TYPES),
    )
    rows = list(session.execute(
        stmt.order_by(Event.seq)).scalars())
    items = [_history_item(e, task_id) for e in rows
             if (e.payload or {}).get("task_id") == task_id]
    total = len(items)
    page = items[offset:offset + 50]
    return {"items": page, "total": total,
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(page)})}}


# 与任务状态相关的事件类型。任务事件一律在载荷中带 task_id。
TASK_EVENT_TYPES = (
    "task.created",
    "task.transitioned",
    "task.blocked",
    "task.assigned",
    "task.review_requested",
    "task.review_failed",
    "task.accepted",
    "run.started",
    "run.completed",
    "run.failed",
    "run.timeout",
    "run.cancelled",
    "evidence.recorded",
)


def _history_item(e: Event, task_id: str) -> dict:
    p = e.payload or {}
    return {"transition_id": e.event_id,
            "from_status": p.get("from"),
            "to_status": p.get("to"),
            "actor_id": e.actor_id,
            "occurred_at": iso(e.created_at),
            "reason": p.get("reason") or "",
            "revision": p.get("revision")}
