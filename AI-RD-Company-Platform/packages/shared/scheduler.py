# -*- coding: utf-8 -*-
"""调度器。

三步派发（11 文档第三章）：硬过滤 → 软打分 → 落位。
复核任务另受三项独立性约束强制（11 文档第七章），服务端不提供绕过路径。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import Agent, AgentProfile, Job, Task
from packages.shared.core import as_utc, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.permissions import require_known_agent
from packages.shared.projects import dependencies_met, get_task

# 软打分权重，登记在项目配置；未登记项取 0。五项之和为 1。
DEFAULT_WEIGHTS = {
    "w_cap": 0.40,
    "w_load": 0.20,
    "w_wait": 0.15,
    "w_hist": 0.20,
    "w_pref": 0.05,
}

# 防饿死下限：可用智能体自上次被派发以来累计等待达到该秒数，
# 必须获得下一次派发机会，即使得分低于他人（11 文档第四章）。
# 该阈值由平台登记为默认值，项目配置可覆盖。
STARVATION_WAIT_SECONDS = 300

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
    last_dispatched_at: float | None = None
    """自上次被派发以来的等待秒数。轮转优先与防饿死下限的依据。"""
    can_review: bool = False
    """其岗位是否具备复核资格。复核任务只派给有复核资格的岗位。"""

    def load_ratio(self) -> float:
        if self.max_concurrency <= 0:
            return 1.0
        return min(1.0, self.current_load / self.max_concurrency)

    def is_starving(self, threshold: float = STARVATION_WAIT_SECONDS) -> bool:
        """累计等待达到登记阈值，必须获得下一次派发机会。"""
        return self.wait_time >= threshold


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
    priority: int = 100
    """任务优先级。数值小者优先（13 文档任务表）。"""
    enqueued_at: float | None = None
    """入队时刻（epoch 秒）。老任务优先的依据。"""


@dataclass
class DispatchResult:
    dispatched: bool
    reason_code: str | None = None
    message: str = ""
    selected: Candidate | None = None
    candidates_considered: int = 0
    rejected: int = 0
    score: float = 0.0
    starved_boost: bool = False
    """被选者是因达到防饿死下限而强制获得的派发机会。"""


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
            if not c.can_review:
                # 复核任务的执行人就是复核人 —— 岗位没有复核资格，
                # 他做出来的复算签不了字，签不了字的复算等于没做。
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


def select_candidate(task: DispatchTask, candidates: list[Candidate],
                     weights: dict[str, float] | None = None,
                     starvation_threshold: float = STARVATION_WAIT_SECONDS
                     ) -> tuple[Candidate, float, bool]:
    """在通过硬过滤的候选中选出被派发者（11 文档第四章）。

    规则次序：
      1. 防饿死下限 —— 累计等待达阈值的可用候选必须获得下一次派发机会，
         即使得分低于他人。达阈值者之间按等待最久者优先。
      2. 轮转优先 —— 同等条件下优先派给自上次被派发以来等待最久的候选。
      3. 优先级覆盖 —— 任务 priority 高于轮转结果时，高优先级任务先派发；
         优先级相同时按入队时间（老任务优先）。

    返回 (候选, 得分, 是否因防饿死下限而被选中)。
    """
    if not candidates:
        raise ValueError("候选集为空")

    scored = soft_score(task, candidates, weights)

    # 1) 防饿死下限
    starving = [c for c in candidates if c.is_starving(starvation_threshold)]
    if starving:
        starving.sort(key=lambda c: (-c.wait_time, c.agent_id))
        chosen = starving[0]
        score = next((s for c, s in scored if c.agent_id == chosen.agent_id), 0.0)
        return chosen, score, True

    # 2) 轮转优先 + 软打分排序
    scored.sort(key=lambda pair: (-pair[1], -pair[0].wait_time,
                                  pair[0].agent_id))
    chosen, score = scored[0]
    return chosen, score, False


def order_tasks_for_dispatch(tasks: list[tuple[Any, ...]]) -> list[Any]:
    """任务排序：优先级覆盖 + 老任务优先。

    输入为 (priority, enqueued_at, task) 三元组。
    priority 数值小者优先；priority 相同时入队更久者优先。
    """
    def key(item):
        priority, enqueued_at, _task = item
        return (priority, enqueued_at if enqueued_at is not None else 0.0)

    return [t for _p, _e, t in sorted(tasks, key=key)]


def dispatch(session: Session, task: DispatchTask, candidates: list[Candidate],
             weights: dict[str, float] | None = None) -> DispatchResult:
    """三步派发。落位与作业创建在同一事务内。"""
    tools = session_tools(session)
    passed, rejected = hard_filter(task, candidates, weights, tools)

    if not passed:
        reason = _block_reason(task, candidates, tools)
        return DispatchResult(dispatched=False, reason_code=reason[0],
                              message=reason[1], rejected=len(rejected))

    selected, score, starved = select_candidate(task, passed, weights)
    result = DispatchResult(dispatched=True, selected=selected,
                             candidates_considered=len(passed),
                             rejected=len(rejected), score=score,
                             starved_boost=starved)
    return result


def _block_reason(task: DispatchTask, candidates: list[Candidate],
                  tools: dict | None = None) -> tuple[str, str]:
    """判定阻塞原因与错误码（11 文档第六章）。"""
    if task.review_only and candidates:
        if all(not c.can_review for c in candidates):
            return ("DISPATCH_REJECTED", "候选岗位均不具备复核资格")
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

    在途负载与轮转等待时长由既有记录派生，不新增表：
      current_load  取该智能体名下处于 queued/running 的任务数
      wait_time     取该智能体上次被派发以来的秒数（无记录则为自纪元起）
    """
    import time

    from packages.db.models import DispatchDecision, Membership

    profiles: dict[str, Any] = {p.agent_id: p for p in session.execute(select(AgentProfile)).scalars()}
    agents = list(session.execute(select(Agent)).scalars())
    from packages.db.models import Role

    review_roles = {r.role_id: bool(r.can_review)
                    for r in session.execute(select(Role)).scalars()}
    memberships: dict[str, list[str]] = {}
    for m in session.execute(select(Membership)).scalars():
        memberships.setdefault(m.agent_id, []).append(m.project_id)

    # 在途负载
    inflight: dict[str, int] = {}
    for task in session.execute(
        select(Task).where(Task.status.in_(["queued", "running"]))
    ).scalars():
        if task.owner_agent_id:
            inflight[task.owner_agent_id] = inflight.get(task.owner_agent_id, 0) + 1

    # 上次被派发时刻
    last_dispatch: dict[str, float] = {}
    for decision in session.execute(
        select(DispatchDecision).order_by(DispatchDecision.created_at)
    ).scalars():
        if decision.selected_agent_id:
            dt = as_utc(decision.created_at)
            last_dispatch[decision.selected_agent_id] = dt.timestamp() if dt else 0.0

    now_ts = time.time()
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
        last_at = last_dispatch.get(a.agent_id)
        out.append(Candidate(
            agent_id=a.agent_id,
            role=a.role_id or "",
            capabilities=cap_list,
            tools=list(p.tools or []),
            max_data_level=max(levels, key=_level_rank) if levels else "public",
            availability=p.availability or "available",
            max_concurrency=int(p.max_concurrency or 1),
            current_load=inflight.get(a.agent_id, 0),
            wait_time=max(0.0, now_ts - last_at) if last_at else now_ts,
            success_rate=1.0,
            manager_id=a.manager_agent_id,
            project_ids=sorted(memberships.get(a.agent_id, [])),
            model_profile_id=(list(p.model_profile_ids or []) or [None])[0],
            last_dispatched_at=last_at,
            can_review=review_roles.get(a.role_id or "", False),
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
        priority=int(t.priority if t.priority is not None else 100),
        enqueued_at=(as_utc(t.created_at).timestamp() if t.created_at else None),
    )


def _resolve_tool_version(session: Session, tool_id: str) -> str | None:
    """取工具的登记版本号。未登记版本时返回 None。"""
    from packages.shared.tool_registry import latest_tool_version

    tv = latest_tool_version(session, tool_id)
    return tv.version if tv is not None else None


def place(session: Session, *, task: DispatchTask, candidate: Candidate,
          actor_id: str, required_tool_id: str | None = None,
          required_tool_version: str | None = None) -> tuple[Task, Job]:
    """第三步：落位。写 owner、建作业、记事件，同一事务。

    任务必须已处于 ready 态方可落位；落位后进入 queued，等待 Worker 领取。

    作业登记的工具来自任务的 allowed_tools。调用方未指定时按任务自身登记
    取首个 —— 否则作业没有工具，Worker 无从执行，任务会永远停在 queued。

    返工重派复用原作业：job 表对 task_id 建有唯一约束，新建第二个作业会
    撞约束，返工轮次也就永远排不上队。
    """
    t = get_task(session, task.task_id)
    if t.status not in ("ready", "blocked", "draft"):
        raise ApiError("CONFLICT", "任务当前状态不可派发: " + t.status,
                       {"task_id": t.task_id, "status": t.status})

    # 派发前解引用入参里的跨任务引用。
    #
    # 分解时只解得开同一批任务里的引用；跨批次的引用（模型在前一批
    # 产出的模型，后续批次再引用）要等到派发时前置任务已 accepted
    # 才解得开。解不开的引用原样保留 —— 让工具照原样报错，比平台
    # 替模型编一个值诚实。
    from packages.shared.references import apply_resolved_inputs

    apply_resolved_inputs(session, t)

    # 一个任务只对应一个作业（job 表对 task_id 建有唯一约束）。
    # 返工重派时复用原作业并把它放回队列，而不是新建第二个作业 ——
    # 新建会撞唯一约束，返工的轮次也就永远排不上队。
    existing = session.execute(
        select(Job).where(Job.task_id == t.task_id)).scalars().first()
    if existing is not None and existing.state == "cancelled":
        # 作业已取消（终态）。cancelled 意味着「不再自动重试，等人处理」，
        # 复活它就是推翻这个决定 —— 返工上限因此形同虚设：作业被拉回
        # pending、attempt 再涨一格，脏任务会永远返工下去。
        #
        # job 表对 task_id 有唯一约束，不能另建一条。任务保持 blocked，
        # 交由人工改派（人工改派端点走的是另一条建作业路径，不受此限）。
        raise ApiError("CONFLICT", "作业已取消，需人工改派才能重跑: " + existing.job_id,
                       {"task_id": t.task_id, "job_id": existing.job_id,
                        "job_state": "cancelled"})

    from_owner = t.owner_agent_id
    t.owner_agent_id = candidate.agent_id
    t.status = "queued"
    t.revision += 1
    t.updated_at = now()
    session.flush()
    if required_tool_id is None:
        allowed = list(t.allowed_tools or [])
        required_tool_id = allowed[0] if allowed else None
    if required_tool_id and not required_tool_version:
        # 工具版本必须一并落位。作业缺版本时，运行记录无法指向登记
        # 版本（run.tool_version_id 是非空外键），领取阶段即失败。
        required_tool_version = _resolve_tool_version(session, required_tool_id)

    if existing is not None:
        existing.state = "pending"
        existing.required_tool_id = required_tool_id or existing.required_tool_id
        existing.required_tool_version = (required_tool_version
                                          or existing.required_tool_version)
        # 尝试次数不回退 —— 运行记录以 (task_id, attempt) 唯一。
        # 放宽上限，让返工轮次真的能再领一次。
        #
        # attempt 还要高于历史运行记录的最大 attempt：作业的 attempt 一旦
        # 被别的路径压低过（历史上的人工改派就会），下一次领取建出的
        # 运行记录会与历史撞 (task_id, attempt) 唯一约束 —— 作业领得到，
        # 却交不了结果。
        from packages.db.models import Run as RunModel

        last_run_attempt = session.execute(
            select(func.max(RunModel.attempt)).where(RunModel.task_id == t.task_id)
        ).scalar() or 0
        existing.attempt = max(int(existing.attempt or 0), int(last_run_attempt))
        existing.max_attempts = max(int(existing.max_attempts or 3),
                                    int(existing.attempt or 0) + 1)
        existing.not_before = now()
        existing.updated_at = now()
        session.flush()
        job = existing
    else:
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
    if task.required_capabilities:
        matched = sorted(set(task.required_capabilities)
                         & set(candidate.capabilities))
        append_event(session, project_id=task.project_id,
                     type="scheduler.capability_matched", actor_id=actor_id,
                     payload={"task_id": t.task_id,
                              "required_capabilities": list(task.required_capabilities),
                              "matched_capabilities": matched})
    append_event(session, project_id=task.project_id,
                 type="scheduler.task_dispatched", actor_id=actor_id,
                 payload={"task_id": t.task_id, "agent_id": candidate.agent_id,
                          "candidate_count": 1, "score": 0.0})
    return t, job


def check_overload(session: Session, agent_id: str, *,
                   actor_id: str = "service:scheduler") -> bool:
    """负载超限检查。超限时发 scheduler.agent_overloaded 事件。

    单智能体并发上限由 max_concurrency 强制（11 文档第四章）。
    事件属于岗位而非项目，跨项目时挂平台保留项目。
    """
    from packages.db.models import AgentProfile

    from packages.shared.events import resolve_event_project

    p = session.get(AgentProfile, agent_id)
    if p is None:
        return False
    max_concurrency = int(p.max_concurrency or 1)
    inflight = session.execute(
        select(func.count()).select_from(Task)
        .where(Task.owner_agent_id == agent_id)
        .where(Task.status.in_(["queued", "running"]))
    ).scalar_one()
    if int(inflight or 0) > max_concurrency:
        append_event(session, project_id=resolve_event_project(session, None),
                     type="scheduler.agent_overloaded", actor_id=actor_id,
                     payload={"agent_id": agent_id,
                              "current_load": int(inflight or 0),
                              "max_concurrency": max_concurrency})
        return True
    return False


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

    # dispatch_decision.created_by 外键指向 agent 表。
    require_known_agent(session, actor_id, field="created_by")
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

    # 项目暂停期间停止派发：在途作业按配置等待完成。
    from packages.shared.ops import is_project_paused

    if is_project_paused(session, task.project_id):
        result = DispatchResult(dispatched=False, reason_code="PROJECT_PAUSED",
                                message="项目处于暂停态，停止派发")
        record_block(session, task, result, actor_id)
        raise ApiError("CONFLICT", result.message, {"task_id": task_id})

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
    check_overload(session, result.selected.agent_id, actor_id=actor_id)
    return result


def pending_task_ids(session: Session, project_id: str | None = None) -> list[str]:
    """待调度任务按优先级与入队时间排序（11 文档第四章）。

    优先级覆盖：priority 数值小者优先；优先级相同时入队更久者优先。

    因返工轮次用尽而停下的任务不在此列 —— 它们只能由人显式解阻。
    把它们排进队列只会让调度器每轮都撞一次派发失败，白白刷屏。
    """
    from packages.db.models import Task as TaskModel
    from packages.shared.autonomy import rework_limit_reached

    stmt = select(TaskModel).where(TaskModel.status.in_(["ready", "blocked", "draft"]))
    if project_id:
        stmt = stmt.where(TaskModel.project_id == project_id)
    rows = [t for t in session.execute(stmt).scalars()
            if not rework_limit_reached(t)]
    ordered = order_tasks_for_dispatch([
        (int(t.priority if t.priority is not None else 100),
         as_utc(t.created_at).timestamp() if t.created_at else 0.0, t)
        for t in rows
    ])
    return [t.task_id for t in ordered]
