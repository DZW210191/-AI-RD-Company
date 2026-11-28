# -*- coding: utf-8 -*-
"""审计留痕。

审计条目只记录「谁在何时对什么做了什么」，不复制业务数据正文。
与事件流分工：事件是业务时序，审计是责任追溯，不可互相替代。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from packages.db.models import AuditEntry
from packages.shared.core import new_id, now


def record_audit(session: Session, *, project_id: str | None, actor_id: str,
                 action: str, subject_type: str, subject_id: str,
                 detail: dict[str, Any] | None = None,
                 correlation_id: str | None = None) -> AuditEntry:
    """写入一条审计条目。审计写入失败不回滚业务事务。"""
    entry = AuditEntry(
        audit_id=new_id("aud_"),
        project_id=project_id,
        actor_id=actor_id,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id,
        detail=detail or {},
        correlation_id=correlation_id,
        created_at=now(),
    )
    session.add(entry)
    session.flush()
    return entry
