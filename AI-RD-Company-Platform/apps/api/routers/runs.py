# -*- coding: utf-8 -*-
"""作业领取、运行提交、运行查询、证据、产物、工具与实验室。"""
from __future__ import annotations

import datetime
from typing import Any

from fastapi import Depends, Query

from ._contract import contract_router
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import (
    Artifact,
    ArtifactVersion,
    CapabilityAvailability,
    Evidence,
    Lab,
    LabCapability,
    Run,
    Tool,
    ToolVersion,
)
from packages.db.session import get_db
from packages.shared.audit import record_audit
from packages.shared.core import iso, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event, resolve_event_project
from packages.shared.jobs import (
    cancel_job,
    get_run,
    lease_job,
    list_runs_for_task,
    reclaim_expired,
    renew_lease,
    submit_run,
)
from packages.shared.permissions import Principal

from ._deps import (
    decode_cursor,
    encode_cursor,
    limit_of,
    require_ceo,
    require_member,
    require_qa,
    require_service,
    sign_ticket,
)

router = contract_router(tags=["运行 证据与产物"])


# ---------- 作业租约 ----------
@router.post("/jobs/{job_id}/lease")
def post_lease(job_id: str, payload: dict[str, Any],
               session: Session = Depends(get_db),
               principal: Principal = Depends(require_service)) -> dict:
    worker_id = (payload.get("worker_id") or "").strip()
    if not worker_id:
        raise ApiError("VALIDATION_FAILED", "worker_id 不得为空")
    grant = lease_job(session, job_id, worker_id,
                      lease_seconds=payload.get("lease_seconds"))
    return {"lease_token": grant.lease_token,
            "lease_generation": grant.lease_generation,
            "attempt": grant.attempt,
            "expires_at": iso(grant.expires_at),
            "job_payload": grant.job_payload}


@router.post("/jobs/{job_id}/lease/renew")
def post_lease_renew(job_id: str, payload: dict[str, Any],
                      session: Session = Depends(get_db),
                      principal: Principal = Depends(require_service)) -> dict:
    token = (payload.get("lease_token") or "").strip()
    if not token:
        raise ApiError("VALIDATION_FAILED", "缺少 lease_token")
    return renew_lease(session, job_id, token,
                       lease_seconds=payload.get("lease_seconds"))


@router.post("/jobs/{job_id}/cancel")
def post_job_cancel(job_id: str, payload: dict[str, Any],
                    session: Session = Depends(get_db),
                    principal: Principal = Depends(require_ceo)) -> dict:
    """人工取消或抢占。作废当前租约。"""
    job = cancel_job(session, job_id, principal.actor_id,
                     reason=payload.get("reason") or "")
    record_audit(session, project_id=None, actor_id=principal.actor_id,
                 action="job.cancel", subject_type="job", subject_id=job_id,
                 detail={"reason": payload.get("reason") or ""})
    return {"job_id": job_id, "state": job.state}


@router.post("/jobs/reclaim")
def post_reclaim(payload: dict[str, Any], session: Session = Depends(get_db),
                 principal: Principal = Depends(require_service)) -> dict:
    """超时租约回收。租约到期的作业回队，部分产物标记为不可作证。"""
    reclaimed = reclaim_expired(session, payload.get("job_id"))
    return {"reclaimed": reclaimed, "count": len(reclaimed)}


# ---------- 运行提交 ----------
@router.post("/runs")
def post_runs(payload: dict[str, Any], session: Session = Depends(get_db),
              principal: Principal = Depends(require_service)) -> dict:
    task_id = (payload.get("task_id") or "").strip()
    if not task_id:
        raise ApiError("VALIDATION_FAILED", "缺少 task_id")
    token = (payload.get("lease_token") or "").strip()
    if not token:
        raise ApiError("VALIDATION_FAILED", "缺少 lease_token")
    from packages.db.models import Task
    task = session.get(Task, task_id)
    if task is None:
        raise ApiError("NOT_FOUND", "任务不存在: " + task_id)
    from packages.db.models import Job
    job = session.execute(
        select(Job).where(Job.task_id == task_id)
        .order_by(Job.created_at.desc()).limit(1)).scalar_one_or_none()
    if job is None:
        raise ApiError("NOT_FOUND", "任务无对应作业: " + task_id)
    result = submit_run(
        session, job_id=job.job_id, lease_token=token,
        tool_version=payload.get("tool_version") or "",
        input_digests=payload.get("input_digests") or [],
        exit_code=int(payload.get("exit_code", 1)),
        output_refs=payload.get("output_refs") or [],
        logs_ref=payload.get("logs_ref") or "",
        validation_results=payload.get("validation_results") or [],
        repro_binding=payload.get("repro_binding"),
        failure_reason=payload.get("failure_reason"),
        retryable=payload.get("retryable"))
    record_audit(session, project_id=task.project_id, actor_id=principal.actor_id,
                 action="run.submit", subject_type="run", subject_id=result.run_id,
                 detail={"status": result.status})
    return {"run_id": result.run_id, "status": result.status,
            "evidence_ids": result.evidence_ids,
            "artifact_version_ids": result.artifact_version_ids,
            "tool_cost": result.tool_cost,
            "received_at": iso(result.received_at)}


@router.get("/tasks/{task_id}/runs")
def get_task_runs(task_id: str, cursor: str | None = None,
                  session: Session = Depends(get_db),
                  principal: Principal = Depends(require_member)) -> dict:
    from packages.db.models import Task
    t = session.get(Task, task_id)
    if t is None:
        raise ApiError("NOT_FOUND", "任务不存在: " + task_id)
    principal.require_project(t.project_id)
    offset = int(decode_cursor(cursor).get("offset", 0))
    rows = list_runs_for_task(session, task_id)
    total = len(rows)
    page = rows[offset:offset + 100]
    return {"items": [_run_item(r, session) for r in page], "total": total,
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(page)})}}


def _run_item(r: Run, session: Session) -> dict:
    return {"run_id": r.run_id, "task_id": r.task_id, "attempt": r.attempt,
            "tool_id": r.tool_id, "tool_version": r.tool_version,
            "status": _run_status(r),
            "exit_code": r.exit_code,
            "failure_reason": r.failure_reason,
            "retryable": r.retryable,
            "input_digests": list(r.input_digests or []),
            "output_refs": list(r.output_refs or []),
            "validation_results": list(r.validation_results or []),
            "repro_binding": _repro_binding(r, session),
            "started_at": iso(r.started_at), "ended_at": iso(r.finished_at)}


def _repro_binding(r: Run, session: Session) -> dict:
    """复现绑定六要素。

    随机算法与种子取运行记录本身（实际值优先），镜像 digest、依赖锁哈希、
    线程数与浮点模式取所引用的工具版本记录。缺项即为不可复现，不补默认值。
    """
    binding = {
        "rng_algorithm": r.rng_algorithm or None,
        "seed": r.seed,
        "image_digest": None,
        "toolchain_lock_sha256": None,
        "thread_count": None,
        "float_mode": None,
    }
    if r.tool_version_id:
        tv = session.get(ToolVersion, r.tool_version_id)
        if tv is not None:
            binding["image_digest"] = tv.image_digest
            binding["toolchain_lock_sha256"] = tv.toolchain_lock_sha256
            binding["thread_count"] = tv.thread_count
            binding["float_mode"] = tv.float_mode
    return binding


def _run_status(r: Run) -> str:
    """运行状态。超时与取消由失败原因判定，与 06 契约枚举一致。"""
    if r.finished_at is None:
        return "running"
    if r.failure_reason == "lease_timeout":
        return "timeout"
    if r.failure_reason == "cancelled":
        return "cancelled"
    return "completed" if r.exit_code == 0 else "failed"


@router.get("/runs/{run_id}")
def get_run_detail(run_id: str, session: Session = Depends(get_db),
                   principal: Principal = Depends(require_member)) -> dict:
    r = get_run(session, run_id)
    from packages.db.models import Task
    t = session.get(Task, r.task_id)
    if t is not None:
        principal.require_project(t.project_id)
    return _run_item(r, session)


@router.get("/runs/{run_id}/logs")
def get_run_logs(run_id: str, tail: int = 200, level: str | None = None,
                 session: Session = Depends(get_db),
                 principal: Principal = Depends(require_member)) -> dict:
    r = get_run(session, run_id)
    lines: list[str] = []
    if r.logs_ref:
        import os
        from packages.shared.core import settings
        path = os.path.join(settings.storage_root, r.logs_ref)
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
    truncated = False
    if tail > 0 and len(lines) > tail:
        lines = lines[-tail:]
        truncated = True
    if level:
        lines = [ln for ln in lines if level.upper() in ln.upper()]
    return {"lines": lines, "truncated": truncated}


@router.get("/runs/{run_id}/evidence")
def get_run_evidence(run_id: str, session: Session = Depends(get_db),
                     principal: Principal = Depends(require_member)) -> dict:
    r = get_run(session, run_id)
    rows = list(session.execute(
        select(Evidence).where(Evidence.run_id == run_id)
        .order_by(Evidence.created_at)).scalars())
    valid, partial = [], []
    for e in rows:
        item = {"evidence_id": e.evidence_id, "kind": e.kind, "digest": e.digest,
                "source_ref": e.source_ref,
                "artifact_version_id": e.artifact_version_id,
                "criterion_id": e.criterion_id,
                "registered_at": iso(e.created_at)}
        (partial if e.kind.startswith("partial:") else valid).append(item)
    return {"items": valid, "partial": partial}


# ---------- 工具 ----------
@router.get("/tools")
def get_tools(capability: str | None = None, availability: str | None = None,
              session: Session = Depends(get_db),
              principal: Principal = Depends(require_member)) -> dict:
    stmt = select(Tool)
    if capability:
        stmt = stmt.where(Tool.capability == capability)
    if availability:
        stmt = stmt.where(Tool.availability == availability)
    rows = list(session.execute(stmt.order_by(Tool.tool_id)).scalars())
    return {"items": [_tool_item(session, t) for t in rows], "total": len(rows)}


def _tool_item(session: Session, t: Tool) -> dict:
    tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == t.tool_id)
        .order_by(ToolVersion.created_at.desc()).limit(1)).scalar_one_or_none()
    return {"tool_id": t.tool_id, "name": t.name,
            "version": tv.version if tv else None,
            "capability": t.capability, "layer": t.layer, "owner": t.owner,
            "discipline_code": t.discipline_code, "availability": t.availability,
            "gap_reason": t.gap_reason}


@router.get("/tools/{tool_id}")
def get_tool_detail(tool_id: str, session: Session = Depends(get_db),
                    principal: Principal = Depends(require_member)) -> dict:
    t = session.get(Tool, tool_id)
    if t is None:
        raise ApiError("NOT_FOUND", "工具不存在: " + tool_id)
    return _tool_item(session, t)


@router.get("/tools/{tool_id}/spec")
def get_tool_spec(tool_id: str, session: Session = Depends(get_db),
                  principal: Principal = Depends(require_member)) -> dict:
    """工具规格完整字段，含复现绑定与准入条件。"""
    t = session.get(Tool, tool_id)
    if t is None:
        raise ApiError("NOT_FOUND", "工具不存在: " + tool_id)
    tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == tool_id)
        .order_by(ToolVersion.created_at.desc()).limit(1)).scalar_one_or_none()
    binding = dict(t.reproducibility_binding or {})
    if tv is not None:
        binding.setdefault("rng_algorithm", tv.rng_algorithm)
        binding.setdefault("seed", tv.default_seed)
        binding.setdefault("image_digest", tv.image_digest)
        binding.setdefault("toolchain_lock_sha256", tv.toolchain_lock_sha256)
        binding.setdefault("thread_count", tv.thread_count)
        binding.setdefault("float_mode", tv.float_mode)
    return {"tool_id": t.tool_id, "version": tv.version if tv else None,
            "capability": t.capability, "layer": t.layer, "owner": t.owner,
            "discipline_code": t.discipline_code,
            "input_schema": t.input_schema or {}, "output_schema": t.output_schema or {},
            "artifact_types": list(t.artifact_types or []),
            "resource_limits": t.resource_limits or {},
            "network_policy": t.network_policy,
            "validation_rules": list(t.validation_rules or []),
            "reproducibility_binding": binding,
            "verification": t.verification,
            "availability": t.availability, "gap_reason": t.gap_reason,
            "activation_gate": list(t.activation_gate or [])}


# ---------- 实验室 ----------
@router.get("/labs")
def get_labs(status: str | None = None, discipline_code: str | None = None,
             session: Session = Depends(get_db),
             principal: Principal = Depends(require_member)) -> dict:
    stmt = select(Lab)
    if status:
        stmt = stmt.where(Lab.status == status)
    if discipline_code:
        stmt = stmt.where(Lab.discipline_code == discipline_code)
    rows = list(session.execute(stmt.order_by(Lab.lab_id)).scalars())
    items = []
    for lab in rows:
        caps = session.execute(
            select(LabCapability).where(LabCapability.lab_id == lab.lab_id)
        ).scalars().all()
        items.append({"lab_id": lab.lab_id, "name": lab.name,
                      "discipline_code": lab.discipline_code,
                      "status": lab.status, "gap_reason": lab.gap_reason,
                      "owner": lab.owner_agent_id,
                      "capability": caps[0].core_question if caps else "",
                      "capability_count": len(caps)})
    return {"items": items, "total": len(items)}


@router.get("/labs/{lab_id}")
def get_lab_detail(lab_id: str, session: Session = Depends(get_db),
                    principal: Principal = Depends(require_member)) -> dict:
    lab = session.get(Lab, lab_id)
    if lab is None:
        raise ApiError("NOT_FOUND", "实验室不存在: " + lab_id)
    caps = list(session.execute(
        select(LabCapability).where(LabCapability.lab_id == lab_id)).scalars())
    cap = caps[0] if caps else None
    tools = list(cap.linked_tool_ids or []) if cap else []
    return {"lab_id": lab.lab_id, "discipline_code": lab.discipline_code,
            "capability": cap.core_question if cap else "",
            "input_spec": list(cap.inputs or []) if cap else [],
            "output_spec": list(cap.outputs or []) if cap else [],
            "verification": cap.validation_method if cap else "",
            "availability": cap.availability if cap else lab.status,
            "gap_reason": (cap.gap_reason if cap else lab.gap_reason),
            "owner": lab.owner_agent_id, "tool_ids": tools,
            "linked_tool_entries": [
                {"tool_id": tid, "name": (session.get(Tool, tid).name
                                          if session.get(Tool, tid) else None)}
                for tid in tools]}


@router.get("/labs/{lab_id}/activation")
def get_lab_activation(lab_id: str, session: Session = Depends(get_db),
                       principal: Principal = Depends(require_member)) -> dict:
    lab = session.get(Lab, lab_id)
    if lab is None:
        raise ApiError("NOT_FOUND", "实验室不存在: " + lab_id)
    caps = list(session.execute(
        select(LabCapability).where(LabCapability.lab_id == lab_id)).scalars())
    cap = caps[0] if caps else None
    gate = []
    if cap is not None:
        gate = [{"check": "tool_available", "expected": "available"},
                {"check": "validation_method", "expected": cap.validation_method}]
    avail = session.execute(
        select(CapabilityAvailability)
        .where(CapabilityAvailability.subject_type == "lab",
              CapabilityAvailability.subject_id == lab_id)).scalar_one_or_none()
    latest = None
    if avail is not None:
        latest = {"availability": avail.availability,
                  "verified_at": iso(avail.verified_at),
                  "verified_tool_version": avail.verified_tool_version,
                  "sample_ref": avail.sample_ref}
    return {"lab_id": lab_id, "activation_gate": gate, "latest_verification": latest}


@router.post("/labs/{lab_id}/activation/verify")
def post_lab_activation_verify(lab_id: str, payload: dict[str, Any],
                                session: Session = Depends(get_db),
                                principal: Principal = Depends(require_qa)) -> dict:
    """执行准入验证并更新接入状态。"""
    lab = session.get(Lab, lab_id)
    if lab is None:
        raise ApiError("NOT_FOUND", "实验室不存在: " + lab_id)
    sample_ref = (payload.get("sample_ref") or "").strip()
    if not sample_ref:
        raise ApiError("VALIDATION_FAILED", "sample_ref 不得为空")
    observed = payload.get("observed_values") or {}

    tool_ids: list[str] = []
    caps = list(session.execute(
        select(LabCapability).where(LabCapability.lab_id == lab_id)).scalars())
    for cap in caps:
        tool_ids.extend(list(cap.linked_tool_ids or []))

    gate_results = []
    all_ok = True
    for tid in tool_ids:
        t = session.get(Tool, tid)
        ok = t is not None and t.availability == "available"
        all_ok = all_ok and ok
        gate_results.append({"check": "tool_available", "tool_id": tid,
                             "expected": "available",
                             "observed": t.availability if t else "missing",
                             "passed": ok})
    availability = "available" if all_ok and tool_ids else "pending"
    if not tool_ids:
        availability = "pending"

    lab.status = availability
    if availability == "pending":
        lab.gap_reason = lab.gap_reason or "准入验证未通过"

    # 一致性自检：实验室能力的 availability 必须与其依赖工具的
    # availability 推导一致。不一致时以工具状态为准，并把缺口写入
    # gap_reason（T05）。
    consistency_results = []
    consistent = True
    for cap in caps:
        linked = list(cap.linked_tool_ids or [])
        if not linked:
            derived = "pending"
        else:
            states = []
            for tid in linked:
                t = session.get(Tool, tid)
                states.append(t.availability if t is not None else "missing")
            derived = "available" if all(s == "available" for s in states) else "pending"
        cap.availability = derived
        ok = derived == availability
        consistent = consistent and ok
        consistency_results.append({
            "check": "capability_tool_consistency",
            "capability_id": cap.lab_capability_id,
            "linked_tool_ids": linked,
            "expected": availability,
            "observed": derived,
            "passed": ok,
        })
        if not ok:
            cap.gap_reason = ("实验室能力 %s 的可用性与依赖工具状态不一致，"
                              "以工具状态为准" % cap.lab_capability_id)
    if not consistent:
        lab.gap_reason = "实验室能力可用性与依赖工具状态不一致，已以工具状态为准"
    session.flush()

    avail = session.execute(
        select(CapabilityAvailability)
        .where(CapabilityAvailability.subject_type == "lab",
              CapabilityAvailability.subject_id == lab_id)).scalar_one_or_none()
    if avail is None:
        from packages.shared.core import new_id
        avail = CapabilityAvailability(
            availability_id=new_id("avail_"), subject_type="lab",
            subject_id=lab_id, availability=availability,
            gap_reason=lab.gap_reason or "", verified_at=None,
            verified_tool_version=None, sample_ref=sample_ref, updated_at=now())
        session.add(avail)
    else:
        avail.availability = availability
        avail.sample_ref = sample_ref
        avail.gap_reason = lab.gap_reason or ""
        avail.verified_at = now() if availability == "available" else None
        avail.updated_at = now()
    session.flush()

    record_audit(session, project_id=None, actor_id=principal.actor_id,
                 action="lab.activation_verify", subject_type="lab",
                 subject_id=lab_id, detail={"availability": availability})

    if availability == "available":
        versions = []
        for tid in tool_ids:
            tv = session.execute(
                select(ToolVersion)
                .where(ToolVersion.tool_id == tid)
                .order_by(ToolVersion.created_at.desc()).limit(1)
            ).scalar_one_or_none()
            if tv is not None:
                versions.append(tv.version)
        verified_tool_version = versions[0] if len(versions) == 1 else None
        append_event(session, project_id=resolve_event_project(session, None),
                     type="lab.activation_verified",
                     actor_id=principal.actor_id,
                     payload={"lab_id": lab_id, "sample_ref": sample_ref,
                              "verified_tool_version": verified_tool_version})
    else:
        verified_tool_version = None

    return {"lab_id": lab_id, "availability": availability,
            "gate_results": gate_results + consistency_results,
            "verified_tool_version": verified_tool_version,
            "verified_at": iso(now())}


# ---------- 产物 ----------
@router.get("/artifacts")
def get_artifacts(project_id: str | None = None, type: str | None = None,
                  cursor: str | None = None, session: Session = Depends(get_db),
                  principal: Principal = Depends(require_member)) -> dict:
    offset = int(decode_cursor(cursor).get("offset", 0))
    stmt = select(Artifact)
    if project_id:
        principal.require_project(project_id)
        stmt = stmt.where(Artifact.project_id == project_id)
    if type:
        stmt = stmt.where(Artifact.type == type)
    total = session.execute(
        select(func.count()).select_from(stmt.subquery())).scalar() or 0
    rows = list(session.execute(
        stmt.order_by(Artifact.created_at.desc()).offset(offset).limit(100)
    ).scalars())
    return {"items": [{"artifact_id": a.artifact_id, "type": a.type,
                        "name": a.title,
                        "latest_version": _latest_version_no(session, a),
                        "created_at": iso(a.created_at)} for a in rows],
            "total": int(total),
            "meta": {"next_cursor": encode_cursor({"offset": offset + len(rows)})}}


def _latest_version_no(session: Session, a: Artifact) -> int | None:
    """最新版本号。无版本时为 None。"""
    if not a.current_version_id:
        return None
    av = session.get(ArtifactVersion, a.current_version_id)
    return av.version_no if av is not None else None


@router.get("/artifacts/{artifact_id}")
def get_artifact_detail(artifact_id: str, session: Session = Depends(get_db),
                         principal: Principal = Depends(require_member)) -> dict:
    a = session.get(Artifact, artifact_id)
    if a is None:
        raise ApiError("NOT_FOUND", "产物不存在: " + artifact_id)
    principal.require_project(a.project_id)
    versions = list(session.execute(
        select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id)
        .order_by(ArtifactVersion.version_no.desc())).scalars())
    return {"artifact_id": a.artifact_id, "type": a.type, "name": a.title,
            "versions": [{"version_id": v.artifact_version_id,
                          "artifact_version_id": v.artifact_version_id,
                          "version_no": v.version_no, "media_type": v.media_type,
                          "role": v.role, "sha256": v.sha256,
                          "size_bytes": v.size_bytes, "data_level": v.data_level,
                          "produced_by_run_id": v.produced_by_run_id,
                          "created_by": a.created_by,
                          "created_at": iso(v.created_at)} for v in versions],
            "latest_version_id": a.current_version_id}


@router.get("/artifacts/{artifact_id}/download")
def get_artifact_download(artifact_id: str, version_id: str | None = None,
                          session: Session = Depends(get_db),
                          principal: Principal = Depends(require_member)) -> dict:
    """发放短有效期下载凭据，不直接返回内容。"""
    a = session.get(Artifact, artifact_id)
    if a is None:
        raise ApiError("NOT_FOUND", "产物不存在: " + artifact_id)
    principal.require_project(a.project_id)
    av = None
    if version_id:
        av = session.get(ArtifactVersion, version_id)
    else:
        av = session.execute(
            select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id)
            .order_by(ArtifactVersion.version_no.desc()).limit(1)).scalar_one_or_none()
    if av is None:
        raise ApiError("ARTIFACT_MISSING", "产物无版本可下载")
    from packages.shared.core import settings

    expires = now() + datetime.timedelta(seconds=settings.download_ticket_ttl)
    # 凭据绑定主体：他人持票兑换即拒（13 文档第七章下载凭据绑定主体）。
    ticket = sign_ticket({"artifact_id": artifact_id,
                          "artifact_version_id": av.artifact_version_id,
                          "object_key": av.object_key,
                          "actor_id": principal.actor_id,
                          "sha256": av.sha256,
                          "exp": iso(expires)})
    return {"download_url": "/api/v1/downloads?ticket=" + ticket,
            "sha256": av.sha256, "media_type": av.media_type,
            "expires_at": iso(expires)}


@router.get("/downloads")
def get_download(ticket: str, session: Session = Depends(get_db),
                 principal: Principal = Depends(require_member)) -> Any:
    """凭据兑换下载。凭据短有效期并绑定主体，兑换后即刻失效。

    下载按需校验 sha256：对象不可变，校验不一致即 422 ARTIFACT_HASH_MISMATCH。
    """
    from ._deps import verify_ticket
    import hashlib
    import os
    from packages.shared.core import settings

    data = verify_ticket(ticket)
    exp = data.get("exp")
    if exp and iso(now()) > exp:
        raise ApiError("PERMISSION_DENIED", "下载凭据已过期")
    bound_actor = data.get("actor_id")
    if bound_actor and bound_actor != principal.actor_id:
        raise ApiError("PERMISSION_DENIED", "下载凭据不绑定当前主体",
                       {"actor_id": principal.actor_id})
    key = data.get("object_key") or ""
    path = os.path.join(settings.storage_root, key)
    if not os.path.exists(path):
        raise ApiError("ARTIFACT_MISSING", "产物对象不存在")
    with open(path, "rb") as fh:
        content = fh.read()
    expected = data.get("sha256")
    if expected:
        actual = hashlib.sha256(content).hexdigest()
        if actual != expected:
            raise ApiError("ARTIFACT_HASH_MISMATCH", "产物对象哈希与登记值不一致",
                           {"object_key": key, "expected": expected,
                            "actual": actual})
    from fastapi.responses import Response
    return Response(content=content,
                    media_type=data.get("media_type") or "application/octet-stream")
