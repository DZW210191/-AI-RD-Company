# -*- coding: utf-8 -*-
"""事件流：追加式 seq 分配、事件落库、发件箱。

事件是平台的唯一事实时序来源。投影状态与事件在同一事务内写入，
订阅方按 (project_id, seq) 增量拉取。
"""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from packages.db.models import Event, Outbox
from packages.shared.core import new_event_id, new_id, now
from packages.shared.errors import ApiError

# 序号冲突的重试上限。两个进程（api / scheduler）同时落事件时，
# 可能读到同一个 max(seq) 而分配到同一个序号。
SEQ_ALLOC_ATTEMPTS = 8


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

    调用方负责在同一事务内提交。

    序号按项目内递增分配。并发落事件时（api 与 scheduler 各写各的）
    两个进程可能读到同一个 max(seq)，分配到同一个序号而撞上
    (project_id, seq) 唯一约束。此时回滚到保存点、重算序号重试 ——
    事件流是平台的事实来源，丢一条事件比多一次重试严重得多。
    """
    last_error: IntegrityError | None = None
    for _ in range(SEQ_ALLOC_ATTEMPTS):
        seq = next_seq(session, project_id)
        try:
            with session.begin_nested():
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
                session.flush()
            return event
        except IntegrityError as exc:
            last_error = exc
            continue
    raise last_error if last_error is not None else RuntimeError("事件序号分配失败")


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


def resolve_event_project(session: Session, *candidates: str | None) -> str:
    """为事件挑选一个真实存在的事件项目。

    事件表的 project_id 非空且带外键，(project_id, seq) 在项目内唯一，
    因此跨项目事件必须挂在一个真实项目下。候选按顺序取第一个真实项目；
    都没有时退回平台保留项目，由其承载跨项目事件。
    """
    from packages.db.models import Project

    for cid in candidates:
        if cid and session.get(Project, cid) is not None:
            return cid

    from packages.shared.projects import ensure_platform_project

    return ensure_platform_project(session).project_id


# 事件类型前缀 → 实体类型。契约 GET /v1/projects/{id}/timeline 的
# entity_type 取 task、run、meeting、memory、release，其余前缀按域命名。
ENTITY_TYPE_BY_PREFIX = {
    "task": "task",
    "run": "run",
    "evidence": "run",
    "artifact": "release",
    "meeting": "meeting",
    "agent.model": "model",
    "agent.memory": "memory",
    "release": "release",
    "scheduler": "task",
}

# 实体标识在事件载荷中的字段名，按优先级排列。
ENTITY_ID_KEYS = (
    "task_id", "run_id", "meeting_id", "release_id", "entry_id",
    "job_id", "requirement_version_id", "direction_id", "agent_id",
    "artifact_version_id", "action_item_id", "tool_id", "lab_id",
)


def event_entity_type(event_type: str) -> str:
    """事件类型 → 实体类型。未登记的前缀取其首段命名。"""
    for prefix, entity in ENTITY_TYPE_BY_PREFIX.items():
        if event_type.startswith(prefix + "."):
            return entity
    return event_type.split(".", 1)[0]


def event_entity_id(event_type: str, payload: dict[str, Any] | None) -> str | None:
    """事件载荷 → 实体标识。取不到时返回 None。"""
    pl = payload or {}
    for key in ENTITY_ID_KEYS:
        val = pl.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def event_summary(event_type: str, payload: dict[str, Any] | None) -> str:
    """事件摘要。优先取载荷中的人读字段，其次退回事件类型。"""
    pl = payload or {}
    for key in ("summary", "title", "statement", "reason", "tool_id",
                "decision", "status", "kind", "action"):
        val = pl.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return event_type

