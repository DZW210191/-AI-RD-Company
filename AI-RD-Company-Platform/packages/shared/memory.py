# -*- coding: utf-8 -*-
"""记忆条目：写入准入、召回、纠错、失效。

对齐 10 文档。三条硬门槛：来源可核验、无冲突未处理、敏感性已分级。
记忆不作为事实来源，只能引用带 source_refs 的条目。
"""
from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import MemoryEntry, MemorySource
from packages.shared.core import iso, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event, resolve_event_project
from packages.shared.permissions import require_known_agent

# 记忆分层：L0 工作上下文不落库；L1 事件派生；L2 条目；L3 共享知识库
# 取值依 06 契约。10 文档以 private/department/project 描述可见范围基础，
# 该语义由 access_level 承载，两者不混用。
SCOPES = ("L1", "L2", "L3")

# 分层与可见范围的允许矩阵（10 文档第三章「可见性合法」门槛）
VISIBILITY_MATRIX = {
    "L1": {"private"},
    "L2": {"private", "team"},
    "L3": {"team", "org"},
}

# 条目类型
KINDS = ("fact", "procedure", "decision", "observation", "reference")

# 状态机
ENTRY_STATUSES = ("active", "superseded", "expired", "retracted")

# 可见范围
ACCESS_LEVELS = ("private", "team", "org")

# 敏感度即数据分级
SENSITIVITIES = ("public", "internal", "confidential", "restricted")

# 来源质量权重（10 文档第四章）
SOURCE_QUALITY = {
    "run": 1.0, "artifact": 0.9, "citation": 0.8, "event": 0.7,
    "human": 1.0, "derived": 0.3,
}

# 召回打分权重，随需求版本冻结；未登记项取 0。
RECALL_WEIGHTS = {
    "w_sem": 0.40, "w_key": 0.25, "w_recency": 0.15,
    "w_source": 0.10, "w_confirm": 0.10,
}

DEFAULT_HALF_LIFE_DAYS = 30.0


def get_entry(session: Session, entry_id: str) -> MemoryEntry:
    e = session.get(MemoryEntry, entry_id)
    if e is None:
        raise ApiError("NOT_FOUND", "记忆条目不存在: " + entry_id)
    return e


def write_entry(session: Session, *, agent_id: str, actor_id: str,
                kind: str, content_ref: str, source_refs: list[dict],
                scope: str, sensitivity: str, access_level: str,
                project_id: str | None = None,
                kind_detail: str | None = None,
                expires_at: datetime.datetime | None = None,
                validity: dict | None = None) -> MemoryEntry:
    """写入记忆条目。三条硬门槛任一不满足即拒绝。"""
    if kind not in KINDS:
        raise ApiError("VALIDATION_FAILED", "未知记忆类型: " + str(kind),
                       {"allowed": list(KINDS)})
    if scope not in SCOPES:
        raise ApiError("VALIDATION_FAILED", "未知记忆分层: " + str(scope),
                       {"allowed": list(SCOPES)})
    if access_level not in ACCESS_LEVELS:
        raise ApiError("VALIDATION_FAILED", "未知访问级别: " + str(access_level),
                       {"allowed": list(ACCESS_LEVELS)})
    if access_level not in VISIBILITY_MATRIX[scope]:
        raise ApiError("MEMORY_SCOPE_DENIED",
                       "分层 %s 不允许访问级别 %s" % (scope, access_level),
                       {"scope": scope, "access_level": access_level,
                        "allowed": sorted(VISIBILITY_MATRIX[scope])})
    if sensitivity not in SENSITIVITIES:
        raise ApiError("VALIDATION_FAILED", "未知敏感度: " + str(sensitivity),
                       {"allowed": list(SENSITIVITIES)})
    if not (content_ref or "").strip():
        raise ApiError("VALIDATION_FAILED", "content_ref 不得为空")

    # 门槛一：来源可核验。记忆不作为事实来源，必须带来源。
    if not source_refs:
        raise ApiError("MEMORY_SOURCE_REQUIRED",
                       "记忆条目必须携带至少一个可核验来源",
                       {"agent_id": agent_id})
    for s in source_refs:
        if not isinstance(s, dict) or not (s.get("ref") or "").strip():
            raise ApiError("MEMORY_SOURCE_REQUIRED",
                           "来源条目须含 ref 字段", {"source": s})

    # 门槛三：敏感性已分级（上面的枚举校验即保证）。
    # 门槛二：无冲突未处理。存在未解决的冲突时不写入。
    conflicts = session.execute(
        select(MemoryEntry).where(
            MemoryEntry.agent_id == agent_id,
            MemoryEntry.status == "active",
            MemoryEntry.conflict_with.is_not(None))
    ).scalars().all()
    for c in conflicts:
        refs = c.conflict_with or []
        if isinstance(refs, str):
            refs = [refs]
        if content_ref in refs or c.content_ref == content_ref:
            raise ApiError("MEMORY_CONFLICT", "存在未处理的记忆冲突",
                           {"entry_id": c.entry_id, "conflict_with": refs})

    # memory_entry.agent_id 外键指向 agent 表。不在册的主体写进去
    # 就是 FOREIGN KEY constraint failed —— 记忆写入变 500。
    require_known_agent(session, agent_id, field="agent_id")
    entry = MemoryEntry(
        entry_id=new_id("mem_"), agent_id=agent_id, scope=scope, kind=kind,
        content_ref=content_ref, content_digest=_digest(content_ref),
        status="active", revision=1, supersedes=None,
        valid_from=now(), valid_until=expires_at,
        access_level=access_level, sensitivity=sensitivity,
        embedding_ref=None, conflict_with=[],
        created_at=now(), updated_at=now())
    entry.kind_detail = kind_detail
    entry.project_id = project_id
    entry.validity = validity or {}
    session.add(entry)
    session.flush()

    for s in source_refs:
        session.add(MemorySource(
            memory_source_id=new_id("msrc_"), entry_id=entry.entry_id,
            source_ref=s["ref"], source_type=s.get("type") or "external",
            digest=_digest(s["ref"]), created_at=now()))
    session.flush()

    append_event(session, project_id=resolve_event_project(session, project_id),
                 type="agent.memory_written", actor_id=actor_id,
                 payload={"entry_id": entry.entry_id, "agent_id": agent_id,
                          "kind": kind, "scope": scope,
                          "source_count": len(source_refs)})
    return entry


def list_entries(session: Session, agent_id: str, scope: str | None = None,
                 project_id: str | None = None) -> list[MemoryEntry]:
    stmt = select(MemoryEntry).where(MemoryEntry.agent_id == agent_id,
                                     MemoryEntry.status == "active")
    if scope:
        stmt = stmt.where(MemoryEntry.scope == scope)
    if project_id:
        stmt = stmt.where(MemoryEntry.project_id == project_id)
    return list(session.execute(stmt.order_by(MemoryEntry.updated_at.desc())).scalars())


def search_entries(session: Session, agent_id: str, q: str, scope: str | None = None,
                   kind: str | None = None, status: str | None = None,
                   project_id: str | None = None,
                   filters: dict | None = None, limit: int = 20
                   ) -> tuple[list[tuple[MemoryEntry, float]], int, bool]:
    """召回。结构化过滤 → 混合打分 → 截断。

    过期与非 active 条目在过滤阶段即排除，不进入打分。
    """
    stmt = select(MemoryEntry).where(MemoryEntry.agent_id == agent_id)
    stmt = stmt.where(MemoryEntry.status.in_(
        [status] if status else ["active"]))
    if scope:
        stmt = stmt.where(MemoryEntry.scope == scope)
    if kind:
        stmt = stmt.where(MemoryEntry.kind == kind)
    if project_id:
        stmt = stmt.where(MemoryEntry.project_id == project_id)
    rows = list(session.execute(stmt).scalars())
    fl = (filters or {})

    now_dt = now()
    candidates = []
    for e in rows:
        if e.valid_until is not None and _aware(e.valid_until) <= now_dt:
            continue
        if fl.get("sensitivity") and e.sensitivity != fl["sensitivity"]:
            continue
        created_after = fl.get("created_after")
        if created_after and _aware(e.created_at) < _aware(created_after):
            continue
        created_before = fl.get("created_before")
        if created_before and _aware(e.created_at) > _aware(created_before):
            continue
        sources = entry_sources(session, e.entry_id)
        if fl.get("source_ref"):
            refs = {s.source_ref for s in sources}
            if fl["source_ref"] not in refs:
                continue
        candidates.append((e, sources))

    keyword = (q or "").strip().lower()
    scored = []
    for e, sources in candidates:
        score = _score(e, sources, keyword, now_dt)
        scored.append((e, score))
    scored.sort(key=lambda p: (-p[1], p[0].updated_at or p[0].created_at))
    total = len(scored)
    truncated = total > limit
    return scored[:limit], total, truncated


def _score(e: MemoryEntry, sources: list[MemorySource], keyword: str,
           now_dt: datetime.datetime) -> float:
    """混合打分。语义项在未启用向量索引时取 0。"""
    w = RECALL_WEIGHTS
    sem = 0.0
    key = 0.0
    if keyword:
        hay = ("%s %s %s" % (e.content_ref or "", e.kind_detail or "",
                             e.kind or "")).lower()
        terms = set(keyword.split())
        hit = sum(1 for t in terms if t in hay)
        key = hit / len(terms) if terms else 0.0
    age_days = max(0.0, (now_dt - _aware(e.updated_at or e.created_at)).total_seconds()
                   / 86400.0)
    recency = 0.5 ** (age_days / DEFAULT_HALF_LIFE_DAYS)
    src_q = 0.0
    for s in sources:
        src_q = max(src_q, SOURCE_QUALITY.get(s.source_type, 0.3))
    confirm = 1.0 if any(s.source_type == "human" for s in sources) else 0.0
    return (w["w_sem"] * sem + w["w_key"] * key + w["w_recency"] * recency
            + w["w_source"] * src_q + w["w_confirm"] * confirm)


def correct_entry(session: Session, entry_id: str, *, actor_id: str,
                  content_ref: str, source_refs: list[dict], reason: str,
                  project_id: str | None = None
                  ) -> tuple[MemoryEntry, MemoryEntry]:
    """人工纠正。原条目置为 superseded，新条目通过 supersedes 指向原条目。"""
    old = get_entry(session, entry_id)
    if old.status == "retracted":
        raise ApiError("CONFLICT", "已撤回条目不可纠正",
                       {"entry_id": entry_id, "status": old.status})
    if not source_refs:
        raise ApiError("MEMORY_SOURCE_REQUIRED", "纠正必须携带可核验来源",
                       {"entry_id": entry_id})
    for s in source_refs:
        if not isinstance(s, dict) or not (s.get("ref") or "").strip():
            raise ApiError("MEMORY_SOURCE_REQUIRED",
                           "来源条目须含 ref 字段", {"source": s})
    if not (reason or "").strip():
        raise ApiError("VALIDATION_FAILED", "纠正必须提供理由")

    new = MemoryEntry(
        entry_id=new_id("mem_"), agent_id=old.agent_id, scope=old.scope,
        kind=old.kind, content_ref=content_ref,
        content_digest=_digest(content_ref), status="active",
        revision=old.revision + 1, supersedes=old.entry_id,
        valid_from=now(), valid_until=old.valid_until,
        access_level=old.access_level, sensitivity=old.sensitivity,
        embedding_ref=None, conflict_with=[],
        created_at=now(), updated_at=now())
    new.kind_detail = old.kind_detail
    new.project_id = old.project_id
    new.validity = dict(old.validity or {})
    session.add(new)
    session.flush()

    for s in source_refs:
        session.add(MemorySource(
            memory_source_id=new_id("msrc_"), entry_id=new.entry_id,
            source_ref=s["ref"], source_type=s.get("type") or "human",
            digest=_digest(s["ref"]), created_at=now()))
    session.flush()

    old.status = "superseded"
    old.revision += 1
    old.updated_at = now()
    session.flush()

    append_event(session, project_id=resolve_event_project(session, project_id, old.project_id),
                 type="agent.memory_corrected", actor_id=actor_id,
                 payload={"entry_id": new.entry_id,
                          "superseded_entry_id": old.entry_id,
                          "reason": reason})
    return new, old


def retract_entry(session: Session, entry_id: str, *, actor_id: str, reason: str,
                  project_id: str | None = None) -> MemoryEntry:
    """撤回。条目置为 retracted，不可再作为依据引用。"""
    e = get_entry(session, entry_id)
    if not (reason or "").strip():
        raise ApiError("VALIDATION_FAILED", "撤回必须提供理由")
    if e.status == "retracted":
        return e
    e.status = "retracted"
    e.revision += 1
    e.updated_at = now()
    session.flush()
    append_event(session, project_id=resolve_event_project(session, project_id, e.project_id),
                 type="agent.memory_retracted", actor_id=actor_id,
                 payload={"entry_id": entry_id, "reason": reason})
    return e


def entry_sources(session: Session, entry_id: str) -> list[MemorySource]:
    return list(session.execute(
        select(MemorySource).where(MemorySource.entry_id == entry_id)
    ).scalars())


def superseded_by(session: Session, entry_id: str) -> str | None:
    e = session.execute(
        select(MemoryEntry).where(MemoryEntry.supersedes == entry_id)
        .order_by(MemoryEntry.created_at.desc()).limit(1)).scalar_one_or_none()
    return e.entry_id if e is not None else None


def expire_due(session: Session) -> list[str]:
    """到期条目转 expired。返回被处理的条目 id。"""
    rows = session.execute(
        select(MemoryEntry).where(MemoryEntry.status == "active",
                                  MemoryEntry.valid_until.is_not(None))
    ).scalars().all()
    now_dt = now()
    touched: list[str] = []
    for e in rows:
        if e.valid_until is not None and _aware(e.valid_until) <= now_dt:
            e.status = "expired"
            e.revision += 1
            e.updated_at = now_dt
            touched.append(e.entry_id)
    if touched:
        session.flush()
    return touched


def _digest(text: str) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _aware(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt
