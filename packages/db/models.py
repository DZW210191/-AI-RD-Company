# -*- coding: utf-8 -*-
"""SQLAlchemy 模型 —— 由 13 文档 _db_schema.py 自动生成，勿手工编辑。

来源: AI-RD-Company-Development-Kit/13-data-model-and-deployment-spec.docx
重跑: python packages/db/generate_models.py
"""
from __future__ import annotations

import datetime
from typing import Any

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, ForeignKey, Index, Integer,
    JSON, Numeric, Text, UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, relationship


def _now_utc():
    import datetime

    return datetime.datetime.now(tz=datetime.timezone.utc)


class Base(DeclarativeBase):
    """所有模型的基类。"""


class Organization(Base):
    """组织 —— 表 organization。"""
    __tablename__ = "organization"

    org_id = Column(Text, primary_key=True, nullable=False)
    """org_id | text | 组织唯一标识，平台常量 org_1"""
    name = Column(Text, nullable=False)
    """name | text | 组织名称"""
    kind = Column(Text, nullable=False)
    """kind | text | company 或 institute"""
    company_id = Column(Text, nullable=False, default='org_1')
    """company_id | text | 公司常量，本期不参与路由与隔离"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

class Department(Base):
    """部门 —— 表 department。"""
    __tablename__ = "department"

    department_id = Column(Text, primary_key=True, nullable=False)
    """department_id | text | 部门唯一标识"""
    org_id = Column(Text, ForeignKey("organization.org_id"), nullable=False)
    """org_id | text | 所属组织"""
    name = Column(Text, nullable=False)
    """name | text | 部门名称"""
    parent_department_id = Column(Text, ForeignKey("department.department_id"), nullable=True)
    """parent_department_id | text | 上级部门"""
    manager_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """manager_agent_id | text | 部门主管"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_department_org", "org_id"),
    )

class Role(Base):
    """岗位角色 —— 表 role。"""
    __tablename__ = "role"

    role_id = Column(Text, primary_key=True, nullable=False)
    """role_id | text | 角色唯一标识"""
    name = Column(Text, nullable=False)
    """name | text | 角色名称，如 通信工程师、独立复核人"""
    scope_type = Column(Text, nullable=False)
    """scope_type | text | global、department 或 project"""
    scope_ref = Column(Text, nullable=True)
    """scope_ref | text | 作用域引用"""
    can_review = Column(Boolean, nullable=False, default=False)
    """can_review | boolean | 是否具备复核资格"""
    can_signoff = Column(Boolean, nullable=False, default=False)
    """can_signoff | boolean | 是否具备签收资格"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("name", "scope_type", "scope_ref", name="uq_role_name_scope"),
    )

class Agent(Base):
    """主体 —— 表 agent。"""
    __tablename__ = "agent"

    agent_id = Column(Text, primary_key=True, nullable=False)
    """agent_id | text | 主体标识，带类型前缀：user:、agent:、service:、auditor:"""
    display_name = Column(Text, nullable=False)
    """display_name | text | 显示名"""
    actor_type = Column(Text, nullable=False)
    """actor_type | text | user、agent、service 或 auditor"""
    org_id = Column(Text, ForeignKey("organization.org_id"), nullable=False)
    """org_id | text | 所属组织"""
    department_id = Column(Text, ForeignKey("department.department_id"), nullable=True)
    """department_id | text | 所属部门"""
    manager_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """manager_agent_id | text | 直属上级"""
    role_id = Column(Text, ForeignKey("role.role_id"), nullable=True)
    """role_id | text | 主岗位"""
    model_profile_id = Column(Text, ForeignKey("model_profile.model_profile_id"), nullable=True)
    """model_profile_id | text | 默认模型配置"""
    status = Column(Text, nullable=False, default='active')
    """status | text | active、disabled 或 archived"""
    secret_hash = Column(Text, nullable=True)
    """secret_hash | text | 智能体长期凭据哈希，不可逆存储"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("display_name", name="uq_agent_login"),
        Index("idx_agent_dept", "department_id"),
    )

class Membership(Base):
    """项目成员 —— 表 membership。"""
    __tablename__ = "membership"

    membership_id = Column(Text, primary_key=True, nullable=False)
    """membership_id | text | 成员关系标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """agent_id | text | 成员主体"""
    role_id = Column(Text, ForeignKey("role.role_id"), nullable=False)
    """role_id | text | 项目内角色"""
    joined_at = Column(DateTime(timezone=True), nullable=False)
    """joined_at | timestamptz | 加入时间"""

    __table_args__ = (
        UniqueConstraint("project_id", "agent_id", name="uq_membership_project_agent"),
        Index("idx_membership_agent", "agent_id"),
    )

class ModelProfile(Base):
    """模型配置 —— 表 model_profile。"""
    __tablename__ = "model_profile"

    model_profile_id = Column(Text, primary_key=True, nullable=False)
    """model_profile_id | text | 模型配置标识"""
    name = Column(Text, nullable=False)
    """name | text | 配置名"""
    provider = Column(Text, nullable=False)
    """provider | text | 外部模型供应方"""
    model_id = Column(Text, nullable=False)
    """model_id | text | 模型标识"""
    endpoint = Column(Text, nullable=False)
    """endpoint | text | 调用端点，登记后不可写入提示词或日志"""
    allowed_levels = Column(JSON, nullable=False)
    """allowed_levels | text[] | 允许的数据等级集合：public、internal、confidential、restricted"""
    max_data_level = Column(Text, nullable=False)
    """max_data_level | text | 允许的最高数据等级"""
    timeout_seconds = Column(Integer, nullable=False, default=120)
    """timeout_seconds | integer | 单次调用超时"""
    max_retries = Column(Integer, nullable=False, default=2)
    """max_retries | integer | 最大重试次数"""
    fallback_model_profile_id = Column(Text, ForeignKey("model_profile.model_profile_id"), nullable=True)
    """fallback_model_profile_id | text | 降级目标配置"""
    enabled = Column(Boolean, nullable=False, default=True)
    """enabled | boolean | 是否启用"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_model_profile_enabled", "enabled"),
    )

class Project(Base):
    """项目 —— 表 project。"""
    __tablename__ = "project"

    project_id = Column(Text, primary_key=True, nullable=False)
    """project_id | text | 项目唯一标识"""
    name = Column(Text, nullable=False)
    """name | text | 项目名称"""
    domain = Column(Text, nullable=False)
    """domain | text | 学科域，取 09 登记的十学科之一或跨学科"""
    target_os = Column(Text, nullable=False)
    """target_os | text | 目标操作系统及版本"""
    status = Column(Text, nullable=False, default='planning')
    """status | text | planning、scheduled、integration、pending_signoff、signed、archived"""
    budget_amount = Column(Numeric(18, 6), nullable=False, default=0.0)
    """budget_amount | numeric(18,6) | 预算额度"""
    budget_used = Column(Numeric(18, 6), nullable=False, default=0.0)
    """budget_used | numeric(18,6) | 已用额度"""
    deadline = Column(DateTime(timezone=True), nullable=True)
    """deadline | timestamptz | 截止时间"""
    owner_org_id = Column(Text, ForeignKey("organization.org_id"), nullable=False)
    """owner_org_id | text | 承担组织"""
    revision = Column(Integer, nullable=False, default=1)
    """revision | integer | 乐观并发版本"""
    created_by = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """created_by | text | 创建者"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""
    updated_at = Column(DateTime(timezone=True), nullable=False)
    """updated_at | timestamptz | 更新时间"""

    __table_args__ = (
        Index("idx_project_status", "status"),
    )

class ProjectSettings(Base):
    """项目配置 —— 表 project_settings。"""
    __tablename__ = "project_settings"

    project_id = Column(Text, ForeignKey("project.project_id"), primary_key=True, nullable=False)
    """project_id | text | 所属项目，一对一"""
    max_concurrency = Column(Integer, nullable=False, default=4)
    """max_concurrency | integer | 项目级并发上限"""
    max_run_seconds = Column(Integer, nullable=False, default=3600)
    """max_run_seconds | integer | 单次运行最长时长"""
    retention_days = Column(Integer, nullable=False, default=365)
    """retention_days | integer | 保留归档天数"""
    archive_policy = Column(Text, nullable=False, default='retain')
    """archive_policy | text | retain、archive 或 purge"""
    updated_at = Column(DateTime(timezone=True), nullable=False)
    """updated_at | timestamptz | 更新时间"""

class Direction(Base):
    """CEO 指令 —— 表 direction。"""
    __tablename__ = "direction"

    direction_id = Column(Text, primary_key=True, nullable=False)
    """direction_id | text | 指令标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    instruction_digest = Column(Text, nullable=False)
    """instruction_digest | text | 指令正文摘要"""
    instruction_ref = Column(Text, nullable=False)
    """instruction_ref | text | 指令正文存储引用"""
    attachment_ids = Column(JSON, nullable=False, default=list)
    """attachment_ids | text[] | 附件标识集合"""
    target_os = Column(Text, nullable=False)
    """target_os | text | 目标操作系统及版本"""
    delivery_format = Column(Text, nullable=False)
    """delivery_format | text | 交付格式要求"""
    budget = Column(Numeric(18, 6), nullable=False)
    """budget | numeric(18,6) | 指令预算"""
    deadline = Column(DateTime(timezone=True), nullable=True)
    """deadline | timestamptz | 截止时间"""
    status = Column(Text, nullable=False)
    """status | text | submitted、analyzed、clarifying、frozen、cancelled"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_direction_project", "project_id", "created_at"),
    )

class Clarification(Base):
    """待澄清事项 —— 表 clarification。"""
    __tablename__ = "clarification"

    question_id = Column(Text, primary_key=True, nullable=False)
    """question_id | text | 问题标识"""
    direction_id = Column(Text, ForeignKey("direction.direction_id"), nullable=False)
    """direction_id | text | 所属指令"""
    dimension = Column(Text, nullable=False)
    """dimension | text | 澄清维度，如 objective、scope、acceptance"""
    question = Column(Text, nullable=False)
    """question | text | 问题正文"""
    blocking = Column(Boolean, nullable=False, default=True)
    """blocking | boolean | 是否阻塞规划"""
    answer = Column(Text, nullable=True)
    """answer | text | CEO 答复"""
    answered_by = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """answered_by | text | 答复人"""
    answered_at = Column(DateTime(timezone=True), nullable=True)
    """answered_at | timestamptz | 答复时间"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_clarification_direction", "direction_id"),
    )

class RequirementVersion(Base):
    """需求版本 —— 表 requirement_version。"""
    __tablename__ = "requirement_version"

    requirement_version_id = Column(Text, primary_key=True, nullable=False)
    """requirement_version_id | text | 需求版本标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    version_no = Column(Integer, nullable=False)
    """version_no | integer | 版本序号，从 1 递增"""
    base_version_id = Column(Text, ForeignKey("requirement_version.requirement_version_id"), nullable=True)
    """base_version_id | text | 基线版本"""
    intent_summary = Column(Text, nullable=False)
    """intent_summary | text | 意图摘要"""
    deliverables = Column(JSON, nullable=False)
    """deliverables | jsonb | 交付物清单"""
    constraints = Column(JSON, nullable=False)
    """constraints | jsonb | 约束清单"""
    confidence_by_dimension = Column(JSON, nullable=False)
    """confidence_by_dimension | jsonb | 各维度置信度"""
    assumptions = Column(JSON, nullable=False)
    """assumptions | jsonb | 假设清单"""
    status = Column(Text, nullable=False)
    """status | text | draft、frozen、superseded"""
    frozen_at = Column(DateTime(timezone=True), nullable=True)
    """frozen_at | timestamptz | 冻结时间"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("project_id", "version_no", name="uq_requirement_project_version"),
        Index("idx_requirement_status", "status"),
    )

class AcceptanceCriterion(Base):
    """验收条件 —— 表 acceptance_criterion。"""
    __tablename__ = "acceptance_criterion"

    criterion_id = Column(Text, primary_key=True, nullable=False)
    """criterion_id | text | 验收条件标识"""
    requirement_version_id = Column(Text, ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    """requirement_version_id | text | 所属需求版本"""
    criterion_no = Column(Integer, nullable=False)
    """criterion_no | integer | 条件序号"""
    description = Column(Text, nullable=False)
    """description | text | 条件描述"""
    target_environment = Column(Text, nullable=False)
    """target_environment | text | 目标验证环境"""
    expected = Column(Text, nullable=False)
    """expected | text | 期望结果"""
    procedure = Column(Text, nullable=False)
    """procedure | text | 验证过程"""
    mandatory = Column(Boolean, nullable=False, default=True)
    """mandatory | boolean | 是否强制项"""
    verification_level = Column(Text, nullable=True)
    """verification_level | text | 复现级别 L1、L2 或 L3"""
    tolerance_ref = Column(Text, nullable=True)
    """tolerance_ref | text | 容差登记项引用，对应 08 第三章"""
    owner_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """owner_agent_id | text | 责任人"""
    status = Column(Text, nullable=False)
    """status | text | pending、accepted、rework、blocked"""
    revision = Column(Integer, nullable=False, default=1)
    """revision | integer | 乐观并发版本"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("requirement_version_id", "criterion_no", name="uq_criterion_version_no"),
        Index("idx_criterion_mandatory", "requirement_version_id", "mandatory"),
    )

class Task(Base):
    """任务 —— 表 task。"""
    __tablename__ = "task"

    task_id = Column(Text, primary_key=True, nullable=False)
    """task_id | text | 任务标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    requirement_version_id = Column(Text, ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    """requirement_version_id | text | 关联需求版本"""
    key = Column(Text, nullable=False)
    """key | text | 项目内任务键，唯一"""
    parent_task_id = Column(Text, ForeignKey("task.task_id"), nullable=True)
    """parent_task_id | text | 父任务"""
    owner_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """owner_agent_id | text | 责任人"""
    title = Column(Text, nullable=False)
    """title | text | 任务标题"""
    status = Column(Text, nullable=False)
    """status | text | draft、blocked、ready、queued、running、submitted、rework、accepted"""
    priority = Column(Integer, nullable=False, default=100)
    """priority | integer | 优先级，数值小者优先"""
    inputs = Column(JSON, nullable=False, default=dict)
    """inputs | jsonb | 输入引用清单"""
    outputs = Column(JSON, nullable=False, default=dict)
    """outputs | jsonb | 期望输出清单"""
    required_capabilities = Column(JSON, nullable=False, default=list)
    """required_capabilities | text[] | 所需能力集合，调度硬过滤依据"""
    allowed_tools = Column(JSON, nullable=False, default=list)
    """allowed_tools | text[] | 允许使用的工具集合"""
    allowed_data_levels = Column(JSON, nullable=False, default=list)
    """allowed_data_levels | text[] | 允许的数据等级集合"""
    review_only = Column(Boolean, nullable=False, default=False)
    """review_only | boolean | 是否为独立复核任务，独立性约束的判定依据"""
    producer_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """producer_agent_id | text | 复核任务的产出者，独立性检查的比对对象"""
    prefer_role = Column(Text, nullable=True)
    """prefer_role | text | 偏好岗位，可为空；非空时参与软打分 w_pref"""
    block_reason = Column(Text, nullable=True)
    """block_reason | text | 阻塞原因码与说明"""
    revision = Column(Integer, nullable=False, default=1)
    """revision | integer | 乐观并发版本"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""
    updated_at = Column(DateTime(timezone=True), nullable=False)
    """updated_at | timestamptz | 更新时间"""

    __table_args__ = (
        UniqueConstraint("project_id", "key", name="uq_task_project_key"),
        Index("idx_task_status", "project_id", "status", "priority"),
        Index("idx_task_owner", "owner_agent_id", "status"),
        Index("idx_task_review", "review_only", "project_id"),
    )

class TaskDependency(Base):
    """任务依赖 —— 表 task_dependency。"""
    __tablename__ = "task_dependency"

    dependency_id = Column(Text, primary_key=True, nullable=False)
    """dependency_id | text | 依赖标识"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=False)
    """task_id | text | 后继任务"""
    depends_on_task_id = Column(Text, ForeignKey("task.task_id"), nullable=False)
    """depends_on_task_id | text | 前置任务"""
    kind = Column(Text, nullable=False, default='finish_to_start')
    """kind | text | finish_to_start 或 start_to_start"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("task_id", "depends_on_task_id", name="uq_dependency"),
        Index("idx_dependency_upstream", "depends_on_task_id"),
    )

class TaskCriterion(Base):
    """任务验收关联 —— 表 task_criterion。"""
    __tablename__ = "task_criterion"

    task_id = Column(Text, ForeignKey("task.task_id"), primary_key=True, nullable=False)
    """task_id | text | 任务"""
    criterion_id = Column(Text, ForeignKey("acceptance_criterion.criterion_id"), primary_key=True, nullable=False)
    """criterion_id | text | 验收条件"""

    __table_args__ = (
        Index("idx_task_criterion_criterion", "criterion_id"),
    )

class Milestone(Base):
    """里程碑 —— 表 milestone。"""
    __tablename__ = "milestone"

    milestone_id = Column(Text, primary_key=True, nullable=False)
    """milestone_id | text | 里程碑标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    name = Column(Text, nullable=False)
    """name | text | 名称"""
    due_at = Column(DateTime(timezone=True), nullable=True)
    """due_at | timestamptz | 截止时间"""
    completion_condition = Column(Text, nullable=False)
    """completion_condition | text | 完成条件"""
    status = Column(Text, nullable=False)
    """status | text | open、achieved、missed"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_milestone_project", "project_id", "due_at"),
    )

class Tool(Base):
    """工具 —— 表 tool。"""
    __tablename__ = "tool"

    tool_id = Column(Text, primary_key=True, nullable=False)
    """tool_id | text | 工具标识"""
    name = Column(Text, nullable=False)
    """name | text | 工具名称"""
    layer = Column(Text, nullable=False)
    """layer | text | platform 或 discipline"""
    capability = Column(Text, nullable=False)
    """capability | text | 工具能力标识"""
    discipline_code = Column(Text, ForeignKey("discipline.discipline_code"), nullable=True)
    """discipline_code | text | 学科工具所属学科"""
    owner = Column(Text, nullable=False)
    """owner | text | 工具负责人"""
    availability = Column(Text, nullable=False, default='pending')
    """availability | text | available、pending 或 blocked"""
    gap_reason = Column(Text, nullable=True)
    """gap_reason | text | 缺口说明"""
    input_schema = Column(JSON, nullable=False)
    """input_schema | jsonb | 输入字段定义"""
    output_schema = Column(JSON, nullable=False)
    """output_schema | jsonb | 输出字段定义"""
    artifact_types = Column(JSON, nullable=False, default=list)
    """artifact_types | text[] | 可产生产物类型"""
    resource_limits = Column(JSON, nullable=False)
    """resource_limits | jsonb | cpu、memory_mb、timeout_seconds"""
    network_policy = Column(Text, nullable=False)
    """network_policy | text | 网络策略描述"""
    validation_rules = Column(JSON, nullable=False)
    """validation_rules | jsonb | 工具自校验规则"""
    reproducibility_binding = Column(JSON, nullable=False)
    """reproducibility_binding | jsonb | rng_algorithm、seed、image_digest、toolchain_lock_sha256、thread_count、float_mode"""
    verification = Column(Text, nullable=False)
    """verification | text | L1、L2、L3 或组合"""
    activation_gate = Column(JSON, nullable=False)
    """activation_gate | jsonb | 开放调度的准入条件"""
    revision = Column(Integer, nullable=False, default=1)
    """revision | integer | 乐观并发版本"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_tool_availability", "availability"),
    )

class ToolVersion(Base):
    """工具版本 —— 表 tool_version。"""
    __tablename__ = "tool_version"

    tool_version_id = Column(Text, primary_key=True, nullable=False)
    """tool_version_id | text | 版本标识"""
    tool_id = Column(Text, ForeignKey("tool.tool_id"), nullable=False)
    """tool_id | text | 所属工具"""
    version = Column(Text, nullable=False)
    """version | text | 语义化版本号"""
    image_digest = Column(Text, nullable=False)
    """image_digest | text | 可复现镜像摘要"""
    toolchain_lock_sha256 = Column(Text, nullable=False)
    """toolchain_lock_sha256 | text | 依赖锁文件哈希"""
    rng_algorithm = Column(Text, nullable=False)
    """rng_algorithm | text | 随机算法"""
    default_seed = Column(BigInteger, nullable=True)
    """default_seed | bigint | 默认随机种子"""
    thread_count = Column(Integer, nullable=False, default=1)
    """thread_count | integer | 线程数"""
    float_mode = Column(Text, nullable=False)
    """float_mode | text | 浮点模式"""
    validated_at = Column(DateTime(timezone=True), nullable=True)
    """validated_at | timestamptz | 最近准入验证时间"""
    validation_report = Column(JSON, nullable=True)
    """validation_report | jsonb | 准入验证记录"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("tool_id", "version", name="uq_tool_version"),
        Index("idx_tool_version_validated", "tool_id", "validated_at"),
    )

class ToolCapability(Base):
    """工具能力映射 —— 表 tool_capability。"""
    __tablename__ = "tool_capability"

    tool_id = Column(Text, ForeignKey("tool.tool_id"), primary_key=True, nullable=False)
    """tool_id | text | 工具"""
    capability = Column(Text, primary_key=True, nullable=False)
    """capability | text | 能力标识"""
    strength = Column(Integer, nullable=False, default=50)
    """strength | integer | 能力强度，0 至 100，参与软打分"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_tool_capability_cap", "capability"),
    )

class Lab(Base):
    """实验室 —— 表 lab。"""
    __tablename__ = "lab"

    lab_id = Column(Text, primary_key=True, nullable=False)
    """lab_id | text | 实验室标识"""
    name = Column(Text, nullable=False)
    """name | text | 名称"""
    discipline_code = Column(Text, ForeignKey("discipline.discipline_code"), nullable=False)
    """discipline_code | text | 所属学科"""
    status = Column(Text, nullable=False, default='pending')
    """status | text | available、pending 或 blocked"""
    gap_reason = Column(Text, nullable=True)
    """gap_reason | text | 缺口说明"""
    owner_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """owner_agent_id | text | 负责人"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("discipline_code", name="uq_lab_discipline"),
    )

class LabCapability(Base):
    """实验室能力登记 —— 表 lab_capability。"""
    __tablename__ = "lab_capability"

    lab_capability_id = Column(Text, primary_key=True, nullable=False)
    """lab_capability_id | text | 能力登记标识"""
    lab_id = Column(Text, ForeignKey("lab.lab_id"), nullable=False)
    """lab_id | text | 所属实验室"""
    discipline_code = Column(Text, ForeignKey("discipline.discipline_code"), nullable=False)
    """discipline_code | text | 学科编号"""
    core_question = Column(Text, nullable=False)
    """core_question | text | 核心研究问题"""
    inputs = Column(JSON, nullable=False)
    """inputs | jsonb | 支持的输入"""
    outputs = Column(JSON, nullable=False)
    """outputs | jsonb | 支持的输出"""
    validation_method = Column(Text, nullable=False)
    """validation_method | text | 验证方式"""
    linked_tool_ids = Column(JSON, nullable=False, default=list)
    """linked_tool_ids | text[] | 关联工具条目，指向 12 登记册"""
    availability = Column(Text, nullable=False)
    """availability | text | available、pending 或 blocked"""
    gap_reason = Column(Text, nullable=True)
    """gap_reason | text | 缺口说明"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_lab_capability_lab", "lab_id"),
    )

class CapabilityAvailability(Base):
    """能力接入状态 —— 表 capability_availability。"""
    __tablename__ = "capability_availability"

    availability_id = Column(Text, primary_key=True, nullable=False)
    """availability_id | text | 接入状态标识"""
    subject_type = Column(Text, nullable=False)
    """subject_type | text | lab 或 tool"""
    subject_id = Column(Text, nullable=False)
    """subject_id | text | 对应 lab.lab_id 或 tool.tool_id"""
    availability = Column(Text, nullable=False)
    """availability | text | available、pending 或 blocked"""
    gap_reason = Column(Text, nullable=True)
    """gap_reason | text | 未就绪原因"""
    verified_at = Column(DateTime(timezone=True), nullable=True)
    """verified_at | timestamptz | 最近准入验证时间"""
    verified_tool_version = Column(Text, nullable=True)
    """verified_tool_version | text | 验证时所用工具版本"""
    sample_ref = Column(Text, nullable=True)
    """sample_ref | text | 验证样本引用"""
    updated_at = Column(DateTime(timezone=True), nullable=False)
    """updated_at | timestamptz | 更新时间"""

    __table_args__ = (
        UniqueConstraint("subject_type", "subject_id", name="uq_availability_subject"),
        Index("idx_availability_state", "availability"),
    )

class Job(Base):
    """作业 —— 表 job。"""
    __tablename__ = "job"

    job_id = Column(Text, primary_key=True, nullable=False)
    """job_id | text | 作业标识"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=False)
    """task_id | text | 所属任务"""
    state = Column(Text, nullable=False)
    """state | text | pending、leased、completed、failed、cancelled、expired"""
    priority = Column(Integer, nullable=False, default=100)
    """priority | integer | 队列优先级"""
    attempt = Column(Integer, nullable=False, default=0)
    """attempt | integer | 已发起尝试次数"""
    required_tool_id = Column(Text, ForeignKey("tool.tool_id"), nullable=True)
    """required_tool_id | text | 所需工具"""
    required_tool_version = Column(Text, nullable=True)
    """required_tool_version | text | 所需工具版本"""
    max_attempts = Column(Integer, nullable=False, default=3)
    """max_attempts | integer | 最大尝试次数"""
    not_before = Column(DateTime(timezone=True), nullable=False, default=_now_utc)
    """not_before | timestamptz | 最早可领取时间，退避用"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""
    updated_at = Column(DateTime(timezone=True), nullable=False)
    """updated_at | timestamptz | 更新时间"""

    __table_args__ = (
        UniqueConstraint("task_id", name="uq_job_task"),
        Index("idx_job_queue", "state", "priority", "not_before"),
    )

class JobLease(Base):
    """作业租约 —— 表 job_lease。"""
    __tablename__ = "job_lease"

    lease_id = Column(Text, primary_key=True, nullable=False)
    """lease_id | text | 租约标识"""
    job_id = Column(Text, ForeignKey("job.job_id"), nullable=False)
    """job_id | text | 所属作业"""
    worker_id = Column(Text, nullable=False)
    """worker_id | text | 领取者"""
    generation = Column(Integer, nullable=False)
    """generation | integer | 租约代次，每次领取或续租递增"""
    lease_token = Column(Text, nullable=False)
    """lease_token | text | 租约令牌摘要"""
    expires_at = Column(DateTime(timezone=True), nullable=False)
    """expires_at | timestamptz | 过期时间"""
    released = Column(Boolean, nullable=False, default=False)
    """released | boolean | 是否已释放"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("lease_token", name="uq_lease_token"),
        Index("idx_lease_job", "job_id", "generation"),
    )

class Run(Base):
    """运行记录 —— 表 run。"""
    __tablename__ = "run"

    run_id = Column(Text, primary_key=True, nullable=False)
    """run_id | text | 运行标识"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=False)
    """task_id | text | 所属任务"""
    job_id = Column(Text, ForeignKey("job.job_id"), nullable=True)
    """job_id | text | 关联作业"""
    attempt = Column(Integer, nullable=False)
    """attempt | integer | 尝试序号"""
    tool_id = Column(Text, ForeignKey("tool.tool_id"), nullable=False)
    """tool_id | text | 所用工具"""
    tool_version = Column(Text, nullable=False)
    """tool_version | text | 工具版本"""
    tool_version_id = Column(Text, ForeignKey("tool_version.tool_version_id"), nullable=False)
    """tool_version_id | text | 登记版本记录"""
    runtime_digest = Column(Text, nullable=False)
    """runtime_digest | text | 运行环境摘要"""
    rng_algorithm = Column(Text, nullable=False)
    """rng_algorithm | text | 随机算法"""
    seed = Column(BigInteger, nullable=True)
    """seed | bigint | 本次随机种子"""
    input_digests = Column(JSON, nullable=False)
    """input_digests | jsonb | 输入摘要集合"""
    exit_code = Column(Integer, nullable=True)
    """exit_code | integer | 退出码"""
    failure_reason = Column(Text, nullable=True)
    """failure_reason | text | 失败原因"""
    retryable = Column(Boolean, nullable=True)
    """retryable | boolean | 是否可重试"""
    output_refs = Column(JSON, nullable=False, default=list)
    """output_refs | jsonb | 输出产物引用"""
    logs_ref = Column(Text, nullable=True)
    """logs_ref | text | 日志存储引用"""
    validation_results = Column(JSON, nullable=False, default=list)
    """validation_results | jsonb | 工具自校验结果"""
    duration_ms = Column(Integer, nullable=True)
    """duration_ms | integer | 执行时长毫秒"""
    started_at = Column(DateTime(timezone=True), nullable=False)
    """started_at | timestamptz | 开始时间"""
    finished_at = Column(DateTime(timezone=True), nullable=True)
    """finished_at | timestamptz | 结束时间"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("task_id", "attempt", name="uq_run_task_attempt"),
        Index("idx_run_task", "task_id"),
    )

class Artifact(Base):
    """产物 —— 表 artifact。"""
    __tablename__ = "artifact"

    artifact_id = Column(Text, primary_key=True, nullable=False)
    """artifact_id | text | 产物标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    type = Column(Text, nullable=False)
    """type | text | 产物类型，如 docx、csv、png、zip"""
    title = Column(Text, nullable=False)
    """title | text | 标题"""
    created_by = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """created_by | text | 创建者"""
    current_version_id = Column(Text, ForeignKey("artifact_version.artifact_version_id"), nullable=True)
    """current_version_id | text | 当前版本"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_artifact_project", "project_id", "type"),
    )

class ArtifactVersion(Base):
    """产物版本 —— 表 artifact_version。"""
    __tablename__ = "artifact_version"

    artifact_version_id = Column(Text, primary_key=True, nullable=False)
    """artifact_version_id | text | 版本标识"""
    artifact_id = Column(Text, ForeignKey("artifact.artifact_id"), nullable=False)
    """artifact_id | text | 所属产物"""
    version_no = Column(Integer, nullable=False)
    """version_no | integer | 版本序号"""
    object_key = Column(Text, nullable=False)
    """object_key | text | 对象存储键"""
    media_type = Column(Text, nullable=False)
    """media_type | text | 媒体类型"""
    role = Column(Text, nullable=False)
    """role | text | release_item、source、evidence、log、preview 或 manifest"""
    sha256 = Column(Text, nullable=False)
    """sha256 | text | 内容哈希"""
    size_bytes = Column(BigInteger, nullable=False)
    """size_bytes | bigint | 字节数"""
    data_level = Column(Text, nullable=False)
    """data_level | text | public、internal、confidential 或 restricted"""
    produced_by_run_id = Column(Text, ForeignKey("run.run_id"), nullable=True)
    """produced_by_run_id | text | 产生该版本的运行"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("artifact_id", "version_no", name="uq_artifact_version"),
        Index("idx_artifact_version_sha", "sha256"),
    )

class Evidence(Base):
    """证据 —— 表 evidence。"""
    __tablename__ = "evidence"

    evidence_id = Column(Text, primary_key=True, nullable=False)
    """evidence_id | text | 证据标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    run_id = Column(Text, ForeignKey("run.run_id"), nullable=True)
    """run_id | text | 关联运行"""
    criterion_id = Column(Text, ForeignKey("acceptance_criterion.criterion_id"), nullable=True)
    """criterion_id | text | 关联验收条件"""
    kind = Column(Text, nullable=False)
    """kind | text | measured、computed、literature 或 pending"""
    digest = Column(Text, nullable=False)
    """digest | text | 证据内容哈希"""
    source_ref = Column(Text, nullable=True)
    """source_ref | text | 来源引用"""
    artifact_version_id = Column(Text, ForeignKey("artifact_version.artifact_version_id"), nullable=True)
    """artifact_version_id | text | 证据载体"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_evidence_project", "project_id"),
    )

class TestResult(Base):
    """测试结果 —— 表 test_result。"""
    __tablename__ = "test_result"

    test_result_id = Column(Text, primary_key=True, nullable=False)
    """test_result_id | text | 测试结果标识"""
    criterion_id = Column(Text, ForeignKey("acceptance_criterion.criterion_id"), nullable=False)
    """criterion_id | text | 对应验收条件"""
    review_id = Column(Text, ForeignKey("review.review_id"), nullable=True)
    """review_id | text | 由复核登记"""
    expected = Column(Text, nullable=False)
    """expected | text | 期望值"""
    actual = Column(Text, nullable=False)
    """actual | text | 实测值"""
    status = Column(Text, nullable=False)
    """status | text | accepted、rework 或 blocked"""
    tolerance_applied = Column(Text, nullable=True)
    """tolerance_applied | text | 实际应用的容差项"""
    evidence_ids = Column(JSON, nullable=False, default=list)
    """evidence_ids | text[] | 证据引用集合"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_test_result_criterion", "criterion_id"),
    )

class Review(Base):
    """复核记录 —— 表 review。"""
    __tablename__ = "review"

    review_id = Column(Text, primary_key=True, nullable=False)
    """review_id | text | 复核标识"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=False)
    """task_id | text | 被复核任务"""
    requirement_version_id = Column(Text, ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    """requirement_version_id | text | 对应需求版本"""
    reviewer_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """reviewer_agent_id | text | 复核人"""
    decision = Column(Text, nullable=False)
    """decision | text | accepted、rework 或 blocked"""
    results = Column(JSON, nullable=False)
    """results | jsonb | 逐项验收结果"""
    artifact_versions = Column(JSON, nullable=False)
    """artifact_versions | jsonb | 被核验的产物版本引用"""
    next_actions = Column(JSON, nullable=False, default=list)
    """next_actions | jsonb | 后续动作"""
    independence_env_digest = Column(Text, nullable=True)
    """independence_env_digest | text | 复算环境摘要，用于证明异环境"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_review_task", "task_id"),
    )

class Approval(Base):
    """变更审批 —— 表 approval。"""
    __tablename__ = "approval"

    approval_id = Column(Text, primary_key=True, nullable=False)
    """approval_id | text | 审批标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    target_type = Column(Text, nullable=False)
    """target_type | text | requirement 或 criterion"""
    target_id = Column(Text, nullable=False)
    """target_id | text | 审批对象标识"""
    change_summary = Column(Text, nullable=False)
    """change_summary | text | 变更摘要"""
    affected_criterion_ids = Column(JSON, nullable=False, default=list)
    """affected_criterion_ids | text[] | 受影响验收条件"""
    status = Column(Text, nullable=False)
    """status | text | pending、approved 或 rejected"""
    approver_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """approver_agent_id | text | 审批人"""
    decided_at = Column(DateTime(timezone=True), nullable=True)
    """decided_at | timestamptz | 决策时间"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_approval_project", "project_id", "status"),
    )

class Release(Base):
    """发布候选 —— 表 release。"""
    __tablename__ = "release"

    release_id = Column(Text, primary_key=True, nullable=False)
    """release_id | text | 发布标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    requirement_version_id = Column(Text, ForeignKey("requirement_version.requirement_version_id"), nullable=False)
    """requirement_version_id | text | 冻结的需求版本"""
    status = Column(Text, nullable=False)
    """status | text | draft、frozen、release.ready、signed"""
    target_os = Column(Text, nullable=False)
    """target_os | text | 目标操作系统"""
    zip_sha256 = Column(Text, nullable=True)
    """zip_sha256 | text | 交付包哈希"""
    created_by = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """created_by | text | 组装者"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_release_project", "project_id", "created_at"),
    )

class ReleaseItem(Base):
    """发布清单项 —— 表 release_item。"""
    __tablename__ = "release_item"

    release_item_id = Column(Text, primary_key=True, nullable=False)
    """release_item_id | text | 清单项标识"""
    release_id = Column(Text, ForeignKey("release.release_id"), nullable=False)
    """release_id | text | 所属发布"""
    artifact_version_id = Column(Text, ForeignKey("artifact_version.artifact_version_id"), nullable=False)
    """artifact_version_id | text | 产物版本"""
    media_type = Column(Text, nullable=False)
    """media_type | text | 媒体类型"""
    role = Column(Text, nullable=False)
    """role | text | manifest、source、preview、report 或 data"""
    sha256 = Column(Text, nullable=False)
    """sha256 | text | 内容哈希"""
    entry_no = Column(Integer, nullable=False)
    """entry_no | integer | 清单内序号"""

    __table_args__ = (
        UniqueConstraint("release_id", "entry_no", name="uq_release_item"),
        Index("idx_release_item_artifact", "artifact_version_id"),
    )

class Signoff(Base):
    """签收记录 —— 表 signoff。"""
    __tablename__ = "signoff"

    signoff_id = Column(Text, primary_key=True, nullable=False)
    """signoff_id | text | 签收标识"""
    release_id = Column(Text, ForeignKey("release.release_id"), nullable=False)
    """release_id | text | 被签收发布"""
    decision = Column(Text, nullable=False)
    """decision | text | accepted、rework 或 blocked"""
    reason = Column(Text, nullable=False)
    """reason | text | 理由"""
    signer_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """signer_agent_id | text | 签收人"""
    required_changes = Column(JSON, nullable=False, default=list)
    """required_changes | jsonb | 退回时的必改项"""
    signed_at = Column(DateTime(timezone=True), nullable=False)
    """signed_at | timestamptz | 签收时间"""

    __table_args__ = (
        Index("idx_signoff_release", "release_id"),
    )

class Event(Base):
    """事件 —— 表 event。"""
    __tablename__ = "event"

    event_id = Column(Text, primary_key=True, nullable=False)
    """event_id | text | 事件标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    seq = Column(BigInteger, nullable=False)
    """seq | bigint | 项目内单调递增序号"""
    type = Column(Text, nullable=False)
    """type | text | 事件类型，取自 06 事件目录"""
    payload = Column(JSON, nullable=False)
    """payload | jsonb | 事件载荷"""
    actor_id = Column(Text, nullable=False)
    """actor_id | text | 触发主体，带类型前缀"""
    company_id = Column(Text, nullable=False, default='org_1')
    """company_id | text | 公司常量"""
    correlation_id = Column(Text, nullable=True)
    """correlation_id | text | 链路标识"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 发生时间"""

    __table_args__ = (
        UniqueConstraint("project_id", "seq", name="uq_event_project_seq"),
        Index("idx_event_type", "project_id", "type", "seq"),
    )

class Outbox(Base):
    """发件箱 —— 表 outbox。"""
    __tablename__ = "outbox"

    outbox_id = Column(Text, primary_key=True, nullable=False)
    """outbox_id | text | 发件箱条目标识"""
    event_id = Column(Text, ForeignKey("event.event_id"), nullable=False)
    """event_id | text | 对应事件"""
    status = Column(Text, nullable=False, default='pending')
    """status | text | pending、sent 或 failed"""
    attempts = Column(Integer, nullable=False, default=0)
    """attempts | integer | 投递尝试次数"""
    available_at = Column(DateTime(timezone=True), nullable=False)
    """available_at | timestamptz | 最早投递时间"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""
    sent_at = Column(DateTime(timezone=True), nullable=True)
    """sent_at | timestamptz | 投递成功时间"""

    __table_args__ = (
        Index("idx_outbox_pending", "status", "available_at"),
    )

class AuditEntry(Base):
    """审计条目 —— 表 audit_entry。"""
    __tablename__ = "audit_entry"

    audit_id = Column(Text, primary_key=True, nullable=False)
    """audit_id | text | 审计标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=True)
    """project_id | text | 关联项目"""
    actor_id = Column(Text, nullable=False)
    """actor_id | text | 操作主体"""
    action = Column(Text, nullable=False)
    """action | text | 动作名"""
    subject_type = Column(Text, nullable=False)
    """subject_type | text | 对象类型"""
    subject_id = Column(Text, nullable=False)
    """subject_id | text | 对象标识"""
    detail = Column(JSON, nullable=False, default=dict)
    """detail | jsonb | 审计明细"""
    correlation_id = Column(Text, nullable=True)
    """correlation_id | text | 链路标识"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 发生时间"""

    __table_args__ = (
        Index("idx_audit_project", "project_id", "created_at"),
    )

class Thread(Base):
    """会话 —— 表 thread。"""
    __tablename__ = "thread"

    thread_id = Column(Text, primary_key=True, nullable=False)
    """thread_id | text | 会话标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=True)
    """project_id | text | 关联项目"""
    title = Column(Text, nullable=False)
    """title | text | 标题"""
    participants = Column(JSON, nullable=False, default=list)
    """participants | text[] | 参与者 agent_id 列表"""
    related_task_ids = Column(JSON, nullable=False, default=list)
    """related_task_ids | text[] | 关联任务 id 列表"""
    last_activity_at = Column(DateTime(timezone=True), nullable=True)
    """last_activity_at | timestamptz | 最近活动时间；发送消息时更新"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_thread_project", "project_id"),
    )

class Message(Base):
    """消息 —— 表 message。"""
    __tablename__ = "message"

    message_id = Column(Text, primary_key=True, nullable=False)
    """message_id | text | 消息标识"""
    thread_id = Column(Text, ForeignKey("thread.thread_id"), nullable=False)
    """thread_id | text | 所属会话"""
    sender_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """sender_agent_id | text | 发送者"""
    body = Column(Text, nullable=False)
    """body | text | 正文"""
    recipient_scope = Column(JSON, nullable=False, default=list)
    """recipient_scope | jsonb | 接收范围，元素为 agent_id 或 org_id"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=True)
    """task_id | text | 关联任务"""
    attachments = Column(JSON, nullable=False, default=list)
    """attachments | jsonb | 附件引用"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 发送时间"""

    __table_args__ = (
        Index("idx_message_thread", "thread_id", "created_at"),
    )

class Meeting(Base):
    """会议 —— 表 meeting。"""
    __tablename__ = "meeting"

    meeting_id = Column(Text, primary_key=True, nullable=False)
    """meeting_id | text | 会议标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=False)
    """project_id | text | 所属项目"""
    agenda = Column(JSON, nullable=False)
    """agenda | jsonb | 议程条目清单，元素含 topic、related_task_ids"""
    participants = Column(JSON, nullable=False)
    """participants | text[] | 参与主体集合"""
    related_tasks = Column(JSON, nullable=False, default=list)
    """related_tasks | text[] | 关联任务"""
    status = Column(Text, nullable=False)
    """status | text | scheduled、running、completed 或 cancelled"""
    round_index = Column(Integer, nullable=False, default=0)
    """round_index | integer | 当前轮次"""
    round_keys = Column(JSON, nullable=False, default=list)
    """round_keys | jsonb | 轮次幂等键台账，元素含 key、round_index、fingerprint"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_meeting_project", "project_id"),
    )

class MeetingStatement(Base):
    """会议发言 —— 表 meeting_statement。"""
    __tablename__ = "meeting_statement"

    statement_id = Column(Text, primary_key=True, nullable=False)
    """statement_id | text | 发言标识"""
    meeting_id = Column(Text, ForeignKey("meeting.meeting_id"), nullable=False)
    """meeting_id | text | 所属会议"""
    round_index = Column(Integer, nullable=False)
    """round_index | integer | 轮次"""
    speaker_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """speaker_agent_id | text | 发言主体"""
    content = Column(Text, nullable=False)
    """content | text | 发言内容"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 发言时间"""

    __table_args__ = (
        Index("idx_statement_meeting", "meeting_id", "round_index"),
    )

class Decision(Base):
    """会议决议 —— 表 decision。"""
    __tablename__ = "decision"

    decision_id = Column(Text, primary_key=True, nullable=False)
    """decision_id | text | 决议标识"""
    meeting_id = Column(Text, ForeignKey("meeting.meeting_id"), nullable=False)
    """meeting_id | text | 所属会议"""
    statement = Column(Text, nullable=False)
    """statement | text | 决议正文"""
    objections = Column(JSON, nullable=False, default=list)
    """objections | jsonb | 反对意见"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 记录时间"""

    __table_args__ = (
        Index("idx_decision_meeting", "meeting_id"),
    )

class ActionItem(Base):
    """行动项 —— 表 action_item。"""
    __tablename__ = "action_item"

    action_item_id = Column(Text, primary_key=True, nullable=False)
    """action_item_id | text | 行动项标识"""
    meeting_id = Column(Text, ForeignKey("meeting.meeting_id"), nullable=False)
    """meeting_id | text | 所属会议"""
    description = Column(Text, nullable=False)
    """description | text | 描述"""
    owner_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """owner_agent_id | text | 承接人"""
    due_at = Column(DateTime(timezone=True), nullable=True)
    """due_at | timestamptz | 截止时间；为空表示未定期限"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=True)
    """task_id | text | 确认后派发的任务"""
    idempotency_key = Column(Text, nullable=True)
    """idempotency_key | text | 幂等键"""
    status = Column(Text, nullable=False)
    """status | text | open、confirmed 或 cancelled"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_action_item_idem"),
    )

class KnowledgeSource(Base):
    """资料条目 —— 表 knowledge_source。"""
    __tablename__ = "knowledge_source"

    source_id = Column(Text, primary_key=True, nullable=False)
    """source_id | text | 资料标识"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=True)
    """project_id | text | 关联项目"""
    title = Column(Text, nullable=False)
    """title | text | 标题"""
    authors = Column(JSON, nullable=False, default=list)
    """authors | text[] | 作者或机构列表"""
    uri = Column(Text, nullable=True)
    """uri | text | 来源地址"""
    storage_ref = Column(Text, nullable=True)
    """storage_ref | text | 内部存储引用"""
    version = Column(Text, nullable=True)
    """version | text | 版本或抓取批次标识"""
    content_hash = Column(Text, nullable=False)
    """content_hash | text | 内容哈希"""
    fetched_at = Column(DateTime(timezone=True), nullable=True)
    """fetched_at | timestamptz | 抓取时间"""
    data_level = Column(Text, nullable=False)
    """data_level | text | public、internal、confidential 或 restricted"""
    confidence = Column(Numeric(10, 4), nullable=False, default=1.0)
    """confidence | numeric(10,4) | 条目置信度，取 0 至 1"""
    kind = Column(Text, nullable=False)
    """kind | text | web、internal 或 upload"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_knowledge_project", "project_id"),
    )

class Citation(Base):
    """引用定位 —— 表 citation。"""
    __tablename__ = "citation"

    citation_id = Column(Text, primary_key=True, nullable=False)
    """citation_id | text | 引用标识"""
    source_id = Column(Text, ForeignKey("knowledge_source.source_id"), nullable=False)
    """source_id | text | 被引资料"""
    claim_id = Column(Text, nullable=False, default='')
    """claim_id | text | 主张标识"""
    statement = Column(Text, nullable=True)
    """statement | text | 主张正文"""
    locator = Column(Text, nullable=False)
    """locator | text | 定位串，如章节、页码、时间戳"""
    quote = Column(Text, nullable=True)
    """quote | text | 原文摘录"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_citation_source", "source_id"),
    )

class MemoryEntry(Base):
    """记忆条目 —— 表 memory_entry。"""
    __tablename__ = "memory_entry"

    entry_id = Column(Text, primary_key=True, nullable=False)
    """entry_id | text | 记忆条目标识"""
    agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """agent_id | text | 归属主体"""
    project_id = Column(Text, ForeignKey("project.project_id"), nullable=True)
    """project_id | text | 项目范围；为空表示跨项目不共享"""
    scope = Column(Text, nullable=False)
    """scope | text | L0、L1、L2、L3；L0 工作上下文不落库"""
    kind = Column(Text, nullable=False)
    """kind | text | fact、procedure、decision、observation 或 reference"""
    kind_detail = Column(Text, nullable=True)
    """kind_detail | text | 条目细分说明"""
    content_ref = Column(Text, nullable=False)
    """content_ref | text | 内容存储引用"""
    content_digest = Column(Text, nullable=False)
    """content_digest | text | 内容哈希"""
    status = Column(Text, nullable=False, default='active')
    """status | text | active、superseded、expired 或 retracted"""
    revision = Column(Integer, nullable=False, default=1)
    """revision | integer | 条目修订号"""
    supersedes = Column(Text, ForeignKey("memory_entry.entry_id"), nullable=True)
    """supersedes | text | 被本条取代的条目"""
    valid_from = Column(DateTime(timezone=True), nullable=False)
    """valid_from | timestamptz | 生效时间"""
    valid_until = Column(DateTime(timezone=True), nullable=True)
    """valid_until | timestamptz | 失效时间"""
    validity = Column(JSON, nullable=True)
    """validity | jsonb | 有效期条件，含 from、to、conditions"""
    access_level = Column(Text, nullable=False)
    """access_level | text | 可见范围：private、team、org"""
    sensitivity = Column(Text, nullable=False)
    """sensitivity | text | public、internal、confidential 或 restricted"""
    embedding_ref = Column(Text, nullable=True)
    """embedding_ref | text | 向量索引引用，向量索引为可选派生"""
    conflict_with = Column(JSON, nullable=False, default=list)
    """conflict_with | text[] | 冲突条目集合"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""
    updated_at = Column(DateTime(timezone=True), nullable=False)
    """updated_at | timestamptz | 更新时间"""

    __table_args__ = (
        Index("idx_memory_agent_scope", "agent_id", "scope", "status"),
        Index("idx_memory_supersedes", "supersedes"),
    )

class MemorySource(Base):
    """记忆来源引用 —— 表 memory_source。"""
    __tablename__ = "memory_source"

    memory_source_id = Column(Text, primary_key=True, nullable=False)
    """memory_source_id | text | 来源引用标识"""
    entry_id = Column(Text, ForeignKey("memory_entry.entry_id"), nullable=False)
    """entry_id | text | 所属条目"""
    source_ref = Column(Text, nullable=False)
    """source_ref | text | 来源引用，如证据、运行、资料或外部地址"""
    source_type = Column(Text, nullable=False)
    """source_type | text | evidence、run、source、knowledge 或 external"""
    digest = Column(Text, nullable=True)
    """digest | text | 来源内容哈希"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_memory_source_entry", "entry_id"),
    )

class AgentProfile(Base):
    """岗位能力画像 —— 表 agent_profile。"""
    __tablename__ = "agent_profile"

    agent_id = Column(Text, ForeignKey("agent.agent_id"), primary_key=True, nullable=False)
    """agent_id | text | 主体"""
    capabilities = Column(JSON, nullable=False)
    """capabilities | jsonb | 能力标识与强度映射"""
    tools = Column(JSON, nullable=False, default=list)
    """tools | text[] | 可用工具集合"""
    data_levels = Column(JSON, nullable=False, default=list)
    """data_levels | text[] | 可处理数据等级集合"""
    model_profile_ids = Column(JSON, nullable=False, default=list)
    """model_profile_ids | text[] | 可用模型配置集合"""
    availability = Column(Text, nullable=False, default='available')
    """availability | text | available、busy、paused 或 offline"""
    max_concurrency = Column(Integer, nullable=False, default=1)
    """max_concurrency | integer | 并发上限"""
    current_load = Column(Integer, nullable=False, default=0)
    """current_load | integer | 当前在途任务数"""
    weights = Column(JSON, nullable=False)
    """weights | jsonb | 软打分权重，登记后不得运行时改写"""
    updated_at = Column(DateTime(timezone=True), nullable=False)
    """updated_at | timestamptz | 更新时间"""

    __table_args__ = (
        Index("idx_profile_availability", "availability"),
    )

class DispatchDecision(Base):
    """派发记录 —— 表 dispatch_decision。"""
    __tablename__ = "dispatch_decision"

    dispatch_id = Column(Text, primary_key=True, nullable=False)
    """dispatch_id | text | 派发标识"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=False)
    """task_id | text | 被派发任务"""
    trigger_source = Column(Text, nullable=False)
    """trigger_source | text | ceo、dependency、review_rework、manual 或 timer"""
    candidates = Column(JSON, nullable=False)
    """candidates | jsonb | 候选集与落选原因"""
    selected_agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """selected_agent_id | text | 选中者"""
    score = Column(Numeric(10, 4), nullable=True)
    """score | numeric(10,4) | 选中者得分"""
    blocked_reason = Column(Text, nullable=True)
    """blocked_reason | text | 无候选时的阻塞原因"""
    manual_override = Column(Boolean, nullable=False, default=False)
    """manual_override | boolean | 是否人工改派"""
    created_by = Column(Text, ForeignKey("agent.agent_id"), nullable=True)
    """created_by | text | 操作者"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_dispatch_task", "task_id", "created_at"),
    )

class ModelInvocation(Base):
    """模型调用记录 —— 表 model_invocation。"""
    __tablename__ = "model_invocation"

    invocation_id = Column(Text, primary_key=True, nullable=False)
    """invocation_id | text | 调用标识"""
    agent_id = Column(Text, ForeignKey("agent.agent_id"), nullable=False)
    """agent_id | text | 调用主体"""
    task_id = Column(Text, ForeignKey("task.task_id"), nullable=True)
    """task_id | text | 关联任务"""
    model_profile_id = Column(Text, ForeignKey("model_profile.model_profile_id"), nullable=False)
    """model_profile_id | text | 模型配置"""
    model_id = Column(Text, nullable=False)
    """model_id | text | 模型标识"""
    prompt_digest = Column(Text, nullable=False)
    """prompt_digest | text | 提示词摘要，不存正文"""
    input_tokens = Column(Integer, nullable=False, default=0)
    """input_tokens | integer | 输入词元数"""
    output_tokens = Column(Integer, nullable=False, default=0)
    """output_tokens | integer | 输出词元数"""
    duration_ms = Column(Integer, nullable=False)
    """duration_ms | integer | 调用时长"""
    schema_valid = Column(Boolean, nullable=False)
    """schema_valid | boolean | 输出是否合规"""
    degraded = Column(Boolean, nullable=False, default=False)
    """degraded | boolean | 是否降级路由"""
    data_level = Column(Text, nullable=False)
    """data_level | text | 本次数据等级"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 调用时间"""

    __table_args__ = (
        Index("idx_model_invocation_agent", "agent_id", "created_at"),
    )

class Discipline(Base):
    """学科登记 —— 表 discipline。"""
    __tablename__ = "discipline"

    discipline_code = Column(Text, primary_key=True, nullable=False)
    """discipline_code | text | 学科编号"""
    name = Column(Text, nullable=False)
    """name | text | 学科名称"""
    institute = Column(Text, nullable=False)
    """institute | text | 所属研究院"""
    research_delta = Column(Text, nullable=False)
    """research_delta | text | 研究增量要点"""
    access_order = Column(Integer, nullable=False)
    """access_order | integer | 接入顺序"""
    status = Column(Text, nullable=False)
    """status | text | available、pending 或 blocked"""
    gap_reason = Column(Text, nullable=True)
    """gap_reason | text | 缺口说明"""
    primary_tools = Column(JSON, nullable=False, default=list)
    """primary_tools | text[] | 主工具标识，指向 12 登记册"""
    created_at = Column(DateTime(timezone=True), nullable=False)
    """created_at | timestamptz | 创建时间"""

    __table_args__ = (
        Index("idx_discipline_status", "status"),
    )


Department.organization = relationship("Organization", foreign_keys=[Department.org_id], lazy="select")
Department.department = relationship("Department", foreign_keys=[Department.parent_department_id], lazy="select")
Department.agent = relationship("Agent", foreign_keys=[Department.manager_agent_id], lazy="select")
Agent.organization = relationship("Organization", foreign_keys=[Agent.org_id], lazy="select")
Agent.department = relationship("Department", foreign_keys=[Agent.department_id], lazy="select")
Agent.agent = relationship("Agent", foreign_keys=[Agent.manager_agent_id], lazy="select")
Agent.role = relationship("Role", foreign_keys=[Agent.role_id], lazy="select")
Agent.model_profile = relationship("ModelProfile", foreign_keys=[Agent.model_profile_id], lazy="select")
Membership.project = relationship("Project", foreign_keys=[Membership.project_id], lazy="select")
Membership.agent = relationship("Agent", foreign_keys=[Membership.agent_id], lazy="select")
Membership.role = relationship("Role", foreign_keys=[Membership.role_id], lazy="select")
ModelProfile.model_profile = relationship("ModelProfile", foreign_keys=[ModelProfile.fallback_model_profile_id], lazy="select")
Project.organization = relationship("Organization", foreign_keys=[Project.owner_org_id], lazy="select")
Project.agent = relationship("Agent", foreign_keys=[Project.created_by], lazy="select")
ProjectSettings.project = relationship("Project", foreign_keys=[ProjectSettings.project_id], lazy="select")
Direction.project = relationship("Project", foreign_keys=[Direction.project_id], lazy="select")
Clarification.direction = relationship("Direction", foreign_keys=[Clarification.direction_id], lazy="select")
Clarification.agent = relationship("Agent", foreign_keys=[Clarification.answered_by], lazy="select")
RequirementVersion.project = relationship("Project", foreign_keys=[RequirementVersion.project_id], lazy="select")
RequirementVersion.requirement_version = relationship("RequirementVersion", foreign_keys=[RequirementVersion.base_version_id], lazy="select")
AcceptanceCriterion.requirement_version = relationship("RequirementVersion", foreign_keys=[AcceptanceCriterion.requirement_version_id], lazy="select")
AcceptanceCriterion.agent = relationship("Agent", foreign_keys=[AcceptanceCriterion.owner_agent_id], lazy="select")
Task.project = relationship("Project", foreign_keys=[Task.project_id], lazy="select")
Task.requirement_version = relationship("RequirementVersion", foreign_keys=[Task.requirement_version_id], lazy="select")
Task.task = relationship("Task", foreign_keys=[Task.parent_task_id], lazy="select")
Task.agent = relationship("Agent", foreign_keys=[Task.owner_agent_id], lazy="select")
Task.agent_producer_agent_id = relationship("Agent", foreign_keys=[Task.producer_agent_id], lazy="select")
TaskDependency.task = relationship("Task", foreign_keys=[TaskDependency.task_id], lazy="select")
TaskDependency.task_depends_on_task_id = relationship("Task", foreign_keys=[TaskDependency.depends_on_task_id], lazy="select")
TaskCriterion.task = relationship("Task", foreign_keys=[TaskCriterion.task_id], lazy="select")
TaskCriterion.acceptance_criterion = relationship("AcceptanceCriterion", foreign_keys=[TaskCriterion.criterion_id], lazy="select")
Milestone.project = relationship("Project", foreign_keys=[Milestone.project_id], lazy="select")
Tool.discipline = relationship("Discipline", foreign_keys=[Tool.discipline_code], lazy="select")
ToolVersion.tool = relationship("Tool", foreign_keys=[ToolVersion.tool_id], lazy="select")
ToolCapability.tool = relationship("Tool", foreign_keys=[ToolCapability.tool_id], lazy="select")
Lab.discipline = relationship("Discipline", foreign_keys=[Lab.discipline_code], lazy="select")
Lab.agent = relationship("Agent", foreign_keys=[Lab.owner_agent_id], lazy="select")
LabCapability.lab = relationship("Lab", foreign_keys=[LabCapability.lab_id], lazy="select")
LabCapability.discipline = relationship("Discipline", foreign_keys=[LabCapability.discipline_code], lazy="select")
Job.task = relationship("Task", foreign_keys=[Job.task_id], lazy="select")
Job.tool = relationship("Tool", foreign_keys=[Job.required_tool_id], lazy="select")
JobLease.job = relationship("Job", foreign_keys=[JobLease.job_id], lazy="select")
Run.task = relationship("Task", foreign_keys=[Run.task_id], lazy="select")
Run.job = relationship("Job", foreign_keys=[Run.job_id], lazy="select")
Run.tool = relationship("Tool", foreign_keys=[Run.tool_id], lazy="select")
Run.tool_version_tool_version_id = relationship("ToolVersion", foreign_keys=[Run.tool_version_id], lazy="select")
Artifact.project = relationship("Project", foreign_keys=[Artifact.project_id], lazy="select")
Artifact.agent = relationship("Agent", foreign_keys=[Artifact.created_by], lazy="select")
Artifact.artifact_version = relationship("ArtifactVersion", foreign_keys=[Artifact.current_version_id], lazy="select")
ArtifactVersion.artifact = relationship("Artifact", foreign_keys=[ArtifactVersion.artifact_id], lazy="select")
ArtifactVersion.run = relationship("Run", foreign_keys=[ArtifactVersion.produced_by_run_id], lazy="select")
Evidence.project = relationship("Project", foreign_keys=[Evidence.project_id], lazy="select")
Evidence.run = relationship("Run", foreign_keys=[Evidence.run_id], lazy="select")
Evidence.acceptance_criterion = relationship("AcceptanceCriterion", foreign_keys=[Evidence.criterion_id], lazy="select")
Evidence.artifact_version = relationship("ArtifactVersion", foreign_keys=[Evidence.artifact_version_id], lazy="select")
TestResult.acceptance_criterion = relationship("AcceptanceCriterion", foreign_keys=[TestResult.criterion_id], lazy="select")
TestResult.review = relationship("Review", foreign_keys=[TestResult.review_id], lazy="select")
Review.task = relationship("Task", foreign_keys=[Review.task_id], lazy="select")
Review.requirement_version = relationship("RequirementVersion", foreign_keys=[Review.requirement_version_id], lazy="select")
Review.agent = relationship("Agent", foreign_keys=[Review.reviewer_agent_id], lazy="select")
Approval.project = relationship("Project", foreign_keys=[Approval.project_id], lazy="select")
Approval.agent = relationship("Agent", foreign_keys=[Approval.approver_agent_id], lazy="select")
Release.project = relationship("Project", foreign_keys=[Release.project_id], lazy="select")
Release.requirement_version = relationship("RequirementVersion", foreign_keys=[Release.requirement_version_id], lazy="select")
Release.agent = relationship("Agent", foreign_keys=[Release.created_by], lazy="select")
ReleaseItem.release = relationship("Release", foreign_keys=[ReleaseItem.release_id], lazy="select")
ReleaseItem.artifact_version = relationship("ArtifactVersion", foreign_keys=[ReleaseItem.artifact_version_id], lazy="select")
Signoff.release = relationship("Release", foreign_keys=[Signoff.release_id], lazy="select")
Signoff.agent = relationship("Agent", foreign_keys=[Signoff.signer_agent_id], lazy="select")
Event.project = relationship("Project", foreign_keys=[Event.project_id], lazy="select")
Outbox.event = relationship("Event", foreign_keys=[Outbox.event_id], lazy="select")
AuditEntry.project = relationship("Project", foreign_keys=[AuditEntry.project_id], lazy="select")
Thread.project = relationship("Project", foreign_keys=[Thread.project_id], lazy="select")
Message.thread = relationship("Thread", foreign_keys=[Message.thread_id], lazy="select")
Message.agent = relationship("Agent", foreign_keys=[Message.sender_agent_id], lazy="select")
Message.task = relationship("Task", foreign_keys=[Message.task_id], lazy="select")
Meeting.project = relationship("Project", foreign_keys=[Meeting.project_id], lazy="select")
MeetingStatement.meeting = relationship("Meeting", foreign_keys=[MeetingStatement.meeting_id], lazy="select")
MeetingStatement.agent = relationship("Agent", foreign_keys=[MeetingStatement.speaker_agent_id], lazy="select")
Decision.meeting = relationship("Meeting", foreign_keys=[Decision.meeting_id], lazy="select")
ActionItem.meeting = relationship("Meeting", foreign_keys=[ActionItem.meeting_id], lazy="select")
ActionItem.agent = relationship("Agent", foreign_keys=[ActionItem.owner_agent_id], lazy="select")
ActionItem.task = relationship("Task", foreign_keys=[ActionItem.task_id], lazy="select")
KnowledgeSource.project = relationship("Project", foreign_keys=[KnowledgeSource.project_id], lazy="select")
Citation.knowledge_source = relationship("KnowledgeSource", foreign_keys=[Citation.source_id], lazy="select")
MemoryEntry.agent = relationship("Agent", foreign_keys=[MemoryEntry.agent_id], lazy="select")
MemoryEntry.project = relationship("Project", foreign_keys=[MemoryEntry.project_id], lazy="select")
MemoryEntry.memory_entry = relationship("MemoryEntry", foreign_keys=[MemoryEntry.supersedes], lazy="select")
MemorySource.memory_entry = relationship("MemoryEntry", foreign_keys=[MemorySource.entry_id], lazy="select")
AgentProfile.agent = relationship("Agent", foreign_keys=[AgentProfile.agent_id], lazy="select")
DispatchDecision.task = relationship("Task", foreign_keys=[DispatchDecision.task_id], lazy="select")
DispatchDecision.agent = relationship("Agent", foreign_keys=[DispatchDecision.selected_agent_id], lazy="select")
DispatchDecision.agent_created_by = relationship("Agent", foreign_keys=[DispatchDecision.created_by], lazy="select")
ModelInvocation.agent = relationship("Agent", foreign_keys=[ModelInvocation.agent_id], lazy="select")
ModelInvocation.task = relationship("Task", foreign_keys=[ModelInvocation.task_id], lazy="select")
ModelInvocation.model_profile = relationship("ModelProfile", foreign_keys=[ModelInvocation.model_profile_id], lazy="select")
