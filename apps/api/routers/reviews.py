# -*- coding: utf-8 -*-
"""复核、会议、消息、资料来源。"""
from __future__ import annotations

from typing import Any

from fastapi import Depends

from ._contract import contract_router
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import (
    ActionItem,
    Citation,
    Decision,
    KnowledgeSource,
    Meeting,
    MeetingStatement,
    Message,
    Review,
    Task,
    TaskCriterion,
    Thread,
)
from packages.db.session import get_db
from packages.shared.audit import record_audit
from packages.shared.core import iso, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.permissions import Principal
from packages.shared.state_machine import REVIEW_VERDICTS

from ._deps import (
    decode_cursor,
    encode_cursor,
    require_member,
    require_reviewer,
)

router = contract_router(tags=["复核 会议与知识"])


# ---------- 复核 ----------
@router.post("/tasks/{task_id}/reviews")
def post_reviews(task_id: str, payload: dict[str, Any],
                 session: Session = Depends(get_db),
                 principal: Principal = Depends(require_reviewer)) -> dict:
    """登记复核结论。产出者不得自签，结论枚举限 accepted/rework/blocked。"""
    t = session.get(Task, task_id)
    if t is None:
        raise ApiError("NOT_FOUND", "任务不存在: " + task_id)
    principal.require_project(t.project_id)

    decision = payload.get("decision")
    if decision not in REVIEW_VERDICTS:
        raise ApiError("VALIDATION_FAILED",
                       "decision 只能是 accepted / rework / blocked",
                       {"decision": decision})
    reviewer_id = payload.get("reviewer_id") or principal.actor_id
    if reviewer_id != principal.actor_id:
        raise ApiError("PERMISSION_DENIED",
                       "复核人须与请求主体一致",
                       {"actor_id": principal.actor_id, "reviewer_id": reviewer_id})

    # 独立性：产出者不得自签。
    if t.producer_agent_id and t.producer_agent_id == reviewer_id:
        raise ApiError("REVIEW_SELF_CONFLICT", "复核人不得复核自己提交的产物",
                       {"author_agent_id": t.producer_agent_id,
                        "reviewer_agent_id": reviewer_id})
    # 上下级回避：直属上级不得复核下级产物，且反向亦然。
    from packages.db.models import Agent
    reviewer = session.get(Agent, reviewer_id)
    producer = session.get(Agent, t.producer_agent_id) if t.producer_agent_id else None
    if t.producer_agent_id and reviewer is not None \
            and reviewer.manager_agent_id == t.producer_agent_id:
        raise ApiError("REVIEW_SELF_CONFLICT", "直属上级不得复核下级产物",
                       {"author_agent_id": t.producer_agent_id,
                        "reviewer_agent_id": reviewer_id})
    if t.producer_agent_id and producer is not None \
            and producer.manager_agent_id == reviewer_id:
        raise ApiError("REVIEW_SELF_CONFLICT", "不得复核直属下级的产物",
                       {"author_agent_id": t.producer_agent_id,
                        "reviewer_agent_id": reviewer_id})

    results = payload.get("results") or []
    failed: list[str] = []
    for r in results:
        if not isinstance(r, dict):
            continue
        if r.get("status") not in ("passed", "failed"):
            raise ApiError("VALIDATION_FAILED",
                           "验收项结果状态只能是 passed / failed")
        if r.get("status") == "failed" and r.get("criterion_id"):
            failed.append(r["criterion_id"])

    if decision == "accepted" and failed:
        raise ApiError("VALIDATION_FAILED", "存在未通过验收项，不得结论为 accepted",
                       {"failed_criterion_ids": failed})

    review = Review(
        review_id=new_id("rev_"), task_id=task_id,
        requirement_version_id=payload.get("requirement_version")
        or t.requirement_version_id,
        reviewer_agent_id=reviewer_id, decision=decision, results=results,
        artifact_versions=list(payload.get("artifact_versions") or []),
        next_actions=list(payload.get("next_actions") or []),
        independence_env_digest=None, created_at=now())
    session.add(review)
    session.flush()

    from packages.db.models import TestResult
    for r in results:
        if not isinstance(r, dict) or not r.get("criterion_id"):
            continue
        session.add(TestResult(
            test_result_id=new_id("tr_"), criterion_id=r["criterion_id"],
            review_id=review.review_id, expected=r.get("expected") or "",
            actual=r.get("actual") or "", status=r.get("status"),
            tolerance_applied=r.get("tolerance_applied"),
            evidence_ids=list(r.get("evidence_ids") or []), created_at=now()))
    session.flush()

    task_status = {"accepted": "accepted", "rework": "rework",
                   "blocked": "blocked"}[decision]
    from packages.shared.projects import transition_task
    transition_task(session, task_id=task_id, to_status=task_status,
                    expected_revision=t.revision, actor_id=principal.actor_id,
                    reason="复核结论: " + decision,
                    evidence_refs=[{"review_id": review.review_id}])

    record_audit(session, project_id=t.project_id, actor_id=principal.actor_id,
                 action="review.record", subject_type="review",
                 subject_id=review.review_id,
                 detail={"decision": decision, "failed": failed})
    return {"review_id": review.review_id, "task_id": task_id,
            "decision": decision, "failed_criterion_ids": failed,
            "task_status": task_status, "recorded_at": iso(review.created_at)}


@router.get("/tasks/{task_id}/reviews")
def get_task_reviews(task_id: str, session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    t = session.get(Task, task_id)
    if t is None:
        raise ApiError("NOT_FOUND", "任务不存在: " + task_id)
    principal.require_project(t.project_id)
    rows = list(session.execute(
        select(Review).where(Review.task_id == task_id)
        .order_by(Review.created_at.desc())).scalars())
    return {"items": [_review_item(r) for r in rows]}


def _review_item(r: Review) -> dict:
    return {"review_id": r.review_id, "task_id": r.task_id,
            "reviewer_id": r.reviewer_agent_id, "decision": r.decision,
            "results": list(r.results or []),
            "next_actions": list(r.next_actions or []),
            "artifact_versions": list(r.artifact_versions or []),
            "requirement_version": r.requirement_version_id,
            "created_at": iso(r.created_at)}


@router.get("/reviews/{review_id}")
def get_review(review_id: str, session: Session = Depends(get_db),
                principal: Principal = Depends(require_member)) -> dict:
    r = session.get(Review, review_id)
    if r is None:
        raise ApiError("NOT_FOUND", "复核记录不存在: " + review_id)
    t = session.get(Task, r.task_id)
    if t is not None:
        principal.require_project(t.project_id)
    return _review_item(r)


# ---------- 会话与消息 ----------
@router.get("/threads")
def get_threads(project_id: str | None = None, participant: str | None = None,
                session: Session = Depends(get_db),
                principal: Principal = Depends(require_member)) -> dict:
    stmt = select(Thread)
    if project_id:
        principal.require_project(project_id)
        stmt = stmt.where(Thread.project_id == project_id)
    rows = list(session.execute(
        stmt.order_by(Thread.created_at.desc()).limit(100)).scalars())
    items = []
    for th in rows:
        msgs = session.execute(
            select(Message).where(Message.thread_id == th.thread_id)
            .order_by(Message.created_at.desc()).limit(1)).scalars().all()
        items.append({"thread_id": th.thread_id, "title": th.title,
                      "project_id": th.project_id,
                      "last_message_at": iso(msgs[0].created_at) if msgs else None,
                      "created_at": iso(th.created_at)})
    return {"items": items, "total": len(items)}


@router.post("/threads/{thread_id}/messages")
def post_messages(thread_id: str, payload: dict[str, Any],
                  session: Session = Depends(get_db),
                  principal: Principal = Depends(require_member)) -> dict:
    th = session.get(Thread, thread_id)
    if th is None:
        raise ApiError("NOT_FOUND", "会话不存在: " + thread_id)
    principal.require_project(th.project_id)
    body = (payload.get("body") or "").strip()
    if not body:
        raise ApiError("VALIDATION_FAILED", "body 不得为空")
    recipients = payload.get("recipient_scope") or []
    if not recipients:
        raise ApiError("VALIDATION_FAILED", "recipient_scope 不得为空")
    msg = Message(
        message_id=new_id("msg_"), thread_id=thread_id,
        sender_agent_id=principal.actor_id, body=body,
        recipient_scope=recipients, task_id=payload.get("task_id"),
        attachments=list(payload.get("attachments") or []), created_at=now())
    session.add(msg)
    session.flush()
    version = session.execute(
        select(func.count()).select_from(Message)
        .where(Message.thread_id == thread_id)).scalar() or 1
    return {"message_id": msg.message_id, "thread_id": thread_id,
            "version": int(version), "sent_at": iso(msg.created_at)}


# ---------- 会议 ----------
@router.post("/meetings")
def post_meetings(payload: dict[str, Any], session: Session = Depends(get_db),
                  principal: Principal = Depends(require_member)) -> dict:
    project_id = (payload.get("project_id") or "").strip()
    if not project_id:
        raise ApiError("VALIDATION_FAILED", "缺少 project_id")
    principal.require_project(project_id)
    agenda = payload.get("agenda") or []
    participants = payload.get("participants") or []
    if not agenda:
        raise ApiError("VALIDATION_FAILED", "agenda 不得为空")
    if not participants:
        raise ApiError("VALIDATION_FAILED", "participants 不得为空")
    m = Meeting(
        meeting_id=new_id("mtg_"), project_id=project_id, agenda=agenda,
        participants=participants,
        related_tasks=list(payload.get("related_tasks") or []),
        status="started", round_index=0, created_at=now())
    session.add(m)
    session.flush()
    append_event(session, project_id=project_id, type="meeting.started",
                 actor_id=principal.actor_id,
                 payload={"meeting_id": m.meeting_id, "participants": participants})
    return {"meeting_id": m.meeting_id, "status": m.status, "round_count": 0}


@router.get("/meetings/{meeting_id}")
def get_meeting(meeting_id: str, session: Session = Depends(get_db),
                principal: Principal = Depends(require_member)) -> dict:
    m = session.get(Meeting, meeting_id)
    if m is None:
        raise ApiError("NOT_FOUND", "会议不存在: " + meeting_id)
    principal.require_project(m.project_id)
    statements = list(session.execute(
        select(MeetingStatement).where(MeetingStatement.meeting_id == meeting_id)
        .order_by(MeetingStatement.round_index, MeetingStatement.created_at)
    ).scalars())
    decisions = list(session.execute(
        select(Decision).where(Decision.meeting_id == meeting_id)).scalars())
    actions = list(session.execute(
        select(ActionItem).where(ActionItem.meeting_id == meeting_id)).scalars())
    rounds: dict[int, list[dict]] = {}
    for s in statements:
        rounds.setdefault(s.round_index, []).append(
            {"statement_id": s.statement_id, "speaker_agent_id": s.speaker_agent_id,
             "content": s.content, "created_at": iso(s.created_at)})
    return {"meeting_id": m.meeting_id, "agenda": list(m.agenda or []),
            "participants": list(m.participants or []),
            "rounds": [{"round_index": k, "statements": v}
                       for k, v in sorted(rounds.items())],
            "decisions": [{"decision_id": d.decision_id, "statement": d.statement,
                           "objections": list(d.objections or []),
                           "created_at": iso(d.created_at)} for d in decisions],
            "action_items": [{"action_item_id": a.action_item_id,
                              "description": a.description,
                              "owner_agent_id": a.owner_agent_id,
                              "task_id": a.task_id, "status": a.status,
                              "created_at": iso(a.created_at)} for a in actions]}


@router.post("/meetings/{meeting_id}/action-items/{action_item_id}/confirm")
def post_confirm_action_item(meeting_id: str, action_item_id: str,
                              payload: dict[str, Any], session: Session = Depends(get_db),
                              principal: Principal = Depends(require_member)) -> dict:
    """确认行动项并派发任务。幂等键防重复派发。"""
    m = session.get(Meeting, meeting_id)
    if m is None:
        raise ApiError("NOT_FOUND", "会议不存在: " + meeting_id)
    principal.require_project(m.project_id)
    a = session.get(ActionItem, action_item_id)
    if a is None or a.meeting_id != meeting_id:
        raise ApiError("NOT_FOUND", "行动项不存在: " + action_item_id)
    idem = (payload.get("idempotency_key") or "").strip()
    if not idem:
        raise ApiError("VALIDATION_FAILED", "缺少 idempotency_key")
    existing = session.execute(
        select(ActionItem).where(ActionItem.idempotency_key == idem)).scalars().first()
    if existing is not None and existing.action_item_id != action_item_id:
        raise ApiError("IDEMPOTENCY_KEY_REUSED", "幂等键已被占用",
                       {"idempotency_key": idem})
    if a.task_id:
        return {"action_item_id": action_item_id, "task_id": a.task_id,
                "status": a.status}
    spec = payload.get("task_spec") or {}
    key = (spec.get("key") or "").strip()
    if not key:
        raise ApiError("VALIDATION_FAILED", "task_spec.key 不得为空")
    rv_id = spec.get("requirement_version_id")
    if not rv_id:
        # 行动项派发的任务默认挂到项目当前的需求版本上
        from packages.db.models import RequirementVersion
        rv_id = session.execute(
            select(RequirementVersion.requirement_version_id)
            .where(RequirementVersion.project_id == m.project_id)
            .order_by(RequirementVersion.version_no.desc()).limit(1)
        ).scalar_one_or_none()
    from packages.shared.projects import create_task
    t = create_task(session, project_id=m.project_id, actor_id=principal.actor_id,
                    key=key, title=spec.get("title") or key,
                    requirement_version_id=rv_id,
                    owner_id=a.owner_agent_id,
                    inputs=spec.get("inputs") or [],
                    outputs=spec.get("outputs") or [],
                    depends_on=spec.get("depends_on") or [],
                    criterion_ids=spec.get("criterion_ids") or [],
                    priority=int(spec.get("priority") or 100),
                    required_capabilities=spec.get("required_capabilities") or [],
                    required_tools=spec.get("required_tools") or [],
                    required_data_level=spec.get("required_data_level") or "public")
    a.task_id = t.task_id
    a.status = "confirmed"
    a.idempotency_key = idem
    session.flush()
    append_event(session, project_id=m.project_id,
                 type="meeting.action_item_confirmed",
                 actor_id=principal.actor_id,
                 payload={"meeting_id": meeting_id, "action_item_id": action_item_id,
                          "task_id": t.task_id})
    return {"action_item_id": action_item_id, "task_id": t.task_id,
            "status": a.status}


# ---------- 资料来源 ----------
@router.get("/sources")
def get_sources(q: str, project_id: str | None = None,
                filters: dict | None = None, mode: str | None = None,
                session: Session = Depends(get_db),
                principal: Principal = Depends(require_member)) -> dict:
    if not (q or "").strip():
        raise ApiError("VALIDATION_FAILED", "q 不得为空")
    stmt = select(KnowledgeSource)
    if project_id:
        principal.require_project(project_id)
        stmt = stmt.where(KnowledgeSource.project_id == project_id)
    rows = list(session.execute(stmt.order_by(KnowledgeSource.fetched_at.desc())).scalars())
    keyword = q.strip().lower()
    items = []
    for s in rows:
        if keyword not in (s.title or "").lower() and keyword not in (s.uri or "").lower():
            continue
        items.append({"source_id": s.source_id, "title": s.title,
                      "url": s.uri, "fetched_at": iso(s.fetched_at),
                      "content_hash": s.content_hash,
                      "data_level": s.data_level, "kind": s.kind})
    return {"items": items, "total": len(items)}


@router.get("/sources/{source_id}")
def get_source(source_id: str, session: Session = Depends(get_db),
               principal: Principal = Depends(require_member)) -> dict:
    s = session.get(KnowledgeSource, source_id)
    if s is None:
        raise ApiError("NOT_FOUND", "资料来源不存在: " + source_id)
    if s.project_id:
        principal.require_project(s.project_id)
    cites = list(session.execute(
        select(Citation).where(Citation.source_id == source_id)).scalars())
    return {"source_id": s.source_id, "title": s.title, "authors": [],
            "url": s.uri, "version": s.kind, "fetched_at": iso(s.fetched_at),
            "content_hash": s.content_hash, "data_level": s.data_level,
            "claims": [{"citation_id": c.citation_id, "locator": c.locator,
                        "quote": c.quote} for c in cites],
            "body": None}
