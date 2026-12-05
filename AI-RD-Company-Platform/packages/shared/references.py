# -*- coding: utf-8 -*-
"""任务入参的跨任务引用解引用（平台级）。

分解时解引用只覆盖**同一批**任务：模型在一批里给出的引用，前置任务
一定在同一批数组里更靠前，所以解得开。

但引用也可能指向**前一批**或**更早的批次**里的任务 —— 需求版本下的
任务不是一批建完的，模型在后续批次里引用早先批次产出的模型是常事。
这层跨批次引用原先无人解：入参里留着 `{"model_ref": "..."}` 形状，
工具拿到的叠层没有层定义，任务必然失败，然后反复返工直到返工上限。

**解引用在派发时做**，不在建任务时做。理由：

- 派发时前置任务已经 accepted，它算出的那份模型是确定的事实 ——
  引用它没有风险。
- 建任务时前置任务可能还没跑，引用无从解起；解不开的引用建任务时
  原样留着（分解层已经这么做了），等到派发时再解一次。
- 派发时解引用是幂等的：解开的入参已经不含引用形状，再解一次不动
  任何东西。

**解不开就不猜。** 引用仍然指向不存在的前置任务或模型时，入参原样
保留，任务照常派发 —— 让工具照原样报错，比平台替模型编一个值诚实。
编出来的值会让分析结果看着有模有样，实际全是错的。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Task, TaskDependency

#: 引用解引用的行为主体。服务身份行事，不代任何人签字。
RESOLVER_ACTOR = "service:resolver"


def upstream_producers(session: Session, task: Task) -> dict[str, dict[str, Any]]:
    """该任务的前置任务入参，按任务键索引。

    前置任务 = 依赖行里被本任务引用的那些（depends_on_task_id 指向
    前置）。递归展开**传递依赖**：A 依赖 B，B 依赖 C，C 算出的模型
    A 也会用。

    键同时登记任务键与去掉版本前缀的短键 —— 模型写的引用可能是
    "decoupled_scan"，也可能是 "RV1-decoupled_scan"。
    """
    from packages.db.models import TaskDependency  # noqa: F401

    producers: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()

    def visit(tid: str) -> None:
        if tid in seen:
            return
        seen.add(tid)
        up = session.get(Task, tid)
        if up is None:
            return
        merged = _merged_view(up)
        if merged:
            producers[up.key] = merged
            short = up.key.split("-", 1)[-1]
            producers.setdefault(short, merged)
        for row in session.execute(
            select(TaskDependency.depends_on_task_id).where(
                TaskDependency.task_id == tid)
        ).scalars():
            visit(row)

    for row in session.execute(
        select(TaskDependency.depends_on_task_id).where(
            TaskDependency.task_id == task.task_id)
    ).scalars():
        visit(row)
    return producers


def _merged_view(task: Task) -> dict[str, Any]:
    """任务的入参视图。

    任务的 inputs 是清单（通常一项），引用解引用作用在单份入参上。
    多项时取第一份字典 —— 工具一次只吃一份参数。
    """
    inputs = task.inputs or []
    if isinstance(inputs, dict):
        return dict(inputs)
    if isinstance(inputs, list):
        for item in inputs:
            if isinstance(item, dict):
                return dict(item)
    return {}


def resolve_task_inputs(session: Session, task: Task) -> tuple[list[Any], list[dict]]:
    """解引用任务的入参。返回 (解引用后的入参, 未解开的引用)。

    入参里不含引用形状时原样返回 —— 幂等。
    """
    from packages.shared.decomposition import _resolve_task_refs

    inputs = task.inputs or []
    if not isinstance(inputs, list):
        return inputs, []

    producers = upstream_producers(session, task)
    if not producers:
        return inputs, []

    resolved_items: list[Any] = []
    unresolved: list[dict] = []
    for item in inputs:
        if not isinstance(item, dict):
            resolved_items.append(item)
            continue
        new_item, problems = _resolve_task_refs(item, producers)
        for problem in problems:
            unresolved.append({"field": item.get("stackup") and "stackup" or "",
                               "reason": problem})
        resolved_items.append(new_item)
    return resolved_items, unresolved


def apply_resolved_inputs(session: Session, task: Task) -> bool:
    """把解引用后的入参写回任务。返回是否发生了改动。

    改动才写 —— 没改动就不动 revision，不制造无谓的版本冲突。
    """
    resolved, unresolved = resolve_task_inputs(session, task)
    if not unresolved and resolved == task.inputs:
        return False
    task.inputs = resolved
    task.revision += 1
    from packages.shared.core import now

    task.updated_at = now()
    session.flush()
    return True


__all__ = ["RESOLVER_ACTOR", "upstream_producers", "resolve_task_inputs",
           "apply_resolved_inputs"]
