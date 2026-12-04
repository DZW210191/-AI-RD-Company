# -*- coding: utf-8 -*-
"""作业租约与运行结果。

对齐 11 文档第五章（租约、超时与抢占）与 06 的作业领取、运行提交端点。
核心约束：租约代次单调递增，过期 Worker 的提交一律拒绝且不覆盖新结果。
"""
from __future__ import annotations

import datetime
import secrets
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import (
    Artifact,
    ArtifactVersion,
    Evidence,
    Job,
    JobLease,
    Run,
    ToolVersion,
)
from packages.shared.core import iso, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event, resolve_event_project
from packages.shared.state_machine import JOB_TRANSITIONS, TransitionError, check_transition

# 租约时长上限与默认值由 core.settings 提供，此处为兜底。
DEFAULT_LEASE_SECONDS = 300
MAX_LEASE_SECONDS = 1800


@dataclass
class LeaseGrant:
    """领取结果。lease_token 为续租与提交凭据，单次运行有效。"""

    job_id: str
    lease_token: str
    lease_generation: int
    attempt: int
    expires_at: datetime.datetime
    job_payload: dict


@dataclass
class RunSubmitResult:
    run_id: str
    status: str
    evidence_ids: list[str]
    artifact_version_ids: list[str]
    received_at: datetime.datetime
    tool_cost: float = 0.0


def get_job(session: Session, job_id: str) -> Job:
    j = session.get(Job, job_id)
    if j is None:
        raise ApiError("NOT_FOUND", "作业不存在: " + job_id)
    return j


def active_lease(session: Session, job_id: str) -> JobLease | None:
    """取当前未过期的有效租约。"""
    lease = session.execute(
        select(JobLease)
        .where(JobLease.job_id == job_id, JobLease.released.is_(False))
        .order_by(JobLease.generation.desc())
        .limit(1)
    ).scalar_one_or_none()
    if lease is None:
        return None
    if _as_utc(lease.expires_at) <= now():
        return None
    return lease


def _resolve_job_tool_version(session: Session,
                             job: Job) -> tuple[ToolVersion, str]:
    """解出作业所用工具的登记版本。

    返回 (绑定版本记录, 声明版本号)。作业声明了版本时以声明为准，
    声明版本未登记时绑定该工具最近的登记版本 —— 运行记录必须指向
    一条真实登记（run.tool_version_id 是非空外键）。版本是否可用由
    提交阶段判定：提交时报 TOOL_VERSION_STALE，不在领取阶段拦下。
    """
    tool_id = job.required_tool_id
    if not tool_id:
        raise ApiError("TOOL_VERSION_STALE", "作业未登记所需工具: " + job.job_id,
                       {"job_id": job.job_id})
    version = job.required_tool_version
    if version:
        tv = session.execute(
            select(ToolVersion)
            .where(ToolVersion.tool_id == tool_id,
                   ToolVersion.version == version)
        ).scalar_one_or_none()
        if tv is not None:
            return tv, version
    tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == tool_id)
        .order_by(ToolVersion.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    if tv is None:
        raise ApiError("TOOL_VERSION_STALE", "工具无登记版本: " + tool_id,
                       {"job_id": job.job_id, "tool_id": tool_id})
    return tv, (version or tv.version)


def lease_job(session: Session, job_id: str, worker_id: str,
              lease_seconds: int | None = None) -> LeaseGrant:
    """领取作业。attempt 与租约代次同时递增。"""
    job = get_job(session, job_id)

    if job.state not in ("pending", "failed"):
        raise ApiError("CONFLICT", "作业当前状态不可领取: " + job.state,
                       {"job_id": job_id, "state": job.state})
    if job.attempt >= job.max_attempts:
        raise ApiError("CONFLICT", "作业尝试次数已用尽: " + job_id,
                       {"job_id": job_id, "attempt": job.attempt,
                        "max_attempts": job.max_attempts})
    if _as_utc(job.not_before) > now():
        raise ApiError("CONFLICT", "作业尚未到可执行时间",
                       {"job_id": job_id, "not_before": iso(job.not_before)})

    # 工具版本必须可解。运行记录以登记版本为准（run.tool_version_id 是
    # 非空外键），版本缺失时不能建立运行记录 —— 否则领取阶段写入坏外键。
    tv, declared_version = _resolve_job_tool_version(session, job)

    seconds = _clamp_lease_seconds(lease_seconds)

    last = session.execute(
        select(JobLease).where(JobLease.job_id == job_id)
        .order_by(JobLease.generation.desc()).limit(1)
    ).scalar_one_or_none()
    generation = (last.generation + 1) if last is not None else 1

    # 抢占：旧租约作废，旧执行器的后续提交必然代次失配而被拒。
    if last is not None and not last.released:
        last.released = True
        session.flush()

    job.attempt += 1
    job.state = "leased"
    job.updated_at = now()
    session.flush()

    token = secrets.token_hex(24)
    lease = JobLease(
        lease_id=new_id("lse_"),
        job_id=job_id,
        worker_id=worker_id,
        generation=generation,
        lease_token=token,
        expires_at=now() + datetime.timedelta(seconds=seconds),
        released=False,
        created_at=now(),
    )
    session.add(lease)
    session.flush()

    from packages.db.models import Task

    t = session.get(Task, job.task_id)
    if t is not None:
        payload = {
            "task_id": t.task_id,
            "key": t.key,
            "title": t.title,
            "tool_id": job.required_tool_id,
            "tool_version": declared_version,
            "input_refs": t.inputs or [],
            "output_scope": (t.outputs or []),
            "required_capabilities": t.required_capabilities or [],
            "required_data_level": (list(t.allowed_data_levels or ["public"]) or ["public"])[0],
        }
    else:
        payload = {"task_id": job.task_id, "tool_id": job.required_tool_id,
                   "tool_version": declared_version,
                   "input_refs": [], "output_scope": []}

    # 运行记录在领取时建立，run.started 携带真实 run_id。
    run = Run(
        run_id=new_id("run_"),
        task_id=job.task_id,
        job_id=job_id,
        attempt=job.attempt,
        tool_id=job.required_tool_id or "",
        tool_version=declared_version,
        tool_version_id=tv.tool_version_id,
        runtime_digest=tv.image_digest,
        rng_algorithm=tv.rng_algorithm,
        seed=tv.default_seed,
        input_digests=[],
        exit_code=None,
        failure_reason=None,
        retryable=None,
        output_refs=[],
        logs_ref=None,
        validation_results=[],
        duration_ms=None,
        started_at=now(),
        finished_at=None,
        created_at=now(),
    )
    session.add(run)
    session.flush()

    append_event(session, project_id=resolve_event_project(session, t.project_id if t is not None else None),
                 type="run.started",
                 actor_id="service:" + worker_id,
                 payload={"run_id": run.run_id, "task_id": job.task_id,
                          "attempt": job.attempt,
                          "tool_version": job.required_tool_version or "",
                          "runtime_digest": run.runtime_digest})

    # 执行开始即推进任务到 running。自主推进是幂等的，任务不在 queued
    # 态（例如尚未落位的历史任务）时不动手。
    from packages.shared.autonomy import advance_to_running

    advance_to_running(session, job.task_id, actor_id="service:" + worker_id)

    return LeaseGrant(job_id=job_id, lease_token=token, lease_generation=generation,
                      attempt=job.attempt, expires_at=lease.expires_at,
                      job_payload=payload)


def renew_lease(session: Session, job_id: str, lease_token: str,
                lease_seconds: int | None = None) -> dict:
    """续租。代次不变，attempt 不变。"""
    lease = _require_valid_lease(session, job_id, lease_token)
    seconds = _clamp_lease_seconds(lease_seconds)
    lease.expires_at = now() + datetime.timedelta(seconds=seconds)
    job = get_job(session, job_id)
    job.updated_at = now()
    session.flush()
    return {"lease_generation": lease.generation,
            "expires_at": iso(lease.expires_at),
            "attempt": job.attempt}


def _find_lease(session: Session, job_id: str, lease_token: str) -> JobLease | None:
    """按凭据取租约记录，不做有效性判定。"""
    return session.execute(
        select(JobLease)
        .where(JobLease.job_id == job_id, JobLease.lease_token == lease_token)
        .order_by(JobLease.generation.desc()).limit(1)
    ).scalar_one_or_none()


def _require_valid_lease(session: Session, job_id: str, lease_token: str) -> JobLease:
    lease = _find_lease(session, job_id, lease_token)
    if lease is None:
        raise ApiError("PERMISSION_DENIED", "租约凭据无效")
    if lease.released:
        raise ApiError("CONFLICT", "租约已作废", {"job_id": job_id,
                                                  "generation": lease.generation})
    if _as_utc(lease.expires_at) <= now():
        raise ApiError("CONFLICT", "租约已过期", {"job_id": job_id,
                                                  "generation": lease.generation})
    return lease


def reclaim_expired(session: Session, job_id: str | None = None) -> list[str]:
    """超时回收：租约到期的作业回队，attempt 保留，部分产物标记为不可作证。

    返回被回收的作业 id 列表。
    """
    stmt = select(JobLease).where(JobLease.released.is_(False))
    if job_id:
        stmt = stmt.where(JobLease.job_id == job_id)
    expired = [l for l in session.execute(stmt).scalars()
               if _as_utc(l.expires_at) <= now()]

    reclaimed: list[str] = []
    for lease in expired:
        job = session.get(Job, lease.job_id)
        if job is None:
            continue
        lease.released = True
        if job.state in ("leased", "running"):
            job.state = "pending"
            job.updated_at = now()
            job.not_before = now()
        session.flush()
        _mark_partial_outputs(session, job)
        _emit_timeout_event(session, job, lease)
        reclaimed.append(job.job_id)
    return reclaimed


def _emit_timeout_event(session: Session, job: Job, lease: JobLease) -> None:
    """租约超时回收时发 run.timeout 事件。

    limit 为租约时长（秒），elapsed 为实际占用时长（秒）。
    """
    from packages.db.models import Task

    run = session.execute(
        select(Run).where(Run.job_id == job.job_id)
        .order_by(Run.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    if run is None:
        return
    task = session.get(Task, job.task_id)
    project_id = resolve_event_project(session, task.project_id if task is not None else None)
    limit = int((_as_utc(lease.expires_at) - _as_utc(lease.created_at)).total_seconds())
    elapsed = int((_as_utc(lease.expires_at) - _as_utc(run.started_at)).total_seconds())
    append_event(session, project_id=project_id, type="run.timeout",
                 actor_id="service:" + (lease.worker_id or "unknown"),
                 payload={"run_id": run.run_id, "limit": limit,
                          "elapsed": elapsed})


def _mark_partial_outputs(session: Session, job: Job) -> None:
    """超时回队的部分产物：保留但不可作为有效证据引用。

    以运行记录的 output_refs 标记，对应证据行解除绑定并标注部分可用。
    """
    runs = session.execute(select(Run).where(Run.job_id == job.job_id)).scalars().all()
    for r in runs:
        if r.finished_at is not None:
            continue
        r.failure_reason = "lease_timeout"
        r.retryable = True
        r.finished_at = now()
        r.exit_code = None
        for ref in (r.output_refs or []):
            key = ref.get("ref") if isinstance(ref, dict) else None
            if not key:
                continue
            av = session.execute(
                select(ArtifactVersion).where(ArtifactVersion.object_key == key)
            ).scalar_one_or_none()
            if av is None:
                continue
            ev = session.execute(
                select(Evidence).where(Evidence.artifact_version_id == av.artifact_version_id)
            ).scalars().all()
            for e in ev:
                e.kind = "partial:" + e.kind
        session.flush()


def cancel_job(session: Session, job_id: str, actor_id: str,
               reason: str = "") -> Job:
    """人工取消或抢占。作废当前租约。"""
    job = get_job(session, job_id)
    if job.state in ("succeeded", "cancelled"):
        raise ApiError("CONFLICT", "作业已终结: " + job.state)
    lease = active_lease(session, job_id)
    if lease is not None:
        lease.released = True
    try:
        check_transition("job", JOB_TRANSITIONS, job.state, "cancelled", reason)
    except TransitionError as exc:
        raise ApiError("CONFLICT", exc.reason,
                       {"from": exc.from_status, "to": exc.to_status}) from exc
    job.state = "cancelled"
    job.updated_at = now()
    session.flush()
    _mark_runs_cancelled(session, job)
    return job


def _mark_runs_cancelled(session: Session, job: Job) -> None:
    """取消作业时，在跑的运行记为 cancelled 终态。"""
    runs = session.execute(
        select(Run).where(Run.job_id == job.job_id)).scalars().all()
    for r in runs:
        if r.finished_at is not None:
            continue
        r.failure_reason = "cancelled"
        r.retryable = False
        r.finished_at = now()
    session.flush()


def submit_run(session: Session, *, job_id: str, lease_token: str,
                tool_version: str, input_digests: list[dict],
                exit_code: int, output_refs: list[dict], logs_ref: str,
                validation_results: list[dict],
                repro_binding: dict | None = None,
                failure_reason: str | None = None,
                retryable: bool | None = None) -> RunSubmitResult:
    """提交运行结果。校验租约代次与 attempt，过期提交一律拒绝。

    代次失配时抛 CONFLICT，不写入运行结果，不覆盖新结果。
    """
    from packages.db.models import Task, Tool, ToolVersion

    # 代次比较先于租约有效性判定：旧执行器的提交必须报「代次失配」，
    # 而不是笼统的「租约已作废」，否则无法区分抢占与作废。
    lease = _find_lease(session, job_id, lease_token)
    if lease is None:
        raise ApiError("PERMISSION_DENIED", "租约凭据无效")
    current = session.execute(
        select(JobLease).where(JobLease.job_id == job_id)
        .order_by(JobLease.generation.desc()).limit(1)
    ).scalar_one_or_none()
    if current is not None and current.generation != lease.generation:
        raise ApiError("CONFLICT", "租约代次失配，提交被拒绝",
                       {"job_id": job_id, "submitted_generation": lease.generation,
                        "current_generation": current.generation})
    if lease.released:
        raise ApiError("CONFLICT", "租约已作废", {"job_id": job_id,
                                                  "generation": lease.generation})
    if _as_utc(lease.expires_at) <= now():
        raise ApiError("CONFLICT", "租约已过期", {"job_id": job_id,
                                                  "generation": lease.generation})

    job = get_job(session, job_id)
    task = session.get(Task, job.task_id)
    if task is None:
        raise ApiError("NOT_FOUND", "作业对应任务不存在: " + job.task_id)

    tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == job.required_tool_id,
                                  ToolVersion.version == tool_version)
    ).scalar_one_or_none()
    if tv is None:
        raise ApiError("TOOL_VERSION_STALE", "工具版本未登记: %s@%s" % (
            job.required_tool_id, tool_version),
            {"tool_id": job.required_tool_id, "tool_version": tool_version})

    status = "completed" if exit_code == 0 else "failed"

    # 复核任务（review_only）的成败看有没有测到东西，不看工具退出码 ——
    # 退出码反映的是产出方的产物在复算环境下的表现，那是比对的对象，
    # 不是复算任务自身的成败。工具判据不通过但测到了数，复算就算做成了。
    is_review_task = bool(task.review_only)
    has_results = bool(validation_results)
    job_status = status
    if is_review_task and has_results:
        job_status = "completed"

    # 定位领取时建立的运行记录。同一次 attempt 只允许提交一次。
    run = session.execute(
        select(Run).where(Run.job_id == job_id, Run.attempt == job.attempt)
        .order_by(Run.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    if run is None:
        raise ApiError("CONFLICT", "未找到对应的运行记录，请先领取作业",
                       {"job_id": job_id, "attempt": job.attempt})
    if run.finished_at is not None:
        raise ApiError("CONFLICT", "该尝试的结果已提交，不可重复提交",
                       {"job_id": job_id, "attempt": job.attempt,
                        "run_id": run.run_id})

    run.tool_version = tool_version
    run.tool_version_id = tv.tool_version_id
    run.runtime_digest = (repro_binding or {}).get("image_digest") or tv.image_digest
    run.rng_algorithm = (repro_binding or {}).get("rng_algorithm") or tv.rng_algorithm
    if (repro_binding or {}).get("seed") is not None:
        run.seed = repro_binding["seed"]
    run.input_digests = input_digests
    run.exit_code = exit_code
    run.failure_reason = failure_reason
    run.retryable = retryable
    run.output_refs = output_refs
    run.logs_ref = logs_ref
    run.validation_results = validation_results
    run.finished_at = now()
    run.duration_ms = int((_as_utc(run.finished_at) - _as_utc(run.started_at))
                          .total_seconds() * 1000)
    session.flush()

    artifact_version_ids = _register_artifacts(session, run, task, output_refs)
    evidence_ids = _register_evidence(session, run, task, output_refs,
                                     artifact_version_ids)

    # 工具成本入账：按占用资源 × 持续时间折算成抽象额度，累加进项目预算。
    # 失败运行同样计费 —— 返工占用的 CPU 与内存是真花掉的。
    from packages.shared.costing import charge_tool_run

    tool_cost = charge_tool_run(session, project_id=task.project_id,
                                 tool_id=run.tool_id,
                                 duration_ms=run.duration_ms)

    lease.released = True
    if job_status == "completed":
        job.state = "succeeded"
    else:
        job.state = "failed"
        if retryable is None:
            job.state = "failed"
    job.updated_at = now()
    session.flush()

    if job_status == "completed":
        append_event(session, project_id=task.project_id, type="run.completed",
                     actor_id="service:" + (lease.worker_id or "unknown"),
                     payload={"run_id": run.run_id, "exit_code": exit_code,
                              "duration_ms": run.duration_ms,
                              "tool_cost": tool_cost,
                              "output_ids": artifact_version_ids})
    else:
        append_event(session, project_id=task.project_id, type="run.failed",
                     actor_id="service:" + (lease.worker_id or "unknown"),
                     payload={"run_id": run.run_id, "exit_code": exit_code,
                              "failure_reason": failure_reason or "nonzero_exit",
                              "retryable": bool(retryable), "attempt": job.attempt,
                              "duration_ms": run.duration_ms,
                              "tool_cost": tool_cost})

    # 运行结束即推进任务：成功待复核，失败返工。这是自主闭环的关键一环
    # —— 没有人手工点，任务就不会自己往前走。
    from packages.shared.autonomy import advance_on_submit

    # 复核任务的成败看有没有测到东西，不看工具退出码 —— 退出码反映的
    # 是产出方的产物在复算环境下的表现，那是比对的对象。
    advance_on_submit(session, task.task_id, job_status,
                      reason=("执行失败: " + (failure_reason or "nonzero_exit")),
                      actor_id="service:" + (lease.worker_id or "unknown"),
                      has_results=has_results)

    return RunSubmitResult(run_id=run.run_id, status=job_status,
                            evidence_ids=evidence_ids,
                            artifact_version_ids=artifact_version_ids,
                            received_at=now(),
                            tool_cost=tool_cost)


def _register_artifacts(session: Session, run: Run, task, output_refs: list[dict]) -> list[str]:
    """把产出引用登记为产物版本。同一产物多次产出按 artifact_id 归并。"""
    version_ids: list[str] = []
    for ref in output_refs or []:
        if not isinstance(ref, dict):
            continue
        key = ref.get("ref")
        if not key:
            continue
        atype = ref.get("type") or "generic"
        title = ref.get("title") or key
        artifact = session.execute(
            select(Artifact).where(Artifact.project_id == task.project_id,
                                   Artifact.title == title,
                                   Artifact.type == atype)
        ).scalars().first()
        if artifact is None:
            artifact = Artifact(
                artifact_id=new_id("art_"), project_id=task.project_id,
                type=atype, title=title,
                created_by=task.owner_agent_id or "agent:pm",
                current_version_id=None, created_at=now())
            session.add(artifact)
            session.flush()

        version_no = len(session.execute(
            select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact.artifact_id)
        ).scalars().all()) + 1
        av = ArtifactVersion(
            artifact_version_id=new_id("av_"),
            artifact_id=artifact.artifact_id,
            version_no=version_no,
            object_key=key,
            media_type=ref.get("media_type") or "application/octet-stream",
            role=ref.get("role") or "output",
            sha256=ref.get("sha256") or "",
            size_bytes=int(ref.get("size_bytes") or 0),
            data_level=ref.get("data_level") or "internal",
            produced_by_run_id=run.run_id,
            created_at=now())
        session.add(av)
        session.flush()
        artifact.current_version_id = av.artifact_version_id
        version_ids.append(av.artifact_version_id)

    if version_ids:
        session.flush()
        append_event(session, project_id=task.project_id, type="artifact.versioned",
                     actor_id="service:worker",
                     payload={"artifact_id": artifact.artifact_id,
                              "version_id": version_ids[-1],
                              "sha256": (output_refs or [{}])[-1].get("sha256", ""),
                              "media_type": (output_refs or [{}])[-1].get(
                                  "media_type", "application/octet-stream"),
                              "role": "output"})
    return version_ids


def _register_evidence(session: Session, run: Run, task, output_refs: list[dict],
                       artifact_version_ids: list[str]) -> list[str]:
    """证据必须指向真实运行或真实来源。产物摘要登记为证据。"""
    evidence_ids: list[str] = []
    by_key = {}
    if output_refs:
        for ref in output_refs:
            if isinstance(ref, dict) and ref.get("ref"):
                by_key[ref["ref"]] = ref

    for i, av_id in enumerate(artifact_version_ids):
        av = session.get(ArtifactVersion, av_id)
        if av is None:
            continue
        ref = by_key.get(av.object_key, {})
        ev = Evidence(
            evidence_id=new_id("ev_"),
            project_id=task.project_id,
            run_id=run.run_id,
            criterion_id=None,
            kind=ref.get("kind") or "artifact",
            digest=av.sha256,
            source_ref=av.object_key,
            artifact_version_id=av_id,
            created_at=now())
        session.add(ev)
        session.flush()
        evidence_ids.append(ev.evidence_id)
        append_event(session, project_id=task.project_id, type="evidence.recorded",
                     actor_id="service:worker",
                     payload={"evidence_id": ev.evidence_id, "run_id": run.run_id,
                              "kind": ev.kind, "digest": ev.digest,
                              "source_ref": ev.source_ref})
    return evidence_ids


def list_runs_for_task(session: Session, task_id: str) -> list[Run]:
    return list(session.execute(
        select(Run).where(Run.task_id == task_id)
        .order_by(Run.created_at.desc())
    ).scalars())


def get_run(session: Session, run_id: str) -> Run:
    r = session.get(Run, run_id)
    if r is None:
        raise ApiError("NOT_FOUND", "运行记录不存在: " + run_id)
    return r


def _clamp_lease_seconds(lease_seconds: int | None) -> int:
    from packages.shared.core import settings

    if lease_seconds is None:
        return min(settings.job_lease_seconds, MAX_LEASE_SECONDS)
    if lease_seconds <= 0:
        raise ApiError("VALIDATION_FAILED", "租约时长必须为正整数")
    return min(int(lease_seconds), min(settings.job_lease_max, MAX_LEASE_SECONDS))


def _as_utc(dt: datetime.datetime) -> datetime.datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.timezone.utc)
    return dt
