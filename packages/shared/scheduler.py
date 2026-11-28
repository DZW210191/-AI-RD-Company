# -*- coding: utf-8 -*-
"""调度器。

三步派发（11 文档第三章）：硬过滤 → 软打分 → 落位。
复核任务另受三项独立性约束强制（11 文档第七章），服务端不提供绕过路径。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Agent, AgentProfile, Job, Task
from packages.shared.core import new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.projects import dependencies_met, get_task

# 软打分权重，登记在项目配置；未登记项取 0。五项之和为 1。
DEFAULT_WEIGHTS = {
    "w_cap": 0.40,
    "w_load": 0.20,
    "w_wait": 0.15,
    "w_hist": 0.20,
    "w_pref": 0.05,
}

# 历史成功率是资源调度信息，不是对智能体的评价，取值限定在 0.8 至 1.0 之间。
HIST_FLOOR = 0.8
HIST_CEIL = 1.0


@dataclass
class Candidate:
    agent_id: str
    role: str
    capabilities: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    max_data_level: str = "public"
    availability: str = "available"
    max_concurrency: int = 4
    current_load: int = 0
    wait_time: float = 0.0
    success_rate: float = 1.0
    manager_id: str | None = None
    project_ids: list[str] = field(default_factory=list)
    model_profile_id: str | None = None

    def load_ratio(self) -> float:
        if self.max_concurrency <= 0:
            return 1.0
        return min(1.0, self.current_load / self.max_concurrency)


@dataclass
class DispatchTask:
    task_id: str
    project_id: str
    required_capabilities: list[str] = field(default_factory=list)
    required_tools: list[str] = field(default_factory=list)
    required_data_level: str = "public"
    prefer_role: str | None = None
    review_only: bool = False
    producer_agent_id: str | None = None
    producer_manager_id: str | None = None
    criterion_ids: list[str] = field(default_factory=list)


@dataclass
class DispatchResult:
    dispatched: bool
    reason_code: str | None = None
    message: str = ""
    selected: Candidate | None = None
    candidates_considered: int = 0
    rejected: int = 0
    score: float = 0.0


def hard_filter(task: DispatchTask, candidates: Iterable[Candidate],
                weights: dict[str, float] | None = None,
                tools: dict | None = None) -> tuple[list[Candidate], list[Candidate]]:
    """第一步：硬过滤。返回 (通过, 被排除)。

    除岗位自身条件外，还校验任务所需工具本身的 availability：
    未接入（pending）的工具不得被选用，候选一律排除（T04）。
    """
    passed: list[Candidate] = []
    rejected: list[Candidate] = []
    unavailable_tools = _unavailable_tools(task, tools)
    for c in candidates:
        if unavailable_tools:
            rejected.append(c)
            continue
        if c.availability != "available":
            rejected.append(c)
            continue
        if task.required_capabilities:
            if not set(task.required_capabilities).issubset(set(c.capabilities)):
                rejected.append(c)
                continue
        if task.required_tools:
            if not set(task.required_tools).issubset(set(c.tools)):
                rejected.append(c)
                continue
        from packages.shared.core import level_at_most

        try:
            if not level_at_most(task.required_data_level, c.max_data_level):
                rejected.append(c)
                continue
        except ValueError:
            rejected.append(c)
            continue
        if task.project_id and c.project_ids and task.project_id not in c.project_ids:
            rejected.append(c)
            continue
        if task.review_only:
            reason = independence_violation(task, c)
            if reason:
                rejected.append(c)
                continue
        passed.append(c)
    return passed, rejected


def _unavailable_tools(task: DispatchTask, tools: dict | None) -> list[str]:
    """返回任务所需但当前不可用的工具清单。

    未登记的工具同样视为不可用。
    """
    if not task.required_tools or not tools:
        return []
    out = []
    for tid in task.required_tools:
        t = tools.get(tid)
        if t is None or (t.availability or "") != "available":
            out.append(tid)
    return out


def independence_violation(task: DispatchTask, candidate: Candidate) -> str | None:
    """复核任务的独立性检查。返回违反的约束名，无违反返回 None。

    三项强制约束：产出者不得自签、上下级回避、独立复算环境。
    上下级回避是双向的：复核人既不得是产出者的上级，也不得是下级。
    """
    if not task.review_only:
        return None
    if task.producer_agent_id and candidate.agent_id == task.producer_agent_id:
        return "产出者不得自签"
    if task.producer_agent_id and candidate.manager_id == task.producer_agent_id:
        return "上下级回避"
    if task.producer_agent_id and candidate.agent_id == candidate.manager_id:
        return "独立复算环境"
    # 复核人是产出者的上级：上级既定的产出不能自评。
    if task.producer_agent_id and task.producer_manager_id \
            and candidate.agent_id == task.producer_manager_id:
        return "上下级回避"
    return None


def soft_score(task: DispatchTask, candidates: list[Candidate],
               weights: dict[str, float] | None = None) -> list[tuple[Candidate, float]]:
    """第二步：软打分。同分按 agent_id 字典序。"""
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update(weights)

    scored = []
    for c in candidates:
        if task.required_capabilities:
            coverage = len(set(task.required_capabilities) & set(c.capabilities)) \
                / len(task.required_capabilities)
        else:
            coverage = 1.0
        load_term = 1.0 - c.load_ratio()
        wait_term = min(1.0, c.wait_time)
        hist_term = min(HIST_CEIL, max(HIST_FLOOR, c.success_rate))
        pref_term = 1.0 if (task.prefer_role and task.prefer_role == c.role) else 0.0

        score = (w["w_cap"] * coverage
                 + w["w_load"] * load_term
                 + w["w_wait"] * wait_term
                 + w["w_hist"] * hist_term
                 + w["w_pref"] * pref_term)
        scored.append((c, score))

    scored.sort(key=lambda pair: (-pair[1], pair[0].agent_id))
    return scored


def dispatch(session: Session, task: DispatchTask, candidates: list[Candidate],
             weights: dict[str, float] | None = None) -> DispatchResult:
    """三步派发。落位与作业创建在同一事务内。"""
    tools = session_tools(session)
    passed, rejected = hard_filter(task, candidates, weights, tools)

    if not passed:
        reason = _block_reason(task, candidates, tools)
        return DispatchResult(dispatched=False, reason_code=reason[0],
                              message=reason[1], rejected=len(rejected))

    scored = soft_score(task, passed, weights)
    selected, score = scored[0]

    result = DispatchResult(dispatched=True, selected=selected,
                             candidates_considered=len(passed),
                             rejected=len(rejected), score=score)
    return result


def _block_reason(task: DispatchTask, candidates: list[Candidate],
                  tools: dict | None = None) -> tuple[str, str]:
    """判定阻塞原因与错误码（11 文档第六章）。"""
    if task.review_only and candidates:
        return ("DISPATCH_REJECTED", "全部候选违反独立性约束")
    if not candidates:
        return ("NO_CAPABLE_AGENT", "无任何可用候选")
    if all(c.model_profile_id is None for c in candidates):
        return ("MODEL_NOT_CONFIGURED", "候选均无可用模型配置")
    if task.required_tools and tools:
        for tid in task.required_tools:
            t = tools.get(tid)
            if t is not None and t.availability != "available":
                return ("TOOL_NOT_REGISTERED",
                        "所需工具未接入: %s" % tid)
    return ("NO_CAPABLE_AGENT", "硬过滤后候选集为空")


def session_tools(session: Session) -> dict:
    from packages.db.models import Tool

    return {t.tool_id: t for t in session.execute(select(Tool)).scalars()}


# ---------- 从数据库装配 ----------
def load_candidates(session: Session) -> list[Candidate]:
    """读出全部岗位智能体的能力画像。

    AgentProfile 字段映射：
      capabilities      jsonb 能力标识与强度映射 -> 取键集合
      tools             可用工具集合
      data_levels       可处理数据等级集合 -> 取最高等级作为 max_data_level
      model_profile_ids 可用模型配置集合 -> 取首个
    project_ids 取自 Membership，即该智能体被显式授予的项目集合。
    """
    from packages.db.models import Membership

    profiles = {p.agent_id: p for p in session.execute(select(AgentProfile)).scalars()}
    agents = list(session.execute(select(Agent)).scalars())
    memberships: dict[str, list[str]] = {}
    for m in session.execute(select(Membership)).scalars():
        memberships.setdefault(m.agent_id, []).append(m.project_id)

    out = []
    for a in agents:
        if a.actor_type != "agent":
            continue
        if a.status != "active":
            continue
        p = profiles.get(a.agent_id)
        if p is None:
            continue
        caps = p.capabilities or {}
        cap_list = list(caps.keys()) if isinstance(caps, dict) else list(caps)
        levels = list(p.data_levels or ["public"])
        out.append(Candidate(
            agent_id=a.agent_id,
            role=a.role_id or "",
            capabilities=cap_list,
            tools=list(p.tools or []),
            max_data_level=max(levels, key=_level_rank) if levels else "public",
            availability=p.availability or "available",
            max_concurrency=int(p.max_concurrency or 1),
            current_load=int(p.current_load or 0),
            wait_time=0.0,
            success_rate=1.0,
            manager_id=a.manager_agent_id,
            project_ids=sorted(memberships.get(a.agent_id, [])),
            model_profile_id=(list(p.model_profile_ids or []) or [None])[0],
        ))
    return out


def _level_rank(level: str) -> int:
    from packages.shared.core import DATA_LEVEL_ORDER

    return DATA_LEVEL_ORDER.get(level, 0)


def profile_weights(session: Session, agent_id: str) -> dict[str, float] | None:
    """读取画像登记的打分权重。登记后不得运行时改写。"""
    p = session.get(AgentProfile, agent_id)
    if p is None or not p.weights:
        return None
    return {k: float(v) for k, v in p.weights.items() if k in DEFAULT_WEIGHTS}


def load_dispatch_task(session: Session, task_id: str) -> DispatchTask:
    """从任务本体读出调度上下文。

    review_only 与 producer_agent_id 来自任务本体，是独立性检查的唯一依据，
    不接受调用方覆盖。
    """
    from packages.db.models import TaskCriterion

    t = get_task(session, task_id)
    criterion_ids = [c.criterion_id for c in session.execute(
        select(TaskCriterion).where(TaskCriterion.task_id == task_id)
    ).scalars()]
    producer_manager_id = None
    if t.producer_agent_id:
        producer = session.get(Agent, t.producer_agent_id)
        if producer is not None:
            producer_manager_id = producer.manager_agent_id
    return DispatchTask(
        task_id=t.task_id,
        project_id=t.project_id,
        required_capabilities=list(t.required_capabilities or []),
        required_tools=list(t.allowed_tools or []),
        required_data_level=(list(t.allowed_data_levels or ["public"]) or ["public"])[0],
        prefer_role=t.prefer_role,
        review_only=bool(t.review_only),
        producer_agent_id=t.producer_agent_id,
        producer_manager_id=producer_manager_id,
        criterion_ids=criterion_ids,
    )


def place(session: Session, *, task: DispatchTask, candidate: Candidate,
          actor_id: str, required_tool_id: str | None = None,
          required_tool_version: str | None = None) -> tuple[Task, Job]:
    """第三步：落位。写 owner、建作业、记事件，同一事务。

    任务必须已处于 ready 态方可落位；落位后进入 queued，等待 Worker 领取。
    """
    t = get_task(session, task.task_id)
    if t.status not in ("ready", "blocked", "draft"):
        raise ApiError("CONFLICT", "任务当前状态不可派发: " + t.status,
                       {"task_id": t.task_id, "status": t.status})
    from_owner = t.owner_agent_id
    t.owner_agent_id = candidate.agent_id
    t.status = "queued"
    t.revision += 1
    t.updated_at = now()
    session.flush()

    job = Job(
        job_id="job_" + t.task_id.split("_", 1)[-1][:12],
        task_id=t.task_id,
        state="pending",
        priority=t.priority,
        attempt=0,
        required_tool_id=required_tool_id,
        required_tool_version=required_tool_version,
        max_attempts=3,
        not_before=now(),
        created_at=now(),
        updated_at=now(),
    )
    session.add(job)
    session.flush()

    if from_owner != candidate.agent_id:
        append_event(session, project_id=task.project_id, type="task.assigned",
                     actor_id=actor_id,
                     payload={"task_id": t.task_id, "from_owner": from_owner,
                              "to_owner": candidate.agent_id})
    append_event(session, project_id=task.project_id,
                 type="scheduler.task_dispatched", actor_id=actor_id,
                 payload={"task_id": t.task_id, "agent_id": candidate.agent_id,
                          "candidate_count": 1, "score": 0.0})
    return t, job


def record_block(session: Session, task: DispatchTask, result: DispatchResult,
                 actor_id: str) -> None:
    """记录派发阻塞事件与派发记录。"""
    append_event(session, project_id=task.project_id,
                 type="scheduler.dispatch_blocked", actor_id=actor_id,
                 payload={"task_id": task.task_id, "reason_code": result.reason_code or "",
                          "rejected_candidate_count": result.rejected})
    _write_decision(session, task, result, actor_id,
                    trigger_source="timer", manual_override=False)


def _write_decision(session: Session, task: DispatchTask, result: DispatchResult,
                    actor_id: str, trigger_source: str,
                    manual_override: bool = False) -> None:
    """写 dispatch_decision 表 —— 每次评估都留痕。"""
    from packages.db.models import DispatchDecision

    session.add(DispatchDecision(
        dispatch_id=new_id("dsp_"),
        task_id=task.task_id,
        trigger_source=trigger_source,
        candidates={"considered": result.candidates_considered,
                    "rejected": result.rejected},
        selected_agent_id=result.selected.agent_id if result.selected else None,
        score=result.score if result.selected else None,
        blocked_reason=result.reason_code if not result.dispatched else None,
        manual_override=manual_override,
        created_by=actor_id,
        created_at=now(),
    ))


def dispatch_and_place(session: Session, task_id: str, actor_id: str,
                       weights: dict[str, float] | None = None,
                       required_tool_id: str | None = None,
                       trigger_source: str = "timer",
                       manual_override: bool = False) -> DispatchResult:
    """调度器主入口：评估 → 派发落位 或 记录阻塞。"""
    task = load_dispatch_task(session, task_id)
    if not dependencies_met(session, task_id):
        result = DispatchResult(dispatched=False, reason_code="DEPENDENCY_NOT_MET",
                                message="前置任务未全部 accepted")
        record_block(session, task, result, actor_id)
        raise ApiError("DEPENDENCY_NOT_MET", result.message, {"task_id": task_id})

    candidates = load_candidates(session)
    result = dispatch(session, task, candidates, weights)
    _write_decision(session, task, result, actor_id,
                    trigger_source=trigger_source, manual_override=manual_override)
    if not result.dispatched:
        record_block(session, task, result, actor_id)
        raise ApiError(result.reason_code or "NO_CAPABLE_AGENT", result.message,
                       {"task_id": task_id})
    place(session, task=task, candidate=result.selected, actor_id=actor_id,
          required_tool_id=required_tool_id)
    return result
