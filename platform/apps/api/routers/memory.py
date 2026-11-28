# -*- coding: utf-8 -*-
"""记忆条目端点：写入、召回、详情、纠正、撤回、共享知识库检索。"""
from __future__ import annotations

import datetime
from typing import Any

from fastapi import Depends, Query, Request

from ._contract import contract_router
from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import KnowledgeSource, MemoryEntry, MemorySource
from packages.db.session import get_db
from packages.shared.audit import record_audit
from packages.shared.core import iso, now
from packages.shared.errors import ApiError
from packages.shared.memory import (
    entry_sources,
    correct_entry,
    get_entry,
    list_entries,
    retract_entry,
    search_entries,
    superseded_by,
    write_entry,
)
from packages.shared.permissions import Principal

from ._deps import (
    assert_self_or_supervisor,
    limit_of,
    parse_filters,
    require_member,
)

router = contract_router(tags=["记忆"])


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


def _entry_item(session: Session, e: MemoryEntry, score: float | None = None) -> dict:
    sources = entry_sources(session, e.entry_id)
    item = {
        "entry_id": e.entry_id, "agent_id": e.agent_id, "kind": e.kind,
        "scope": e.scope, "content_ref": e.content_ref, "status": e.status,
        "revision": e.revision, "access_level": e.access_level,
        "sensitivity": e.sensitivity,
        "validity": dict(e.validity or {}) if e.validity else {},
        "supersedes": e.supersedes,
        "superseded_by": superseded_by(session, e.entry_id),
        "source_refs": [{"ref": s.source_ref, "type": s.source_type,
                         "digest": s.digest} for s in sources],
        "snippet": (e.content_ref or "")[:200],
        "created_at": iso(e.created_at),
        "created_by": e.agent_id,
    }
    if score is not None:
        item["score"] = round(float(score), 4)
    return item


@router.get("/agents/{agent_id}/memory")
def get_agent_memory(agent_id: str, scope: str | None = None,
                     project_id: str | None = None,
                     session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    """该智能体可见的记忆条目。跨主体访问需本人、上级或主管。"""
    assert_self_or_supervisor(principal, agent_id)
    rows = list_entries(session, agent_id, scope=scope, project_id=project_id)
    return {"items": [_entry_item(session, e) for e in rows], "total": len(rows)}


@router.post("/agents/{agent_id}/memory")
def post_agent_memory(agent_id: str, payload: dict[str, Any],
                       session: Session = Depends(get_db),
                       principal: Principal = Depends(require_member)) -> dict:
    """写入记忆条目。三条硬门槛任一不满足即拒绝。"""
    assert_self_or_supervisor(principal, agent_id)
    entry = write_entry(
        session, agent_id=agent_id, actor_id=principal.actor_id,
        kind=payload.get("kind") or "",
        content_ref=payload.get("content_ref") or "",
        source_refs=payload.get("source_refs") or [],
        scope=payload.get("scope") or "",
        sensitivity=payload.get("sensitivity") or "",
        access_level=payload.get("access_level") or "",
        project_id=payload.get("project_id"),
        kind_detail=payload.get("kind_detail"),
        expires_at=_parse_dt(payload.get("expires_at")),
        validity=payload.get("validity") or {})
    record_audit(session, project_id=payload.get("project_id"),
                 actor_id=principal.actor_id, action="memory.write",
                 subject_type="memory_entry", subject_id=entry.entry_id,
                 detail={"kind": entry.kind, "scope": entry.scope})
    return {"entry_id": entry.entry_id, "status": entry.status,
            "revision": entry.revision,
            "embedding_indexed": bool(entry.embedding_ref)}


@router.get("/agents/{agent_id}/memory/search")
def search_agent_memory(agent_id: str, q: str, scope: str | None = None,
                        kind: str | None = None, status: str | None = None,
                        project_id: str | None = None,
                        request: Request = None,
                        limit: int | None = None,
                        session: Session = Depends(get_db),
                        principal: Principal = Depends(require_member)) -> dict:
    """召回记忆条目。结构化过滤 → 混合打分 → 截断。

    filters 含 source_ref、sensitivity、created_after、created_before；
    时间过滤按 ISO 时间串解析。
    """
    assert_self_or_supervisor(principal, agent_id)
    keyword = (q or "").strip()
    if not keyword:
        raise ApiError("VALIDATION_FAILED", "q 不得为空")
    if len(keyword) > 512:
        raise ApiError("VALIDATION_FAILED", "q 长度不得超过 512 字符",
                       {"q_length": len(keyword)})
    lim = limit_of(limit, default=20, maximum=100)
    fl = parse_filters(request) if request is not None else {}
    for key in ("created_after", "created_before"):
        if fl.get(key) is not None:
            fl[key] = _parse_dt(fl[key])
    hits, total, truncated = search_entries(
        session, agent_id, keyword, scope=scope, kind=kind, status=status,
        project_id=project_id, filters=fl, limit=lim)
    return {"items": [_entry_item(session, e, score) for e, score in hits],
            "total": total, "truncated": truncated}


@router.get("/memory/{entry_id}")
def get_memory_entry(entry_id: str, session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    e = get_entry(session, entry_id)
    return _entry_item(session, e)


@router.post("/memory/{entry_id}/correct")
def post_memory_correct(entry_id: str, payload: dict[str, Any],
                         session: Session = Depends(get_db),
                         principal: Principal = Depends(require_member)) -> dict:
    """人工纠正并生成新版本。原条目转 superseded，保留历史。"""
    e = get_entry(session, entry_id)
    assert_self_or_supervisor(principal, e.agent_id)
    new, old = correct_entry(
        session, entry_id, actor_id=principal.actor_id,
        content_ref=payload.get("content_ref") or "",
        source_refs=payload.get("source_refs") or [],
        reason=payload.get("reason") or "")
    record_audit(session, project_id=e.project_id, actor_id=principal.actor_id,
                 action="memory.correct", subject_type="memory_entry",
                 subject_id=new.entry_id,
                 detail={"superseded_entry_id": old.entry_id,
                         "reason": payload.get("reason") or ""})
    return {"entry_id": new.entry_id, "superseded_entry_id": old.entry_id,
            "revision": new.revision, "status": new.status}


@router.post("/memory/{entry_id}/retract")
def post_memory_retract(entry_id: str, payload: dict[str, Any],
                        session: Session = Depends(get_db),
                        principal: Principal = Depends(require_member)) -> dict:
    """撤回并标记失效。撤回为全范围生效。"""
    e = get_entry(session, entry_id)
    assert_self_or_supervisor(principal, e.agent_id)
    e = retract_entry(session, entry_id, actor_id=principal.actor_id,
                      reason=payload.get("reason") or "")
    record_audit(session, project_id=e.project_id, actor_id=principal.actor_id,
                 action="memory.retract", subject_type="memory_entry",
                 subject_id=entry_id, detail={"reason": payload.get("reason") or ""})
    return {"entry_id": entry_id, "status": e.status,
            "retracted_at": iso(e.updated_at)}


@router.get("/knowledge/sources")
def get_knowledge_sources(q: str, project_id: str | None = None,
                           source_ref: str | None = None,
                           request: Request = None,
                           mode: str | None = None,
                           session: Session = Depends(get_db),
                           principal: Principal = Depends(require_member)) -> dict:
    """共享知识库检索。跨项目默认不共享，须显式限定 project_id。

    过滤条件：source_type（web/internal/upload）、data_level、confidence。
    confidence 为条目置信度下界，取 0 至 1。
    """
    keyword = (q or "").strip()
    if not keyword:
        raise ApiError("VALIDATION_FAILED", "q 不得为空")
    if len(keyword) > 512:
        raise ApiError("VALIDATION_FAILED", "q 长度不得超过 512 字符",
                       {"q_length": len(keyword)})
    if mode is None and request is not None:
        mode = request.query_params.get("mode")
    if mode and mode not in ("keyword", "vector", "hybrid"):
        raise ApiError("VALIDATION_FAILED", "mode 只能是 keyword / vector / hybrid",
                       {"mode": mode})
    if mode == "vector":
        raise ApiError("VALIDATION_FAILED", "向量索引未启用，仅支持 keyword 与 hybrid",
                       {"mode": mode})

    stmt = select(KnowledgeSource)
    if project_id:
        principal.require_project(project_id)
        stmt = stmt.where(KnowledgeSource.project_id == project_id)
    else:
        stmt = stmt.where(KnowledgeSource.project_id.is_(None))
    rows = list(session.execute(stmt).scalars())

    fl = parse_filters(request) if request is not None else {}
    for key in ("source_type", "data_level"):
        if fl.get(key) is not None and not isinstance(fl[key], str):
            raise ApiError("VALIDATION_FAILED", "filters.%s 须为字符串" % key,
                           {"filters": fl})
    min_conf = fl.get("confidence")
    if min_conf is not None:
        try:
            min_conf = float(min_conf)
        except (TypeError, ValueError):
            raise ApiError("VALIDATION_FAILED", "filters.confidence 须为数值",
                           {"filters": fl})
        if not 0.0 <= min_conf <= 1.0:
            raise ApiError("VALIDATION_FAILED", "filters.confidence 须在 0 至 1 之间",
                           {"confidence": min_conf})

    claims_by_source = _claims_by_source(session, [s.source_id for s in rows])
    terms = [t for t in keyword.lower().split() if t]
    items = []
    for s in rows:
        if source_ref and s.uri != source_ref and s.storage_ref != source_ref:
            continue
        if fl.get("source_type") and s.kind != fl["source_type"]:
            continue
        if fl.get("data_level") and s.data_level != fl["data_level"]:
            continue
        confidence = float(s.confidence or 0.0)
        if min_conf is not None and confidence < min_conf:
            continue
        hay = " ".join([
            s.title or "", s.uri or "", s.storage_ref or "",
            " ".join(str(a) for a in (s.authors or [])),
            " ".join(str(c) for c in claims_by_source.get(s.source_id, [])),
        ]).lower()
        if terms and not any(t in hay for t in terms):
            continue
        items.append({"entry_id": s.source_id, "claim": s.title,
                      "source_refs": [{"ref": s.uri or s.storage_ref or "",
                                       "type": "source"}],
                      "confidence": round(confidence, 4),
                      "data_level": s.data_level,
                      "updated_at": iso(s.fetched_at or s.created_at)})
    return {"items": items, "total": len(items)}


def _claims_by_source(session: Session, source_ids: list[str]
                      ) -> dict[str, list[str]]:
    """资料 → 其引用主张正文。hybrid 检索用主张正文补齐关键词面。"""
    from packages.db.models import Citation

    out: dict[str, list[str]] = {}
    if not source_ids:
        return out
    for c in session.execute(
            select(Citation).where(Citation.source_id.in_(source_ids))).scalars():
        if c.statement:
            out.setdefault(c.source_id, []).append(c.statement)
    return out
