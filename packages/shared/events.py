# -*- coding: utf-8 -*-
"""事件流：追加式 seq 分配、事件落库、发件箱。

事件是平台的唯一事实时序来源。投影状态与事件在同一事务内写入，
订阅方按 (project_id, seq) 增量拉取。
"""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import Event, Outbox
from packages.shared.core import new_event_id, new_id, now


def next_seq(session: Session, project_id: str) -> int:
    """为项目分配下一个事件序号。并发下由唯一约束兜底重试。"""
    current = session.execute(
        select(func.max(Event.seq)).where(Event.project_id == project_id)
    ).scalar()
    return int(current or 0) + 1


def append_event(session: Session, *, project_id: str, type: str, actor_id: str,
                 payload: dict[str, Any], correlation_id: str | None = None,
                 company_id: str = "org_1") -> Event:
    """追加一条事件并登记发件箱。

    调用方负责在同一事务内提交。序号冲突时抛出 IntegrityError 由上层重试。
    """
    seq = next_seq(session, project_id)
    event = Event(
        event_id=new_event_id(),
        project_id=project_id,
        seq=seq,
        type=type,
        payload=payload,
        actor_id=actor_id,
        company_id=company_id,
        correlation_id=correlation_id,
        created_at=now(),
    )
    session.add(event)
    session.flush()

    session.add(Outbox(
        outbox_id=new_id("obx_"),
        event_id=event.event_id,
        status="pending",
        attempts=0,
        available_at=now(),
        created_at=now(),
    ))
    return event


def read_events(session: Session, project_id: str, after_seq: int = 0,
                limit: int = 200, types: Iterable[str] | None = None) -> list[Event]:
    """按序读取项目事件。"""
    stmt = select(Event).where(Event.project_id == project_id, Event.seq > after_seq)
    if types:
        stmt = stmt.where(Event.type.in_(list(types)))
    stmt = stmt.order_by(Event.seq).limit(limit)
    return list(session.execute(stmt).scalars())


def current_cursor(session: Session, project_id: str) -> int:
    return int(session.execute(
        select(func.max(Event.seq)).where(Event.project_id == project_id)
    ).scalar() or 0)


def event_type_exists(event_type: str) -> bool:
    """事件类型必须在 06 事件目录中登记。"""
    from packages.contracts.generated.contracts import EVENT_SPECS

    return any(e.type == event_type for e in EVENT_SPECS)


def event_payload_fields(event_type: str) -> tuple[str, ...]:
    from packages.contracts.generated.contracts import EVENT_SPECS

    for e in EVENT_SPECS:
        if e.type == event_type:
            return e.payload
    return ()
