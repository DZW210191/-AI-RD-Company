# -*- coding: utf-8 -*-
"""工具计算成本折算与预算记账。

**为什么需要这个模块**

`project.budget_used` 此前只记模型 token 成本（`model_client.py` 的
`_estimate_cost`）。但公司里花钱的不止模型 —— 定点前端跑 20 万点定点
仿真、检索评测跑全库检索、消融评估跑 5 折 × 5 种子，这些都占 CPU、
占内存、占时间。预算只看见模型账单，就看不见真正的成本来源。

**折算口径**

工具成本按「占用资源 × 持续时间」折算成抽象额度（抽象成本单位，
下称 credit）：

    credit = cpu_core × (duration_ms / 1000) × COST_PER_CPU_SECOND
           + memory_mb / 1024 × (duration_ms / 1000) × COST_PER_GB_SECOND

系数由环境变量配置，默认值取一个可解释的基准：1 个 CPU 核跑 1 秒
记 0.001 credit，1 GB 内存占用 1 秒记 0.0001 credit。两个系数分开配，
因为「算得慢」和「占内存大」是两种不同的资源浪费。

**为什么不用 token 计价**

工具产出没有 token 计量。唯一可比的量是「占了多少资源、占了多久」，
而 `Run.duration_ms` 与 `Tool.resource_limits` 已经在库里了 —— 用现成
的、可核对的事实折算，比再造一套估算模型诚实。

**记账时点**

记账发生在运行结果提交时（`submit_run`），与模型记账同一位置逻辑：
先累加 `project.budget_used`，再调 `enforce_budget` 复核额度，超限即
发 `project.budget_exceeded` 并暂停在途作业。

**失败运行也计费**

失败运行同样占了 CPU 和内存 —— 返工的代价正是预算要反映的东西。
只记成功运行的话，返工就变成了免费午餐。
"""
from __future__ import annotations

import os

from sqlalchemy.orm import Session

#: 1 个 CPU 核占用 1 秒的抽象成本。默认 0.001 credit。
DEFAULT_COST_PER_CPU_SECOND = 0.001
#: 1 GB 内存占用 1 秒的抽象成本。默认 0.0001 credit。
DEFAULT_COST_PER_GB_SECOND = 0.0001


def _per_cpu_second() -> float:
    return float(os.environ.get("TOOL_COST_PER_CPU_SECOND",
                                DEFAULT_COST_PER_CPU_SECOND) or 0)


def _per_gb_second() -> float:
    return float(os.environ.get("TOOL_COST_PER_GB_SECOND",
                                DEFAULT_COST_PER_GB_SECOND) or 0)


def estimate_tool_cost(duration_ms: int | None, cpu: int | None,
                       memory_mb: int | None) -> float:
    """折算一次工具运行的抽象成本。

    时长或资源上限缺失时返回 0 —— 折不出来就不猜。运行记录缺 duration_ms
    说明这次运行没跑完（进程崩了），强行按 0 计会把崩掉的运行算成免费。
    """
    if not duration_ms or duration_ms <= 0:
        return 0.0
    seconds = duration_ms / 1000.0
    cores = max(0.0, float(cpu or 0))
    gb = max(0.0, float(memory_mb or 0)) / 1024.0
    cost = cores * seconds * _per_cpu_second() + gb * seconds * _per_gb_second()
    return round(cost, 6)


def tool_resource_limits(session: Session, tool_id: str) -> tuple[int, int]:
    """取工具登记的资源上限（cpu 核数、内存 MB）。

    登记册里的 `resource_limits` 是 {"cpu", "memory_mb", "timeout_seconds"}。
    登记缺失时返回 (0, 0) —— 没有登记就没有上限可折。
    """
    from packages.db.models import Tool
    from sqlalchemy import select

    tool = session.execute(
        select(Tool).where(Tool.tool_id == tool_id)).scalar_one_or_none()
    if tool is None:
        return (0, 0)
    limits = tool.resource_limits if isinstance(tool.resource_limits, dict) else {}
    try:
        cpu = int(limits.get("cpu") or 0)
    except (TypeError, ValueError):
        cpu = 0
    try:
        memory = int(limits.get("memory_mb") or 0)
    except (TypeError, ValueError):
        memory = 0
    return (cpu, memory)


def charge_tool_run(session: Session, *, project_id: str | None,
                    tool_id: str, duration_ms: int | None) -> float:
    """把一次工具运行的成本记进项目预算，返回本次计入的额度。

    项目不存在或未设预算额度时返回 0（未设额度不构成成本，也不构成
    超限）。记账后立即复核额度 —— 超限由 `enforce_budget` 统一处理。
    """
    if not project_id:
        return 0.0
    from packages.db.models import Project

    project = session.get(Project, project_id)
    if project is None:
        return 0.0
    cpu, memory = tool_resource_limits(session, tool_id)
    cost = estimate_tool_cost(duration_ms, cpu, memory)
    if cost <= 0:
        return 0.0
    project.budget_used = float(project.budget_used or 0) + cost
    session.flush()

    from packages.shared.ops import enforce_budget

    enforce_budget(session, project_id, projected=0.0, actor_id="service:budget")
    return cost


__all__ = ["estimate_tool_cost", "tool_resource_limits", "charge_tool_run",
           "DEFAULT_COST_PER_CPU_SECOND", "DEFAULT_COST_PER_GB_SECOND"]
