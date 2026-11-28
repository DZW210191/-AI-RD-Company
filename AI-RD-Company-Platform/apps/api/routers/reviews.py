# -*- coding: utf-8 -*-
"""复核、会议、消息、资料来源。"""
from __future__ import annotations

from typing import Any

from fastapi import Depends, Request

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
from packages.shared.permissions import PERM_CEO, PERM_PM, Principal
from packages.shared.state_machine import REVIEW_VERDICTS, idempotency_fingerprint

from ._deps import (
    decode_cursor,
    encode_cursor,
    parse_filters,
    require_member,
    require_reviewer,
)

router = contract_router(tags=["复核 会议与知识"])


def _parse_dt(value: Any):
    """解析可选时间戳。空值返回 None，非空但格式非法抛 422。"""
    import datetime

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
def _thread_item(th: Thread, last_activity_at) -> dict:
    return {"thread_id": th.thread_id, "title": th.title,
            "participants": list(th.participants or []),
            "last_activity_at": iso(last_activity_at) if last_activity_at else None,
            "created_at": iso(th.created_at)}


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
        parts = list(th.participants or [])
        if participant and participant not in parts:
            continue
        last = session.execute(
            select(Message).where(Message.thread_id == th.thread_id)
            .order_by(Message.created_at.desc()).limit(1)).scalars().first()
        items.append(_thread_item(th, last.created_at if last else th.last_activity_at))
    return {"items": items, "total": len(items)}


@router.post("/threads")
def post_threads(payload: dict[str, Any], session: Session = Depends(get_db),
                 principal: Principal = Depends(require_member)) -> dict:
    """创建会话。参与者须具备该项目可见性。"""
    project_id = (payload.get("project_id") or "").strip()
    if not project_id:
        raise ApiError("VALIDATION_FAILED", "缺少 project_id")
    principal.require_project(project_id)
    title = (payload.get("title") or "").strip()
    if not (1 <= len(title) <= 200):
        raise ApiError("VALIDATION_FAILED", "title 长度须为 1 至 200 字符",
                       {"title_length": len(title)})
    participants = payload.get("participants") or []
    if not participants:
        raise ApiError("VALIDATION_FAILED", "participants 不得为空")
    _check_participants(session, project_id, participants)

    th = Thread(
        thread_id=new_id("thr_"), project_id=project_id, title=title,
        participants=list(participants),
        related_task_ids=list(payload.get("related_task_ids") or []),
        last_activity_at=None, created_at=now())
    session.add(th)
    session.flush()
    return {"thread_id": th.thread_id, "title": th.title,
            "participants": list(th.participants or []),
            "created_at": iso(th.created_at)}


def _check_participants(session: Session, project_id: str,
                        participants: list[str]) -> None:
    """参与者须带 actor_id 前缀，且具备该项目可见性。"""
    from packages.db.models import Membership

    for p in participants:
        if not isinstance(p, str) or ":" not in p:
            raise ApiError("VALIDATION_FAILED",
                           "参与者须为带类型前缀的 actor_id: " + str(p),
                           {"participant": p})
    members = {m.agent_id for m in session.execute(
        select(Membership).where(Membership.project_id == project_id)).scalars()}
    for p in participants:
        if p not in members:
            raise ApiError("VALIDATION_FAILED",
                           "参与者不具备该项目可见性: " + p,
                           {"participant": p, "project_id": project_id})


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
    if len(body) > 20000:
        raise ApiError("VALIDATION_FAILED", "body 长度不得超过 20000 字符",
                       {"body_length": len(body)})
    recipients = payload.get("recipient_scope") or []
    if not recipients:
        raise ApiError("VALIDATION_FAILED", "recipient_scope 不得为空")
    for r in recipients:
        if not isinstance(r, str) or not (r.startswith("agent:") or r.startswith("org:")):
            raise ApiError("VALIDATION_FAILED",
                           "recipient_scope 元素须为 agent_id 或 org_id: " + str(r),
                           {"recipient": r})
    msg = Message(
        message_id=new_id("msg_"), thread_id=thread_id,
        sender_agent_id=principal.actor_id, body=body,
        recipient_scope=list(recipients), task_id=payload.get("task_id"),
        attachments=list(payload.get("attachments") or []), created_at=now())
    session.add(msg)
    th.last_activity_at = msg.created_at
    session.flush()
    version = session.execute(
        select(func.count()).select_from(Message)
        .where(Message.thread_id == thread_id)).scalar() or 1
    return {"message_id": msg.message_id, "thread_id": thread_id,
            "version": int(version), "sent_at": iso(msg.created_at)}


# ---------- 会议 ----------
# 会议状态机：scheduled → running → completed；scheduled/running 可 cancelled。
MEETING_STATUSES = ("scheduled", "running", "completed", "cancelled")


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
    for a in agenda:
        if not isinstance(a, dict) or not (a.get("topic") or "").strip():
            raise ApiError("VALIDATION_FAILED",
                           "agenda 元素须含 topic", {"agenda_item": a})
        rt = a.get("related_task_ids")
        if rt is not None and not isinstance(rt, list):
            raise ApiError("VALIDATION_FAILED",
                           "agenda.related_task_ids 须为数组", {"agenda_item": a})
    status = (payload.get("status") or "scheduled").strip()
    if status not in ("scheduled", "running"):
        raise ApiError("VALIDATION_FAILED", "status 只能是 scheduled 或 running",
                       {"status": status})
    _check_participants(session, project_id, participants)
    m = Meeting(
        meeting_id=new_id("mtg_"), project_id=project_id, agenda=agenda,
        participants=participants,
        related_tasks=list(payload.get("related_tasks") or []),
        status=status, round_index=0, round_keys=[], created_at=now())
    session.add(m)
    session.flush()
    append_event(session, project_id=project_id, type="meeting.started",
                 actor_id=principal.actor_id,
                 payload={"meeting_id": m.meeting_id, "agenda": agenda,
                          "participants": participants})
    return {"meeting_id": m.meeting_id, "status": m.status, "round_count": 0}


def _require_meeting_participant(session: Session, m: Meeting,
                                  principal: Principal) -> None:
    """会议参与者或项目主管方可操作会议。"""
    if principal.actor_id in list(m.participants or []):
        return
    if principal.has(PERM_CEO) or principal.has(PERM_PM):
        return
    raise ApiError("PERMISSION_DENIED", "仅会议参与者或主管可执行该操作",
                   {"actor_id": principal.actor_id,
                    "meeting_id": m.meeting_id})


@router.post("/meetings/{meeting_id}/rounds")
def post_meeting_round(meeting_id: str, payload: dict[str, Any],
                       session: Session = Depends(get_db),
                       principal: Principal = Depends(require_member)) -> dict:
    """提交一轮发言、决议与行动项。

    一轮整体提交：发言、决议、行动项在同一事务内写入。
    幂等键保证同一键重复提交只记一轮；同键载荷不同视为幂等键复用冲突。
    """
    m = session.get(Meeting, meeting_id)
    if m is None:
        raise ApiError("NOT_FOUND", "会议不存在: " + meeting_id)
    principal.require_project(m.project_id)
    _require_meeting_participant(session, m, principal)
    if m.status == "cancelled":
        raise ApiError("CONFLICT", "会议已取消，不可再提交轮次",
                       {"meeting_id": meeting_id, "status": m.status})

    idem = (payload.get("idempotency_key") or "").strip()
    if not idem:
        raise ApiError("VALIDATION_FAILED", "缺少 idempotency_key")

    statements = payload.get("statements") or []
    if not statements:
        raise ApiError("VALIDATION_FAILED", "statements 不得为空")
    decisions = payload.get("decisions") or []
    action_items = payload.get("action_items") or []

    fingerprint = idempotency_fingerprint(
        "meeting_round", idem,
        {"statements": statements, "decisions": decisions,
         "action_items": action_items})
    ledger = list(m.round_keys or [])
    for rec in ledger:
        if rec.get("key") != idem:
            continue
        if rec.get("fingerprint") != fingerprint:
            raise ApiError("IDEMPOTENCY_KEY_REUSED", "幂等键已用于不同的轮次内容",
                           {"idempotency_key": idem})
        # 同一键重复提交：返回已记录的轮次，不新增数据。
        ri = int(rec.get("round_index") or 0)
        return {"meeting_id": meeting_id, "round_index": ri,
                "statement_count": int(rec.get("statement_count") or 0),
                "decision_count": int(rec.get("decision_count") or 0),
                "action_item_count": int(rec.get("action_item_count") or 0),
                "status": m.status}

    for s in statements:
        if not isinstance(s, dict) or not (s.get("content") or "").strip():
            raise ApiError("VALIDATION_FAILED",
                           "statements 元素须含 content", {"statement": s})
        if not (s.get("speaker_agent_id") or "").strip():
            raise ApiError("VALIDATION_FAILED",
                           "statements 元素须含 speaker_agent_id", {"statement": s})

    round_index = int(m.round_index or 0) + 1
    created_statements = []
    for s in statements:
        st = MeetingStatement(
            statement_id=new_id("stmt_"), meeting_id=meeting_id,
            round_index=round_index,
            speaker_agent_id=s["speaker_agent_id"],
            content=s["content"], created_at=now())
        session.add(st)
        created_statements.append(st)
    session.flush()

    created_decisions = []
    for d in decisions:
        if not isinstance(d, dict) or not (d.get("statement") or "").strip():
            raise ApiError("VALIDATION_FAILED",
                           "decisions 元素须含 statement", {"decision": d})
        dec = Decision(
            decision_id=new_id("dec_"), meeting_id=meeting_id,
            statement=d["statement"], objections=list(d.get("objections") or []),
            created_at=now())
        session.add(dec)
        created_decisions.append(dec)
    session.flush()

    created_actions = []
    for a in action_items:
        if not isinstance(a, dict) or not (a.get("description") or "").strip():
            raise ApiError("VALIDATION_FAILED",
                           "action_items 元素须含 description", {"action_item": a})
        if not (a.get("owner_agent_id") or "").strip():
            raise ApiError("VALIDATION_FAILED",
                           "action_items 元素须含 owner_agent_id", {"action_item": a})
        ai = ActionItem(
            action_item_id=new_id("ai_"), meeting_id=meeting_id,
            description=a["description"], owner_agent_id=a["owner_agent_id"],
            due_at=_parse_dt(a.get("due_at")), task_id=None,
            idempotency_key=None, status="open", created_at=now())
        session.add(ai)
        created_actions.append(ai)
    session.flush()

    m.round_index = round_index
    if m.status == "scheduled":
        m.status = "running"
    ledger.append({"key": idem, "round_index": round_index,
                   "fingerprint": fingerprint,
                   "statement_count": len(created_statements),
                   "decision_count": len(created_decisions),
                   "action_item_count": len(created_actions)})
    m.round_keys = ledger
    session.flush()

    append_event(session, project_id=m.project_id, type="meeting.round_completed",
                 actor_id=principal.actor_id,
                 payload={"meeting_id": meeting_id, "round_index": round_index,
                          "statements": len(created_statements)})
    for dec in created_decisions:
        append_event(session, project_id=m.project_id,
                     type="meeting.decision_recorded",
                     actor_id=principal.actor_id,
                     payload={"meeting_id": meeting_id,
                              "decision_id": dec.decision_id,
                              "statement": dec.statement,
                              "objections": list(dec.objections or [])})
    return {"meeting_id": meeting_id, "round_index": round_index,
            "statement_count": len(created_statements),
            "decision_count": len(created_decisions),
            "action_item_count": len(created_actions),
            "status": m.status}


@router.post("/meetings/{meeting_id}/cancel")
def post_meeting_cancel(meeting_id: str, payload: dict[str, Any],
                         session: Session = Depends(get_db),
                         principal: Principal = Depends(require_member)) -> dict:
    """取消会议。已产生的发言、决议与行动项保留追溯。"""
    m = session.get(Meeting, meeting_id)
    if m is None:
        raise ApiError("NOT_FOUND", "会议不存在: " + meeting_id)
    principal.require_project(m.project_id)
    _require_meeting_participant(session, m, principal)
    if m.status == "cancelled":
        raise ApiError("CONFLICT", "会议已取消", {"meeting_id": meeting_id})
    reason = (payload.get("reason") or "").strip()
    if not (1 <= len(reason) <= 2000):
        raise ApiError("VALIDATION_FAILED", "reason 长度须为 1 至 2000 字符",
                       {"reason_length": len(reason)})
    cancelled_at = now()
    m.status = "cancelled"
    session.flush()
    append_event(session, project_id=m.project_id, type="meeting.cancelled",
                 actor_id=principal.actor_id,
                 payload={"meeting_id": meeting_id, "reason": reason,
                          "cancelled_by": principal.actor_id})
    return {"meeting_id": meeting_id, "status": m.status,
            "cancelled_at": iso(cancelled_at)}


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
            "status": m.status,
            "rounds": [{"round_index": k, "statements": v}
                       for k, v in sorted(rounds.items())],
            "decisions": [{"decision_id": d.decision_id, "statement": d.statement,
                           "objections": list(d.objections or []),
                           "created_at": iso(d.created_at)} for d in decisions],
            "action_items": [{"action_item_id": a.action_item_id,
                              "description": a.description,
                              "owner_id": a.owner_agent_id,
                              "due_at": iso(a.due_at) if a.due_at else None,
                              "task_id": a.task_id, "status": a.status,
                              "idempotency_key": a.idempotency_key,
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
    _require_meeting_participant(session, m, principal)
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
SOURCE_MODES = ("keyword", "vector", "hybrid")


def _source_item(s: KnowledgeSource) -> dict:
    return {"source_id": s.source_id, "title": s.title,
            "authors": list(s.authors or []),
            "url": s.uri, "version": s.version,
            "fetched_at": iso(s.fetched_at) if s.fetched_at else None,
            "content_hash": s.content_hash,
            "data_level": s.data_level, "kind": s.kind}


@router.get("/sources")
def get_sources(q: str, project_id: str | None = None,
                request: Request = None,
                session: Session = Depends(get_db),
                principal: Principal = Depends(require_member)) -> dict:
    """资料检索。结构化过滤含 source_type、date_from、date_to、data_level。"""
    keyword = (q or "").strip()
    if not keyword:
        raise ApiError("VALIDATION_FAILED", "q 不得为空")
    if len(keyword) > 512:
        raise ApiError("VALIDATION_FAILED", "q 长度不得超过 512 字符")
    mode = request.query_params.get("mode") if request is not None else None
    if mode and mode not in SOURCE_MODES:
        raise ApiError("VALIDATION_FAILED", "mode 只能是 keyword / vector / hybrid",
                       {"mode": mode})
    fl = parse_filters(request) if request is not None else {}
    stmt = select(KnowledgeSource)
    if project_id:
        principal.require_project(project_id)
        stmt = stmt.where(KnowledgeSource.project_id == project_id)
    if fl.get("source_type"):
        stmt = stmt.where(KnowledgeSource.kind == fl["source_type"])
    if fl.get("data_level"):
        stmt = stmt.where(KnowledgeSource.data_level == fl["data_level"])
    date_from = _parse_dt(fl.get("date_from"))
    date_to = _parse_dt(fl.get("date_to"))
    if date_from is not None:
        stmt = stmt.where(KnowledgeSource.fetched_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(KnowledgeSource.fetched_at <= date_to)
    rows = list(session.execute(stmt.order_by(KnowledgeSource.fetched_at.desc())).scalars())
    needle = keyword.lower()
    items = []
    for s in rows:
        haystack = " ".join([s.title or "", s.uri or "", " ".join(s.authors or [])]).lower()
        if needle not in haystack:
            continue
        items.append(_source_item(s))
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
    return {"source_id": s.source_id, "title": s.title,
            "authors": list(s.authors or []),
            "url": s.uri, "version": s.version,
            "fetched_at": iso(s.fetched_at) if s.fetched_at else None,
            "content_hash": s.content_hash, "data_level": s.data_level,
            "claims": [{"claim_id": c.claim_id, "statement": c.statement,
                        "locator": c.locator, "quote": c.quote}
                       for c in cites],
            "body": None}
