# -*- coding: utf-8 -*-
"""授权与主体解析。

对齐 07 文档第一、二章：actor_id 命名空间、四维检查、职责分离矩阵。
授权判定在五个位置执行，任一位置失败即拒绝，不做部分放行。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Agent, Membership, Role
from packages.shared.core import level_at_most, parse_actor_id
from packages.shared.errors import ApiError

# 四类主体及其可执行范围的关键权限位。
# 角色能力来自 Role 与岗位模板的静态映射，不来自模型自述。
PERM_CEO = "ceo"
PERM_PM = "pm"
PERM_QS = "qa"
PERM_REVIEW = "review"
PERM_SIGN = "signoff"
PERM_SERVICE = "service"
PERM_AUDIT = "audit"
PERM_MEMBER = "member"
PERM_SUPERVISOR = "supervisor"

# actor 类型 -> 基础权限位
ACTOR_TYPE_PERMS: dict[str, set[str]] = {
    "user": {PERM_CEO, PERM_MEMBER},
    "agent": {PERM_MEMBER},
    "service": {PERM_SERVICE},
    "auditor": {PERM_AUDIT},
}


@dataclass
class Principal:
    """一次请求的授权上下文。"""

    actor_id: str
    actor_type: str
    subject_id: str
    agent: Agent | None = None
    role: Role | None = None
    perms: set[str] = field(default_factory=set)
    project_ids: list[str] = field(default_factory=list)

    def has(self, perm: str) -> bool:
        return perm in self.perms

    def require(self, perm: str, message: str | None = None) -> None:
        if not self.has(perm):
            raise ApiError("PERMISSION_DENIED",
                           message or "主体无权执行该操作: " + perm,
                           {"actor_id": self.actor_id, "required": perm})

    def require_project(self, project_id: str) -> None:
        """项目可见性。跨项目读取一律拒绝。"""
        if project_id in self.project_ids:
            return
        if self.has(PERM_AUDIT) or self.has(PERM_CEO):
            return
        raise ApiError("PERMISSION_DENIED", "无权访问该项目",
                       {"actor_id": self.actor_id, "project_id": project_id})


def resolve_principal(session: Session, actor_id: str) -> Principal:
    """解析 actor_id 为授权上下文。

    actor_id 必须是带类型前缀的合法命名空间标识。

    **未知主体一律不授予个人权限**。`user` 与 `agent` 类型的主体必须
    在 agent 表里��在记录 —— 否则 `user:任何人` 都能拿到 CEO 权限。
    之前 `user:ghost` 拿到了 CEO 权限，答复澄清时把 `user:ghost` 写进
    `clarification.answered_by`（外键指向 agent 表），触发
    `FOREIGN KEY constraint failed` —— 一次越权请求变成 500。

    service 与 auditor 是服务身份，没有 agent 记录是正常的，保留类型
    基础权限但不具备项目可见性。
    """
    try:
        actor_type, subject_id = parse_actor_id(actor_id)
    except ValueError as exc:
        raise ApiError("PERMISSION_DENIED", str(exc)) from exc

    perms = set(ACTOR_TYPE_PERMS.get(actor_type, set()))
    agent = None
    role = None
    project_ids: list[str] = []

    # 身份前缀不是身份证明。「service:任意串」只说明这个标识声称是服务身份，
    # 不证明它是谁。名册是唯一的真相：不在册的服务身份不能领作业、
    # 不能提交运行记录 —— 那等于任何人都能伪造工具执行结果。
    agent = session.get(Agent, actor_id)

    if agent is None:
        # 未知主体：全部基础权限收回。身份前缀只说明「这个标识声称
        # 是什么类型」，不证明它是谁。
        perms -= {PERM_CEO, PERM_MEMBER, PERM_PM, PERM_REVIEW,
                  PERM_SIGN, PERM_QS, PERM_SERVICE, PERM_AUDIT}
        return Principal(actor_id=actor_id, actor_type=actor_type,
                         subject_id=subject_id, agent=None, role=None,
                         perms=perms, project_ids=[])

    role = session.get(Role, agent.role_id) if agent.role_id else None
    if role is not None:
        if role.can_review:
            perms.add(PERM_REVIEW)
        if role.can_signoff:
            perms.add(PERM_SIGN)
        if role.role_id == "role_pm":
            perms.add(PERM_PM)
        if role.role_id == "role_ceo":
            perms.add(PERM_CEO)
    if agent.department_id == "dept_qa":
        perms.add(PERM_QS)
    if actor_type in ("agent", "user"):
        memberships = session.execute(
            select(Membership).where(Membership.agent_id == actor_id)
        ).scalars()
        project_ids = sorted({m.project_id for m in memberships})

    return Principal(actor_id=actor_id, actor_type=actor_type, subject_id=subject_id,
                     agent=agent, role=role, perms=perms, project_ids=project_ids)


def require_known_agent(session: Session, agent_id: str | None,
                        field: str = "agent_id") -> str | None:
    """写入指向 agent 表的外键列前，校验主体在册。

    `task.owner_agent_id`、`release.created_by`、`clarification.answered_by`
    等列都外键指向 agent 表。写入一个不在册的标识，落库时就是
    `FOREIGN KEY constraint failed` —— 一次普通的写请求变成 500，
    而不是一句「这个主体不存在」。

    **身份前缀不是身份证明。** `user:ghost` 带 `user:` 前缀，前缀只说明
    「这个标识声称是什么类型」，不证明它是谁。名册是唯一的真相。

    空值放行：这些列多数可空，空就是「暂不指派」。
    """
    if agent_id is None or agent_id == "":
        return agent_id
    from packages.db.models import Agent as _Agent

    if session.get(_Agent, agent_id) is None:
        raise ApiError("PERMISSION_DENIED",
                       "主体不在名册: " + agent_id,
                       {"field": field, "agent_id": agent_id})
    return agent_id


def check_data_level(required_level: str, allowed_levels: list[str] | tuple[str, ...]) -> None:
    """资料数据等级。等级不匹配一律拒绝，不做自动降级传输。"""
    levels = list(allowed_levels or [])
    if not levels:
        raise ApiError("DATA_POLICY_DENIED", "目标端点未声明可接收的数据等级",
                       {"required_level": required_level})
    ok = False
    for lv in levels:
        try:
            if level_at_most(required_level, lv):
                ok = True
                break
        except ValueError:
            continue
    if not ok:
        raise ApiError("DATA_POLICY_DENIED",
                       "数据等级 %s 超出端点允许范围" % required_level,
                       {"required_level": required_level, "allowed_levels": levels})


def check_effective_level(required_level: str, tool_max_level: str | None,
                           model_max_level: str | None) -> str:
    """工具与模型配置各声明上限，二者取较低值作为该运行的实际允许等级。"""
    from packages.shared.core import DATA_LEVEL_ORDER

    levels = [required_level]
    for cap in (tool_max_level, model_max_level):
        if cap:
            levels.append(cap)
    return min(levels, key=lambda lv: DATA_LEVEL_ORDER.get(lv, 0))


def check_self_review(author_agent_id: str | None, reviewer_agent_id: str) -> None:
    """产出者不得自签。比对产物作者标识与复核人标识。"""
    if author_agent_id and author_agent_id == reviewer_agent_id:
        raise ApiError("REVIEW_SELF_CONFLICT",
                       "复核人不得复核自己提交的产物",
                       {"author_agent_id": author_agent_id,
                        "reviewer_agent_id": reviewer_agent_id})


def check_hierarchy_review(author_agent_id: str | None,
                           reviewer_manager_id: str | None) -> None:
    """上下级回避。直属上级不得复核下级产物。"""
    if author_agent_id and reviewer_manager_id and author_agent_id == reviewer_manager_id:
        raise ApiError("REVIEW_SELF_CONFLICT",
                       "直属上级不得复核下级产物",
                       {"author_agent_id": author_agent_id,
                        "reviewer_manager_id": reviewer_manager_id})


def check_signoff(principal: Principal) -> None:
    """签收必须由 human 身份且具备 ceo 权限。"""
    if principal.actor_type != "user":
        raise ApiError("PERMISSION_DENIED", "签收须由人类身份执行",
                       {"actor_id": principal.actor_id})
    if not principal.has(PERM_CEO):
        raise ApiError("PERMISSION_DENIED", "签收须具备 CEO 权限",
                       {"actor_id": principal.actor_id})


def check_budget(project_budget_amount: float, project_budget_used: float,
                 projected: float = 0.0) -> None:
    """预算余量。超出即拒绝。"""
    if projected + project_budget_used > project_budget_amount:
        raise ApiError("BUDGET_EXCEEDED", "项目预算余量不足",
                       {"amount": project_budget_amount, "used": project_budget_used,
                        "projected": projected})
