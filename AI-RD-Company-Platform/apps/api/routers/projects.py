# -*- coding: utf-8 -*-
"""项目、指令、澄清、快照、事件、时间线、依赖、里程碑、学科登记。"""
from __future__ import annotations

import asyncio
import datetime
import json
from typing import Any

from fastapi import Depends, Header, Query

from ._contract import contract_router
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from packages.db.models import (
    AcceptanceCriterion,
    Clarification,
    Discipline,
    Direction,
    Event,
    Milestone,
    Project,
    ProjectSettings,
    RequirementVersion,
    Task,
    TaskDependency,
)
from packages.db.session import get_db
from packages.shared.audit import record_audit
from packages.shared.core import iso, now
from packages.shared.errors import ApiError
from packages.shared.events import (
    current_cursor,
    event_entity_id,
    event_entity_type,
    event_summary,
    read_events,
)
from packages.shared.permissions import PERM_CEO, Principal
from packages.shared.projects import (
    PLATFORM_PROJECT_ID,
    change_project_status,
    create_project,
    get_project,
    list_projects,
)
from packages.shared.intake import (
    answer_clarification,
    load_instruction,
    submit_instruction,
)

from ._deps import (
    decode_cursor,
    encode_cursor,
    limit_of,
    require_ceo,
    require_member,
)

router = contract_router(tags=["项目与指令"])


def _project_or_404(session: Session, project_id: str) -> Project:
    return get_project(session, project_id)


# ---------- 项目 ----------
@router.post("/projects")
def post_projects(payload: dict[str, Any], session: Session = Depends(get_db),
                  principal: Principal = Depends(require_ceo)) -> dict:
    name = (payload.get("name") or "").strip()
    if not name:
        raise ApiError("VALIDATION_FAILED", "name 不得为空")
    budget = payload.get("budget") or {}
    if not isinstance(budget, dict) or "amount" not in budget:
        raise ApiError("VALIDATION_FAILED", "budget 须含 amount")
    deadline = _parse_dt(payload.get("deadline"))
    p = create_project(session, name=name, domain=payload.get("domain") or "",
                       target_os=payload.get("target_os") or "",
                       budget=budget, created_by=principal.actor_id,
                       deadline=deadline,
                       acceptance=payload.get("acceptance") or [])
    record_audit(session, project_id=p.project_id, actor_id=principal.actor_id,
                 action="project.create", subject_type="project",
                 subject_id=p.project_id, detail={"name": name})
    return {"project_id": p.project_id, "status": p.status, "revision": p.revision,
            "created_at": iso(p.created_at)}


@router.get("/projects")
def get_projects(status: str | None = None, owner_org: str | None = None,
                 cursor: str | None = None, limit: int | None = None,
                 session: Session = Depends(get_db),
                 principal: Principal = Depends(require_member)) -> dict:
    lim = limit_of(limit)
    offset = int(decode_cursor(cursor).get("offset", 0))
    stmt = select(Project).where(Project.project_id != PLATFORM_PROJECT_ID)
    if status:
        stmt = stmt.where(Project.status == status)
    if owner_org:
        stmt = stmt.where(Project.owner_org_id == owner_org)
    total = session.execute(
        select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = list(session.execute(
        stmt.order_by(Project.created_at.desc()).offset(offset).limit(lim)
    ).scalars())
    items = [_project_summary(session, p) for p in rows]
    return {"items": items, "total": int(total),
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(rows)})}}


def _project_summary(session: Session, p: Project) -> dict:
    task_count = session.execute(
        select(func.count()).select_from(Task).where(Task.project_id == p.project_id)
    ).scalar() or 0
    return {"project_id": p.project_id, "name": p.name, "status": p.status,
            "budget_used": p.budget_used, "task_count": int(task_count)}


@router.get("/projects/{project_id}")
def get_project_detail(project_id: str, session: Session = Depends(get_db),
                       principal: Principal = Depends(require_member)) -> dict:
    p = _project_or_404(session, project_id)
    principal.require_project(project_id)
    settings = session.get(ProjectSettings, project_id)
    # 项目级健康指标（成功率等）。项目级口径，不是对人的评价 ——
    # 人员维度的成功率只留在派发打分里，不对外展示。
    from packages.shared.observability import project_metrics

    return {
        "project_id": p.project_id, "name": p.name, "domain": p.domain,
        "status": p.status, "target_os": p.target_os,
        "budget": {"amount": p.budget_amount, "used": p.budget_used},
        "deadline": iso(p.deadline), "revision": p.revision,
        "metrics": project_metrics(session, project_id),
        "settings": {
            "max_concurrency": settings.max_concurrency if settings else None,
            "max_run_seconds": settings.max_run_seconds if settings else None,
            "retention_days": settings.retention_days if settings else None,
            "archive_policy": settings.archive_policy if settings else None,
        },
        "created_at": iso(p.created_at),
    }


@router.patch("/projects/{project_id}")
def patch_project(project_id: str, payload: dict[str, Any],
                  session: Session = Depends(get_db),
                  principal: Principal = Depends(require_ceo)) -> dict:
    p = _project_or_404(session, project_id)
    expected = payload.get("expected_revision")
    if expected is None:
        raise ApiError("VALIDATION_FAILED", "缺少 expected_revision")
    if p.revision != int(expected):
        raise ApiError("REVISION_CONFLICT", "项目已被他人修改",
                       {"current_revision": p.revision})
    if "name" in payload and payload["name"]:
        p.name = str(payload["name"]).strip()
    if "budget" in payload and isinstance(payload["budget"], dict):
        amount = payload["budget"].get("amount")
        if amount is not None:
            p.budget_amount = float(amount)
    if "deadline" in payload:
        p.deadline = _parse_dt(payload["deadline"])
    if "settings" in payload and isinstance(payload["settings"], dict):
        s = session.get(ProjectSettings, project_id)
        if s is None:
            s = ProjectSettings(project_id=project_id, max_concurrency=4,
                                max_run_seconds=1800, retention_days=365,
                                archive_policy="retain", updated_at=now())
            session.add(s)
        for k in ("max_concurrency", "max_run_seconds", "retention_days",
                  "archive_policy"):
            if k in payload["settings"]:
                setattr(s, k, payload["settings"][k])
        s.updated_at = now()
    p.revision += 1
    p.updated_at = now()
    session.flush()
    record_audit(session, project_id=project_id, actor_id=principal.actor_id,
                 action="project.update", subject_type="project",
                 subject_id=project_id, detail={"fields": sorted(payload.keys())})
    return {"project_id": project_id, "revision": p.revision,
            "updated_at": iso(p.updated_at)}


@router.post("/projects/{project_id}/status")
def post_project_status(project_id: str, payload: dict[str, Any],
                        session: Session = Depends(get_db),
                        principal: Principal = Depends(require_ceo)) -> dict:
    """项目状态迁移。契约未单列端点，作为受控变更入口。"""
    to_status = payload.get("to_status")
    if not to_status:
        raise ApiError("VALIDATION_FAILED", "缺少 to_status")
    p = change_project_status(session, project_id, to_status,
                              principal.actor_id,
                              reason=payload.get("reason"),
                              expected_revision=payload.get("expected_revision"))
    return {"project_id": project_id, "status": p.status, "revision": p.revision}


# ---------- CEO 指令 ----------
@router.post("/projects/{project_id}/directions")
def post_directions(project_id: str, payload: dict[str, Any],
                    session: Session = Depends(get_db),
                    principal: Principal = Depends(require_ceo)) -> dict:
    instruction = (payload.get("instruction") or "").strip()
    if not instruction:
        raise ApiError("VALIDATION_FAILED", "instruction 不得为空")
    delivery_format = payload.get("delivery_format") or []
    if not delivery_format:
        raise ApiError("VALIDATION_FAILED", "delivery_format 不得为空")
    d = submit_instruction(
        session, project_id=project_id, instruction=instruction,
        actor_id=principal.actor_id,
        target_os=payload.get("target_os") or "",
        delivery_format=delivery_format,
        budget=payload.get("budget") or {},
        deadline=_parse_dt(payload.get("deadline")),
        attachments=payload.get("attachments") or [])
    pending = session.execute(
        select(func.count()).select_from(Clarification)
        .where(Clarification.direction_id == d.direction_id,
               Clarification.answer.is_(None))
    ).scalar() or 0
    return {"direction_id": d.direction_id, "status": d.status,
            "requirement_version_id": None, "clarification_count": int(pending)}


@router.get("/projects/{project_id}/directions")
def get_directions(project_id: str, cursor: str | None = None,
                   session: Session = Depends(get_db),
                   principal: Principal = Depends(require_member)) -> dict:
    principal.require_project(project_id)
    offset = int(decode_cursor(cursor).get("offset", 0))
    stmt = select(Direction).where(Direction.project_id == project_id)
    total = session.execute(
        select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = list(session.execute(
        stmt.order_by(Direction.created_at.desc()).offset(offset).limit(50)
    ).scalars())
    return {"items": [{"direction_id": d.direction_id, "status": d.status,
                        "instruction_digest": d.instruction_digest,
                        "target_os": d.target_os,
                        "created_at": iso(d.created_at)} for d in rows],
            "total": int(total),
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(rows)})}}


@router.get("/directions/{direction_id}")
def get_direction(direction_id: str, session: Session = Depends(get_db),
                  principal: Principal = Depends(require_member)) -> dict:
    d = session.get(Direction, direction_id)
    if d is None:
        raise ApiError("NOT_FOUND", "指令不存在: " + direction_id)
    principal.require_project(d.project_id)
    clarifications = list(session.execute(
        select(Clarification).where(Clarification.direction_id == direction_id)
    ).scalars())
    rvs = list(session.execute(
        select(RequirementVersion).where(RequirementVersion.project_id == d.project_id)
        .order_by(RequirementVersion.version_no.desc())
    ).scalars())
    rv = rvs[0] if rvs else None
    tasks = list(session.execute(
        select(Task).where(Task.project_id == d.project_id)
    ).scalars())
    criteria = []
    if rv is not None:
        criteria = list(session.execute(
            select(AcceptanceCriterion)
            .where(AcceptanceCriterion.requirement_version_id
                   == rv.requirement_version_id)
            .order_by(AcceptanceCriterion.criterion_no)
        ).scalars())
    return {
        "direction_id": d.direction_id,
        "status": d.status,
        "instruction": load_instruction(session, d),
        "attachments": list(d.attachment_ids or []),
        "intent_summary": {"text": rv.intent_summary} if rv else {},
        "confidence_by_dimension": rv.confidence_by_dimension if rv else {},
        "assumptions": list((rv.assumptions or {}).keys()) if rv else [],
        "clarifications": [_clarification_item(c) for c in clarifications],
        "requirement_version_id": rv.requirement_version_id if rv else None,
        "deliverables": list(rv.deliverables or []) if rv else [],
        "acceptance_criteria": [
            {"criterion_id": c.criterion_id, "key": c.description,
             "description": c.description, "expected": c.expected,
             "procedure": c.procedure, "mandatory": c.mandatory,
             "status": c.status} for c in criteria],
        "tasks": [{"task_id": t.task_id, "key": t.key, "status": t.status}
                  for t in tasks],
    }


def _clarification_item(c: Clarification) -> dict:
    return {"question_id": c.question_id, "dimension": c.dimension,
            "question": c.question, "blocking": c.blocking,
            "answer": c.answer, "answered_by": c.answered_by,
            "answered_at": iso(c.answered_at)}


@router.get("/directions/{direction_id}/clarifications")
def get_clarifications(direction_id: str, session: Session = Depends(get_db),
                       principal: Principal = Depends(require_member)) -> dict:
    d = session.get(Direction, direction_id)
    if d is None:
        raise ApiError("NOT_FOUND", "指令不存在: " + direction_id)
    principal.require_project(d.project_id)
    rows = list(session.execute(
        select(Clarification).where(Clarification.direction_id == direction_id)
    ).scalars())
    pending = [c for c in rows if not c.answer]
    return {"items": [_clarification_item(c) for c in rows],
            "pending_count": len(pending)}


@router.post("/directions/{direction_id}/clarifications/{question_id}/answer")
def post_clarification_answer(direction_id: str, question_id: str,
                              payload: dict[str, Any], session: Session = Depends(get_db),
                              principal: Principal = Depends(require_ceo)) -> dict:
    d = session.get(Direction, direction_id)
    if d is None:
        raise ApiError("NOT_FOUND", "指令不存在: " + direction_id)
    c = session.get(Clarification, question_id)
    if c is None or c.direction_id != direction_id:
        raise ApiError("NOT_FOUND", "澄清问题不存在: " + question_id)
    answer = (payload.get("answer") or "").strip()
    if not answer:
        raise ApiError("VALIDATION_FAILED", "answer 不得为空")
    result = answer_clarification(session, direction_id, question_id, answer,
                                  actor_id=principal.actor_id)
    return {"question_id": question_id, "answered_at": iso(c.answered_at),
            "pending_count": int(result["pending_count"]),
            "direction_status": result["direction_status"],
            "requirement_version_id": None}


# ---------- 快照 ----------
@router.get("/projects/{project_id}/snapshot")
def get_snapshot(project_id: str, include: str | None = None,
                 session: Session = Depends(get_db),
                 principal: Principal = Depends(require_member)) -> dict:
    p = _project_or_404(session, project_id)
    principal.require_project(project_id)
    wants = set((include or "").split(",")) if include else None
    tasks = list(session.execute(
        select(Task).where(Task.project_id == project_id)
        .order_by(Task.priority.desc(), Task.created_at)
    ).scalars())
    task_items = [{"task_id": t.task_id, "key": t.key, "title": t.title,
                   "status": t.status, "owner_id": t.owner_agent_id,
                   "revision": t.revision} for t in tasks]
    blockers = [{"task_id": t.task_id, "reason": t.block_reason or ""}
                for t in tasks if t.status == "blocked"]
    return {
        "project_id": project_id, "status": p.status, "revision": p.revision,
        "tasks": task_items,
        "blockers": blockers if (wants is None or "blockers" in wants) else [],
        "budget": {"amount": p.budget_amount, "used": p.budget_used},
        "event_cursor": str(current_cursor(session, project_id)),
        "server_time": iso(now()),
    }


# ---------- 事件流 ----------

#: 事件流无新事件时的轮询间隔（秒）。
SSE_POLL_SECONDS = 1.0
#: 心跳间隔（秒）。中间层与浏览器的空闲连接超时通常在 30~60s，15s 心跳足够保活。
SSE_KEEPALIVE_SECONDS = 15.0
#: 单条订阅的最长存活时间（秒）。到期后服务端主动收流，客户端按 since_seq 重连，
#: 语义与断线重连一致。这样长连接不会无限期占用服务端资源，也给中间层留出轮转窗口。
SSE_MAX_DURATION_SECONDS = 1800.0


def _event_frame(ev: dict[str, Any]) -> str:
    """把事件信封序列化成 SSE 具名帧。

    帧格式固定为 `id: <seq>\\nevent: <type>\\ndata: <信封>`。
    浏览器 EventSource 只把无类型帧交给 onmessage，具名帧必须按类型注册监听，
    因此 event 段不可省。
    """
    payload = json.dumps(ev, ensure_ascii=False)
    return "id: %d\nevent: %s\ndata: %s\n\n" % (ev["seq"], ev["type"], payload)


def _events_factory(session: Session) -> sessionmaker:
    """从请求级会话推出独立会话工厂。

    长连接不能长期持有请求级 Session：get_db 的事务边界在响应结束时收束，
    而 SSE 的响应要等流结束才返回。每轮轮询改为自开自合的短会话，
    读出的信封已脱离会话，可安全跨轮次使用。

    工厂绑定到请求级会话同一个引擎 —— 测试与验收脚本用依赖覆盖把应用
    指向各自的库，这里跟着走，不依赖全局的 get_session_factory。
    """
    return sessionmaker(bind=session.get_bind(), expire_on_commit=False,
                        future=True)


def _read_events_once(factory: sessionmaker, project_id: str, cursor: int,
                      type_list: list[str] | None) -> list[dict[str, Any]]:
    """读一批事件后立即关闭会话。"""
    with factory() as s:
        rows = read_events(s, project_id, after_seq=cursor, limit=200,
                           types=type_list)
        return [
            {"event_id": ev.event_id, "seq": ev.seq, "type": ev.type,
             "actor_id": ev.actor_id, "payload": ev.payload,
             "created_at": iso(ev.created_at)}
            for ev in rows
        ]


async def _event_stream(factory: sessionmaker, project_id: str, cursor: int,
                        type_list: list[str] | None, *,
                        max_duration_seconds: float | None = None):
    """事件流的生成器：回放存量事件后保持打开，新事件出现即推送。

    一次性返回的流会让 EventSource 立刻收到 EOF 并进入重连循环，
    表现为顶栏长期「连接异常」、事件流抽屉收不到实时事件。

    客户端断开由 StreamingResponse 的任务组处理：断开时整个流被取消，
    生成器随之退出，因此这里不自行探测断开。

    三个时间参数在调用时读取模块常量，测试可据此把流压缩到毫秒级。
    """
    poll_seconds = SSE_POLL_SECONDS
    keepalive_seconds = SSE_KEEPALIVE_SECONDS
    if max_duration_seconds is None:
        max_duration_seconds = SSE_MAX_DURATION_SECONDS
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_duration_seconds
    last_beat = loop.time()
    while True:
        rows = await asyncio.to_thread(
            _read_events_once, factory, project_id, cursor, type_list)
        for ev in rows:
            cursor = ev["seq"]
            yield _event_frame(ev)
        now = loop.time()
        if rows:
            last_beat = now
        elif now - last_beat >= keepalive_seconds:
            last_beat = now
            yield ": keepalive\n\n"
        if now >= deadline:
            return
        if not rows:
            await asyncio.sleep(min(poll_seconds,
                                    max(0.0, deadline - loop.time())))


@router.get("/projects/{project_id}/events")
async def get_events(project_id: str,
                      last_event_id: str | None = Header(default=None,
                                                        alias="Last-Event-ID"),
                      types: str | None = None, since_seq: int = 0,
                      session: Session = Depends(get_db),
                      principal: Principal = Depends(require_member)):
    """SSE 增量事件订阅。游标由 Last-Event-ID 或 since_seq 决定。"""
    principal.require_project(project_id)
    start = since_seq
    if last_event_id:
        try:
            start = max(start, int(last_event_id))
        except ValueError:
            pass
    type_list = [t.strip() for t in (types or "").split(",") if t.strip()] or None

    # 鉴权查询开的事务在此收束。流会存活很久，事务不收束就会一直占着
    # 连接：SQLite 下会阻塞写入端提交，PostgreSQL 下白占一个连接。
    session.commit()

    factory = _events_factory(session)
    return StreamingResponse(
        _event_stream(factory, project_id, start, type_list),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/projects/{project_id}/timeline")
def get_timeline(project_id: str, cursor: str | None = None,
                 entity_type: str | None = None, actor_id: str | None = None,
                 session: Session = Depends(get_db),
                 principal: Principal = Depends(require_member)) -> dict:
    """项目时间线。条目含 occurred_at、entity_type、entity_id、summary、
    actor_id、ref。entity_type 缺省时按事件类型推导。"""
    principal.require_project(project_id)
    offset = int(decode_cursor(cursor).get("offset", 0))
    stmt = select(Event).where(Event.project_id == project_id)
    if actor_id:
        stmt = stmt.where(Event.actor_id == actor_id)
    total = session.execute(
        select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = list(session.execute(
        stmt.order_by(Event.seq.desc()).offset(offset).limit(100)
    ).scalars())
    items = []
    for e in rows:
        etype = event_entity_type(e.type)
        if entity_type and etype != entity_type:
            continue
        items.append({"occurred_at": iso(e.created_at),
                      "entity_type": etype,
                      "entity_id": event_entity_id(e.type, e.payload),
                      "summary": event_summary(e.type, e.payload),
                      "actor_id": e.actor_id,
                      "ref": {"event_id": e.event_id, "seq": e.seq,
                              "type": e.type},
                      "event_id": e.event_id, "seq": e.seq, "type": e.type,
                      "payload": e.payload})
    return {"items": items, "total": int(total),
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(rows)})}}


# ---------- 依赖图 ----------
@router.get("/projects/{project_id}/dependencies")
def get_dependencies(project_id: str, session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    principal.require_project(project_id)
    tasks = list(session.execute(
        select(Task).where(Task.project_id == project_id)).scalars())
    ids = {t.task_id for t in tasks}
    deps = list(session.execute(
        select(TaskDependency).where(TaskDependency.task_id.in_(ids or [""]))
    ).scalars())
    nodes = [{"id": t.task_id, "key": t.key, "status": t.status,
              "owner_id": t.owner_agent_id} for t in tasks]
    edges = [{"from": d.depends_on_task_id, "to": d.task_id, "kind": d.kind}
             for d in deps if d.depends_on_task_id in ids]
    return {"nodes": nodes, "edges": edges}


# ---------- 里程碑 ----------
@router.get("/projects/{project_id}/milestones")
def get_milestones(project_id: str, session: Session = Depends(get_db),
                   principal: Principal = Depends(require_member)) -> dict:
    principal.require_project(project_id)
    rows = list(session.execute(
        select(Milestone).where(Milestone.project_id == project_id)
        .order_by(Milestone.due_at)
    ).scalars())
    return {"items": [{"milestone_id": m.milestone_id, "name": m.name,
                        "due_at": iso(m.due_at),
                        "completion_condition": m.completion_condition,
                        "status": m.status} for m in rows]}


# ---------- 学科登记 ----------
@router.get("/disciplines")
def get_disciplines(status: str | None = None, institute: str | None = None,
                    session: Session = Depends(get_db),
                    principal: Principal = Depends(require_member)) -> dict:
    stmt = select(Discipline)
    if status:
        stmt = stmt.where(Discipline.status == status)
    if institute:
        stmt = stmt.where(Discipline.institute == institute)
    rows = list(session.execute(
        stmt.order_by(Discipline.access_order)).scalars())
    return {"items": [_discipline_item(d) for d in rows], "total": len(rows)}


def _discipline_item(d: Discipline) -> dict:
    return {"code": d.discipline_code, "name": d.name, "institute": d.institute,
            "research_delta": d.research_delta, "access_order": d.access_order,
            "status": d.status, "gap_reason": d.gap_reason,
            "linked_tools": list(d.primary_tools or [])}


@router.get("/disciplines/{code}")
def get_discipline(code: str, session: Session = Depends(get_db),
                   principal: Principal = Depends(require_member)) -> dict:
    d = session.get(Discipline, code)
    if d is None:
        raise ApiError("NOT_FOUND", "学科未登记: " + code)
    return {"code": d.discipline_code, "name": d.name, "institute": d.institute,
            "core_question": "", "research_delta": d.research_delta,
            "deliverables": [], "verification": "", "dependencies": [],
            "gap_reason": d.gap_reason, "linked_tools": list(d.primary_tools or []),
            "status": d.status}


def _parse_dt(value: Any) -> datetime.datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime.datetime):
        return value
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        raise ApiError("VALIDATION_FAILED", "时间戳格式无效: " + text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt
