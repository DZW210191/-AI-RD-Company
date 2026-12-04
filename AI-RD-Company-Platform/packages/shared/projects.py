# -*- coding: utf-8 -*-
"""项目与任务服务。

实现 06 契约中的项目、方向、需求版本、验收项、任务、依赖端点，
并遵守 02 的状态机、乐观并发与权限边界。
"""
from __future__ import annotations

import datetime
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import (
    AcceptanceCriterion,
    Direction,
    Membership,
    Project,
    RequirementVersion,
    Task,
    TaskCriterion,
    TaskDependency,
)
from packages.shared.core import new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.permissions import require_known_agent
from packages.shared.state_machine import (
    PROJECT_TRANSITIONS,
    TASK_TRANSITIONS,
    TransitionError,
    check_transition,
    detect_cycle,
)

ORG_ID = "org_1"

# 平台保留项目：跨项目事件（跨项目记忆、平台级模型调用）的归属锚点。
# 事件表的 project_id 非空且带外键，(project_id, seq) 在项目内唯一，
# 因此跨项目事件需要一个真实项目承载，而不是空值或占位串。
# 该项目不参与业务列表展示，也不作为交付对象。
PLATFORM_PROJECT_ID = "p_platform"

# 项目默认成员：项目经理、通信工程师、独立复核人，以及已激活学科的
# 执行工程师。
#
# 后三位的必要性：派发层的硬过滤会检查「任务所在项目的成员里有没有
# 人能做这件事」，跨项目的人一律排除。十个学科全部激活后，这些学科
# 的工具在不在项目成员里直接决定任务派不派得出去 —— 不加就是
# 「工具已接入但永远派不了」。
DEFAULT_MEMBERS = [
    ("agent:pm", "role_pm"),
    ("agent:comm", "role_comm"),
    ("agent:reviewer", "role_reviewer"),
    ("agent:chip_sde", "role_hardware"),
    ("agent:chip_hw", "role_hardware"),
    ("agent:ai_ml", "role_ai"),
    ("agent:ai_eval", "role_ai"),
    ("agent:phys_sim", "role_physicist"),
    ("agent:chem_info", "role_chemist"),
]


# ---------- 项目 ----------
def create_project(session: Session, *, name: str, domain: str, target_os: str,
                   budget: dict[str, Any], created_by: str,
                   deadline: datetime.datetime | None = None,
                   acceptance: list[dict] | None = None) -> Project:
    amount = float(budget.get("amount", 0) or 0)
    # project.created_by 外键指向 agent 表：发起人不在册就是 FK 违约。
    require_known_agent(session, created_by, field="created_by")
    project = Project(
        project_id=new_id("p_"),
        name=name,
        domain=domain,
        target_os=target_os,
        status="planning",
        budget_amount=amount,
        budget_used=0,
        deadline=deadline,
        owner_org_id=ORG_ID,
        revision=1,
        created_by=created_by,
        created_at=now(),
        updated_at=now(),
    )
    session.add(project)
    session.flush()

    # 项目成员关系：默认授予执行与复核岗位，组织是能力载体而非硬隔离边界。
    for agent_id, role_id in DEFAULT_MEMBERS:
        session.add(Membership(
            membership_id=new_id("mem_"), project_id=project.project_id,
            agent_id=agent_id, role_id=role_id, joined_at=now()))

    append_event(session, project_id=project.project_id, type="project.created",
                 actor_id=created_by,
                 payload={"project_id": project.project_id, "name": name,
                          "domain": domain, "budget": budget})
    return project


def ensure_platform_project(session: Session) -> Project:
    """确保平台保留项目存在。

    跨项目记忆与平台级模型调用产生的事件不属于任何业务项目，
    但事件表的 project_id 非空且带外键，必须挂在一个真实项目下。
    该项目不对外展示，只作为跨项目事件的归属锚点。
    """
    project = session.get(Project, PLATFORM_PROJECT_ID)
    if project is not None:
        return project
    project = Project(
        project_id=PLATFORM_PROJECT_ID,
        name="平台保留项目（跨项目事件归属）",
        domain="跨学科",
        target_os="platform",
        status="planning",
        budget_amount=0,
        budget_used=0,
        owner_org_id=ORG_ID,
        revision=1,
        created_by="service:scheduler",
        created_at=now(),
        updated_at=now(),
    )
    session.add(project)
    session.flush()
    return project


def get_project(session: Session, project_id: str) -> Project:
    p = session.get(Project, project_id)
    if p is None:
        raise ApiError("NOT_FOUND", "项目不存在: " + project_id)
    return p


def list_projects(session: Session, status: str | None = None,
                  limit: int = 50) -> list[Project]:
    stmt = select(Project)
    if status:
        stmt = stmt.where(Project.status == status)
    stmt = stmt.order_by(Project.created_at.desc()).limit(limit)
    return list(session.execute(stmt).scalars())


def change_project_status(session: Session, project_id: str, to_status: str,
                          actor_id: str, reason: str | None = None,
                          expected_revision: int | None = None) -> Project:
    p = get_project(session, project_id)
    if expected_revision is not None and p.revision != expected_revision:
        raise ApiError("REVISION_CONFLICT", "项目已被他人修改",
                       {"current_revision": p.revision})
    try:
        check_transition("project", PROJECT_TRANSITIONS, p.status, to_status, reason)
    except TransitionError as exc:
        raise ApiError("CONFLICT", exc.reason,
                       {"from": exc.from_status, "to": exc.to_status}) from exc
    from_status = p.status
    p.status = to_status
    p.revision += 1
    p.updated_at = now()
    session.flush()
    append_event(session, project_id=project_id, type="project.status_changed",
                 actor_id=actor_id,
                 payload={"from": from_status, "to": to_status,
                          "reason": reason or "", "actor_id": actor_id})
    return p


# ---------- CEO 指令 ----------
def submit_direction(session: Session, *, project_id: str, instruction: str,
                     actor_id: str, target_os: str, delivery_format: list[str],
                     budget: dict[str, Any], deadline: datetime.datetime | None = None,
                     attachments: list[str] | None = None) -> Direction:
    get_project(session, project_id)
    d = Direction(
        direction_id=new_id("dir_"),
        project_id=project_id,
        instruction_digest=_digest(instruction),
        instruction_ref="memory/direction/" + new_id(""),
        attachment_ids=attachments or [],
        target_os=target_os,
        # delivery_format 是 text 列。列表直接塞进去在 SQLite 上会报
        # 「type 'list' is not supported」—— 提交指令这条路此前根本走不通。
        delivery_format=json.dumps(list(delivery_format or []),
                                   ensure_ascii=False),
        budget=float(budget.get("amount", 0) or 0),
        deadline=deadline,
        status="submitted",
        created_at=now(),
    )
    session.add(d)
    session.flush()
    return d


def delivery_formats(direction: Direction) -> list[str]:
    """读回交付格式。列里存的是 JSON 文本。"""
    raw = direction.delivery_format or ""
    if isinstance(raw, list):
        return [str(x) for x in raw]
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(x) for x in parsed] if isinstance(parsed, list) else []


# ---------- 需求版本 ----------
def _check_tolerances(acceptance_criteria: list[dict]) -> list[dict]:
    """校验验收标准的容差并补齐登记项引用。

    返回补齐过 tolerance_ref 的验收标准副本（原字典不动）。

    - 验收标准里出现了未登记的容差数字 → 拒绝冻结。
    - 没有显式引用登记项的 → 记为默认登记项，不留空。

    「没有登记项引用的验收项」不能放过：复核阶段按登记值判定，
    没有引用就没有可判定的容差，08 文档对这类项一律视为未通过。
    """
    from packages.shared.tolerance import (
        DEFAULT_TOLERANCE_REF,
        check_criteria,
        registry_payload,
    )

    criteria = [dict(c) for c in acceptance_criteria if isinstance(c, dict)]
    findings = check_criteria(criteria)
    if findings:
        raise ApiError("VALIDATION_FAILED",
                       "验收标准中的容差数值不在登记表内",
                       {"findings": findings})
    for c in criteria:
        ref = str(c.get("tolerance_ref") or "").strip()
        c["tolerance_ref"] = ref if ref else DEFAULT_TOLERANCE_REF
    return criteria


def _constraints_with_registry(constraints: Any) -> dict[str, Any]:
    """把容差登记表并进需求版本的 constraints。

    容差随需求版本冻结 —— 复核阶段按这里登记的值判定，
    而不是按复核人当时的想法。
    """
    from packages.shared.tolerance import registry_payload

    out = dict(constraints) if isinstance(constraints, dict) else {}
    out["tolerance_registry"] = registry_payload()
    return out


def freeze_requirement(session: Session, *, project_id: str, actor_id: str,
                       deliverables: list[dict], constraints: dict | None = None,
                       acceptance_criteria: list[dict],
                       base_version: str | None = None,
                       intent_summary: str = "") -> RequirementVersion:
    get_project(session, project_id)

    # 容差必须落在登记表内，且验收项须带登记项引用。
    #
    # 08 文档第三章：「容差值在立项时登记，随需求版本冻结。复核人按登记值
    # 判定，未登记的项一律视为未通过。」容差校验放在这里（两条冻结路径
    # 的共同入口），而不是只在需求理解路径里 —— 否则 PM 直接冻结一条
    # 未登记容差的验收标准就能把它带进交付链，而复核阶段无从判定。
    criteria = _check_tolerances(acceptance_criteria)

    if base_version:
        base = session.get(RequirementVersion, base_version)
        if base is None:
            raise ApiError("NOT_FOUND", "基线需求版本不存在: " + base_version)
        if base.project_id != project_id:
            raise ApiError("VALIDATION_FAILED", "基线版本不属于该项目")
    else:
        latest = session.execute(
            select(RequirementVersion).where(RequirementVersion.project_id == project_id)
            .order_by(RequirementVersion.version_no.desc()).limit(1)
        ).scalar_one_or_none()
        if latest is not None:
            raise ApiError("CONFLICT", "项目已有需求版本，需指定 base_version",
                           {"current": latest.requirement_version_id})

    version_no = _next_version_no(session, project_id)

    rv = RequirementVersion(
        requirement_version_id=new_id("rv_"),
        project_id=project_id,
        version_no=version_no,
        base_version_id=base_version,
        intent_summary=intent_summary or "需求版本 %d" % version_no,
        deliverables=deliverables,
        constraints=_constraints_with_registry(constraints),
        confidence_by_dimension={},
        assumptions={},
        status="frozen",
        frozen_at=now(),
        created_at=now(),
    )
    session.add(rv)
    session.flush()

    criterion_ids = []
    for i, c in enumerate(criteria, start=1):
        crit = AcceptanceCriterion(
            criterion_id=new_id("ac_"),
            requirement_version_id=rv.requirement_version_id,
            criterion_no=i,
            description=c.get("criterion_key", "验收项 %d" % i),
            target_environment=c.get("target_environment", "clean-room"),
            expected=c.get("expected", ""),
            procedure=c.get("procedure", ""),
            mandatory=bool(c.get("mandatory", True)),
            verification_level=c.get("verification_level"),
            tolerance_ref=c.get("tolerance_ref"),
            owner_agent_id=None,
            status="active",
            revision=1,
            created_at=now(),
        )
        session.add(crit)
        session.flush()
        criterion_ids.append(crit.criterion_id)

    append_event(session, project_id=project_id, type="requirement.frozen",
                 actor_id=actor_id,
                 payload={"requirement_version_id": rv.requirement_version_id,
                          "criterion_ids": criterion_ids,
                          "base_version": base_version})
    return rv


def _next_version_no(session: Session, project_id: str) -> int:
    from sqlalchemy import func

    latest = session.execute(
        select(func.max(RequirementVersion.version_no))
        .where(RequirementVersion.project_id == project_id)
    ).scalar()
    return int(latest or 0) + 1


# ---------- 任务 ----------
def create_task(session: Session, *, project_id: str, actor_id: str, key: str,
                title: str, requirement_version_id: str | None = None,
                parent_id: str | None = None, owner_id: str | None = None,
                inputs: list[dict] | None = None, outputs: list[dict] | None = None,
                depends_on: list[str] | None = None, criterion_ids: list[str] | None = None,
                priority: int = 100, required_capabilities: list[str] | None = None,
                required_tools: list[str] | None = None,
                required_data_level: str = "public",
                review_only: bool = False,
                producer_agent_id: str | None = None,
                prefer_role: str | None = None) -> Task:
    get_project(session, project_id)

    existing = session.execute(
        select(Task).where(Task.project_id == project_id, Task.key == key)
    ).scalar_one_or_none()
    if existing is not None:
        raise ApiError("CONFLICT", "任务键在项目内已存在: " + key)

    if not requirement_version_id:
        raise ApiError("VALIDATION_FAILED",
                       "缺少 requirement_version_id，任务必须挂在一个已冻结的需求版本上",
                       {"project_id": project_id})

    deps = list(depends_on or [])
    # 指向 agent 表的外键列必须先校验主体在册：写一个不在册的标识，
    # 落库时就是 FOREIGN KEY constraint failed —— 一次普通的写请求变 500。
    require_known_agent(session, owner_id, field="owner_id")
    require_known_agent(session, producer_agent_id, field="producer_agent_id")
    task_id = new_id("t_")
    _check_dependency_acyclic(session, project_id, deps, new_task_id=task_id)

    task = Task(
        task_id=task_id,
        project_id=project_id,
        requirement_version_id=requirement_version_id,
        key=key,
        parent_task_id=parent_id,
        owner_agent_id=owner_id,
        title=title,
        status="draft",
        priority=priority,
        inputs=inputs or [],
        outputs=outputs or [],
        required_capabilities=required_capabilities or [],
        allowed_tools=required_tools or [],
        allowed_data_levels=[required_data_level],
        review_only=review_only,
        producer_agent_id=producer_agent_id,
        prefer_role=prefer_role,
        block_reason=None,
        revision=1,
        created_at=now(),
        updated_at=now(),
    )
    session.add(task)
    session.flush()

    for dep_id in deps:
        session.add(TaskDependency(
            dependency_id=new_id("dep_"), task_id=task.task_id,
            depends_on_task_id=dep_id, kind="finish_to_start", created_at=now()))

    for cid in criterion_ids or []:
        session.add(TaskCriterion(task_id=task.task_id, criterion_id=cid))
    session.flush()

    append_event(session, project_id=project_id, type="task.created", actor_id=actor_id,
                 payload={"task_id": task.task_id, "parent_id": parent_id,
                          "owner_id": owner_id, "criterion_ids": criterion_ids or [],
                          "depends_on": deps})
    return task


def get_task(session: Session, task_id: str) -> Task:
    t = session.get(Task, task_id)
    if t is None:
        raise ApiError("NOT_FOUND", "任务不存在: " + task_id)
    return t


def transition_task(session: Session, *, task_id: str, to_status: str,
                    expected_revision: int, actor_id: str,
                    reason: str | None = None,
                    evidence_refs: list[dict] | None = None) -> Task:
    """受控状态变更。乐观并发 + 状态机双校验。"""
    t = get_task(session, task_id)
    if t.revision != expected_revision:
        raise ApiError("REVISION_CONFLICT", "任务已被他人修改",
                       {"current_revision": t.revision})
    try:
        check_transition("task", TASK_TRANSITIONS, t.status, to_status, reason)
    except TransitionError as exc:
        raise ApiError("CONFLICT", exc.reason,
                       {"from": exc.from_status, "to": exc.to_status}) from exc

    from_status = t.status
    t.status = to_status
    t.revision += 1
    t.updated_at = now()
    t.block_reason = reason if to_status == "blocked" else t.block_reason
    session.flush()

    event_type = {
        "blocked": "task.blocked",
        "accepted": "task.accepted",
        "rework": "task.review_failed",
    }.get(to_status, "task.transitioned")
    payload = {"task_id": task_id, "from": from_status, "to": to_status,
               "reason": reason or "", "revision": t.revision}
    if event_type == "task.blocked":
        payload["blocking_task_ids"] = _blocking_tasks(session, task_id)
        payload["owner_id"] = t.owner_agent_id
        payload["escalation_level"] = 1
    elif event_type == "task.review_failed":
        payload["review_id"] = None
        payload["failed_criterion_ids"] = []
        payload["owner_id"] = t.owner_agent_id
        payload["retest_scope"] = []
    elif event_type == "task.accepted":
        payload["review_id"] = None
        payload["requirement_version_id"] = t.requirement_version_id
    if evidence_refs:
        payload["evidence_refs"] = evidence_refs
    append_event(session, project_id=t.project_id, type=event_type,
                 actor_id=actor_id, payload=payload)
    return t


def _blocking_tasks(session: Session, task_id: str) -> list[str]:
    deps = session.execute(
        select(TaskDependency).where(TaskDependency.task_id == task_id)
    ).scalars().all()
    blockers = []
    for d in deps:
        up = session.get(Task, d.depends_on_task_id)
        if up is not None and up.status != "accepted":
            blockers.append(up.task_id)
    return blockers


def dependencies_met(session: Session, task_id: str) -> bool:
    """前置任务是否全部 accepted。"""
    deps = session.execute(
        select(TaskDependency).where(TaskDependency.task_id == task_id)
    ).scalars().all()
    for d in deps:
        up = session.get(Task, d.depends_on_task_id)
        if up is None or up.status != "accepted":
            return False
    return True


def _check_dependency_acyclic(session: Session, project_id: str,
                               new_deps: list[str], new_task_id: str | None = None
                               ) -> None:
    """写入前做环检测，命中返回 422 DEPENDENCY_CYCLE。

    new_task_id 是本次待写入任务的标识。把它作为图的起点纳入检测，
    否则「新任务依赖 B，B 依赖新任务」这类环无法被发现。
    """
    rows = session.execute(
        select(TaskDependency.task_id, TaskDependency.depends_on_task_id)
        .join(Task, Task.task_id == TaskDependency.task_id)
        .where(Task.project_id == project_id)
    ).all()
    edges: dict[str, list[str]] = {}
    for tid, dep in rows:
        edges.setdefault(tid, []).append(dep)
    for d in new_deps:
        edges.setdefault(d, [])
    if new_task_id:
        edges.setdefault(new_task_id, []).extend(new_deps)
    cycle = detect_cycle(edges)
    if cycle:
        raise ApiError("DEPENDENCY_CYCLE", "依赖关系存在环: " + " -> ".join(cycle),
                       {"cycle": cycle})


def _digest(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()
