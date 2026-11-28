# -*- coding: utf-8 -*-
"""流程领域规则：状态机、幂等、乐观并发、依赖环检测。

状态机取自 02 文档「状态迁移与权限矩阵」三张表：
  任务、发布、项目各自独立，不得混用。
"""
from __future__ import annotations

from typing import Iterable

# ---------- 任务状态机 ----------
TASK_STATUSES = (
    "draft", "blocked", "ready", "queued", "running",
    "submitted", "rework", "accepted",
)

# 允许的迁移。键为当前状态，值为可达状态集合。
TASK_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"blocked", "ready"},
    "blocked": {"ready"},
    "ready": {"queued", "blocked"},
    "queued": {"running", "blocked"},
    "running": {"submitted", "blocked", "rework"},
    "submitted": {"accepted", "rework", "blocked"},
    "rework": {"ready"},
    "accepted": set(),
}

# 终态：不再接受任何迁移
TASK_TERMINAL = {"accepted"}

# 需要理由的状态迁移
TASK_TRANSITIONS_REQUIRING_REASON = {"blocked", "rework"}

# 复核结论枚举（禁 pass）
REVIEW_VERDICTS = ("accepted", "rework", "blocked")

# ---------- 项目状态机 ----------
PROJECT_STATUSES = (
    "planning", "scheduled", "integration", "pending_signoff", "signed", "archived",
)

PROJECT_TRANSITIONS: dict[str, set[str]] = {
    "planning": {"scheduled"},
    "scheduled": {"integration", "planning"},
    "integration": {"pending_signoff", "scheduled", "planning"},
    "pending_signoff": {"signed", "integration"},
    "signed": {"archived"},
    "archived": set(),
}

# ---------- 发布状态机 ----------
RELEASE_STATUSES = ("draft", "frozen", "release.ready", "signed")

RELEASE_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"frozen"},
    "frozen": {"release.ready", "draft"},
    "release.ready": {"signed", "draft"},
    "signed": set(),
}

# ---------- 作业状态机 ----------
JOB_STATES = ("pending", "leased", "running", "succeeded", "failed", "cancelled")

JOB_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"leased", "cancelled"},
    "leased": {"running", "pending", "failed", "cancelled"},
    "running": {"succeeded", "failed", "cancelled"},
    "succeeded": set(),
    "failed": {"pending"},
    "cancelled": set(),
}

# ---------- 复核结论 ----------
SUBMITTED_OUTCOMES = {"accepted": "accepted", "rework": "rework", "blocked": "blocked"}


class TransitionError(ValueError):
    """非法状态迁移。"""

    def __init__(self, entity: str, from_status: str, to_status: str, reason: str):
        self.entity = entity
        self.from_status = from_status
        self.to_status = to_status
        self.reason = reason
        super().__init__("%s 不能从 %s 迁移到 %s：%s" % (entity, from_status, to_status, reason))


def check_transition(entity: str, table: dict[str, set[str]], from_status: str,
                     to_status: str, reason: str | None = None) -> None:
    """校验一次状态迁移。违规抛 TransitionError。"""
    if from_status not in table:
        raise TransitionError(entity, from_status, to_status, "未知起始状态")
    if to_status not in table[from_status]:
        raise TransitionError(entity, from_status, to_status, "该迁移不在允许集合内")
    if entity == "task" and to_status in TASK_TRANSITIONS_REQUIRING_REASON and not reason:
        raise TransitionError(entity, from_status, to_status, "该迁移必须提供理由")


def can_transition(table: dict[str, set[str]], from_status: str, to_status: str) -> bool:
    return to_status in table.get(from_status, set())


def is_terminal(table: dict[str, set[str]], status: str) -> bool:
    return not table.get(status)


# ---------- 依赖环检测 ----------
def detect_cycle(edges: dict[str, Iterable[str]]) -> list[str] | None:
    """在依赖图上做 DFS 环检测。edges: 节点 -> 其前置节点集合。

    返回环路径（含重复的起点），无环返回 None。
    """
    WHITE, GREY, BLACK = 0, 1, 2
    color: dict[str, int] = {}

    for node in edges:
        color.setdefault(node, WHITE)

    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        color[node] = GREY
        stack.append(node)
        for dep in edges.get(node, ()):
            if color.get(dep, WHITE) == GREY:
                idx = stack.index(dep)
                return stack[idx:] + [dep]
            if color.get(dep, WHITE) == WHITE:
                found = visit(dep)
                if found:
                    return found
        color[node] = BLACK
        stack.pop()
        return None

    for node in list(edges):
        if color.get(node, WHITE) == WHITE:
            found = visit(node)
            if found:
                return found
    return None


# ---------- 幂等 ----------
def idempotency_fingerprint(scope: str, key: str, payload: dict) -> str:
    """幂等键指纹：同一 scope+key 下 payload 不同则视为复用冲突。"""
    import hashlib
    import json

    body = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    h = hashlib.sha256(("%s|%s|%s" % (scope, key, body)).encode("utf-8")).hexdigest()
    return h


# ---------- 预算 ----------
def budget_projection(amount: float, spent: float, projected: float) -> bool:
    """预算是否超限。"""
    return projected > amount


def review_verdict_valid(verdict: str) -> bool:
    return verdict in REVIEW_VERDICTS
