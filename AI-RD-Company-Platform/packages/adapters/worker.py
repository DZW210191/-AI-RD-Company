# -*- coding: utf-8 -*-
"""服务身份的执行器：领取作业 → 执行工具 → 提交运行结果。

对齐 04 文档阶段 3「运行隔离」与 12 文档的登记口径：
- 执行器以服务身份（service:）行事，不代任何人签字；
- 执行顺序固定，任一步失败即终止，不静默降级；
- 提交失败或超时不吞掉错误，作业状态保持可观测；
- 租约代次失配时不重试提交，避免覆盖新一轮结果。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Job
from packages.shared.core import new_id
from packages.shared.errors import ApiError
from packages.shared.jobs import LeaseGrant, lease_job, submit_run

from .tool_runtime import ToolOutcome, ToolRequest, execute_tool


@dataclass
class WorkerResult:
    """一次执行的结果。"""

    job_id: str
    status: str                       # completed | failed | skipped
    run_id: str | None = None
    exit_code: int | None = None
    failure_reason: str | None = None
    retryable: bool | None = None
    error: str | None = None
    output_refs: list[dict] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)
    duration_ms: int = 0


class Worker:
    """工具执行器。

    worker_id 是执行器身份，形如 "toolrunner"；对外以 "service:<worker_id>"
    出现在事件流中。
    """

    def __init__(self, worker_id: str | None = None,
                 lease_seconds: int | None = None,
                 poll_interval: float = 0.5):
        self.worker_id = worker_id or ("toolrunner-" + new_id("")[-6:])
        self.lease_seconds = lease_seconds
        self.poll_interval = poll_interval

    # ---------- 队列 ----------

    def claim_next(self, session: Session) -> LeaseGrant | None:
        """领取一个可执行的作业。无可领取作业返回 None。

        返回租约凭据而非作业标识：领取已经把作业置为 leased 并建立了
        运行记录，调用方须沿用这份凭据执行与提交。凭据一旦遗失，
        作业只能等租约超时回收。
        """
        jobs = session.execute(
            select(Job)
            .where(Job.state.in_(["pending", "failed"]))
            .order_by(Job.priority.asc(), Job.created_at.asc())
        ).scalars().all()
        for job in jobs:
            if job.required_tool_id is None:
                continue
            try:
                return lease_job(session, job.job_id, self.worker_id,
                                 self.lease_seconds)
            except ApiError:
                continue
        return None

    # ---------- 单次执行 ----------

    def run_job(self, session: Session, job_id: str,
                grant: LeaseGrant | None = None) -> WorkerResult:
        """执行一个作业并提交结果。

        grant 为已持有的租约时沿用它；为 None 时自行领取。
        """
        if grant is None:
            grant = lease_job(session, job_id, self.worker_id,
                              self.lease_seconds)
        # 领取已落库（作业 leased + 运行记录建立），此处提交以释放写锁。
        #
        # 工具执行是长耗时的子进程调用（有的工具跑几分钟）。本地 SQLite
        # 只有一个写锁，worker 攥着事务不放，api 的任何写请求就会撞上
        # 「database is locked」—— 表现为 CEO 建项目、提需求全线 500。
        # 租约的代次与 attempt 已落库，提交不会丢租约；执行期间的失败
        # 走下面的异常分支另行落库。
        session.commit()
        payload: dict[str, Any] = dict(grant.job_payload or {})

        tool_id = payload.get("tool_id") or ""
        tool_version = payload.get("tool_version") or None

        request = ToolRequest(
            tool_id=tool_id,
            tool_version=tool_version,
            params=_build_params(payload),
            seed=None,
            data_level=payload.get("required_data_level") or "internal",
            output_scope=_output_scope(payload, job_id, grant.attempt),
            input_refs=list(payload.get("input_refs") or []),
            allowed_endpoints=[],
        )

        started = time.monotonic()
        try:
            # 输出目录按 attempt 区分，返工复测的产物与首轮互不覆盖。
            outcome = execute_tool(session, request,
                                  work_dir="%s_%d" % (job_id, grant.attempt))
        except ApiError as exc:
            # 准入类失败：工具未登记、复现绑定不全、参数非法、越权。
            # 这些失败不重试同一版本，直接交回调度层。
            duration_ms = int((time.monotonic() - started) * 1000)
            outcome = ToolOutcome(
                exit_code=1, status="failed", failure_reason=exc.code,
                retryable=False, duration_ms=duration_ms,
                error_code=exc.code,
                error_details=dict(exc.body or {}, detail=exc.detail))
        except Exception as exc:  # 执行器自身异常，不得吞掉
            duration_ms = int((time.monotonic() - started) * 1000)
            outcome = ToolOutcome(
                exit_code=1, status="failed", failure_reason="worker_error",
                retryable=False, duration_ms=duration_ms,
                error_code="worker_error", error_details={"detail": str(exc)})

        return self._submit(session, grant, outcome)

    def _submit(self, session: Session, grant, outcome: ToolOutcome) -> WorkerResult:
        """把执行结果提交为运行记录。"""
        tool_version = (outcome.tool_version
                        or grant.job_payload.get("tool_version") or "")
        try:
            result = submit_run(
                session,
                job_id=grant.job_id,
                lease_token=grant.lease_token,
                tool_version=tool_version,
                input_digests=outcome.input_digests,
                exit_code=outcome.exit_code,
                output_refs=outcome.output_refs,
                logs_ref=outcome.logs_ref,
                validation_results=outcome.validation_results,
                repro_binding=outcome.repro_binding,
                failure_reason=outcome.failure_reason,
                retryable=outcome.retryable,
            )
        except ApiError as exc:
            # 租约代次失配表示结果已被新一轮取代，不得重试提交。
            return WorkerResult(job_id=grant.job_id, status="skipped",
                                failure_reason=exc.code, retryable=False,
                                error=exc.body.get("message") or str(exc.detail),
                                duration_ms=outcome.duration_ms)
        return WorkerResult(
            job_id=grant.job_id, run_id=result.run_id, status=result.status,
            exit_code=outcome.exit_code, failure_reason=outcome.failure_reason,
            retryable=outcome.retryable, output_refs=outcome.output_refs,
            evidence_ids=list(result.evidence_ids or []),
            duration_ms=outcome.duration_ms)

    @staticmethod
    def _registered_version(session: Session, grant) -> str:
        """取作业所用工具的登记版本号。

        作业载荷在领取时已带上解出的版本号，这里只作兜底。
        """
        return str(grant.job_payload.get("tool_version") or "")

    # ---------- 循环 ----------

    def run_loop(self, session: Session, max_jobs: int = 1,
                 idle_sleep: float | None = None) -> list[WorkerResult]:
        """连续领取并执行作业，直到领取不到或达到 max_jobs。"""
        sleep_for = self.poll_interval if idle_sleep is None else idle_sleep
        results: list[WorkerResult] = []
        while len(results) < max_jobs:
            grant = self.claim_next(session)
            if grant is None:
                break
            results.append(self.run_job(session, grant.job_id, grant=grant))
        return results


def _output_scope(payload: dict, job_id: str, attempt: int) -> list[str]:
    """本次运行的输出授权范围。

    作业的 output_scope 登记的是交付物名而非目录路径，真正的写入范围
    是本次作业在对象存储中的运行目录。授权范围因此取该运行目录，
    使产物写入被限制在本次作业内，作业之间互不可写。运行目录按
    attempt 区分，返工复测的写入范围与首轮互不重叠。
    """
    declared = payload.get("output_scope") or []
    scope = ["runs/" + ("%s_%d" % (job_id, attempt))]
    # 声明中若含绝对路径，一并纳入。
    for item in declared:
        text = str(item)
        if os.path.isabs(text):
            scope.append(text)
    return scope


def _build_params(payload: dict) -> dict:
    """从作业载荷装配工具入参。

    作业的 input_refs 是任务的输入清单。首版工具按参数名读取，
    无对应登记字段的输入以原样并入 params。
    """
    params: dict[str, Any] = {}
    for ref in payload.get("input_refs") or []:
        if isinstance(ref, dict):
            for key, value in ref.items():
                params[key] = value
        elif isinstance(ref, str):
            params.setdefault("input", []).append(ref) \
                if isinstance(params.get("input"), list) else params.update({"input": [ref]})
    return params
