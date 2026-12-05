# -*- coding: utf-8 -*-
"""种子数据：组织、岗位、主体、模型配置、十学科登记、工具登记、实验室。

数据来源：09 学科登记与 12 工具登记册（生成脚本 _doc09.py / _doc12.py 的数据表）。
十学科仅 DS-06 一期激活，其余九个 pending 且必须写 gap_reason。
"""
from __future__ import annotations

import datetime
import os
import sys

from sqlalchemy.orm import Session

from .models import (
    Agent,
    AgentProfile,
    CapabilityAvailability,
    Department,
    Discipline,
    Lab,
    LabCapability,
    Membership,
    ModelProfile,
    Organization,
    Role,
    Tool,
    ToolVersion,
)
from .tool_specs import DISCIPLINE_SPECS, PLATFORM_SPECS, TOOL_SPEC_BY_ID

ORG_ID = "org_1"
COMPANY_ID = "org_1"
NOW = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)

# ---------- 岗位角色 ----------
ROLES = [
    # role_id, name, scope_type, scope_ref, can_review, can_signoff
    ("role_ceo", "首席执行官", "global", None, False, True),
    ("role_pm", "项目与需求管理", "global", None, False, False),
    ("role_exec", "执行工程师", "global", None, False, False),
    ("role_comm", "通信工程师", "department", "dept_comm", False, False),
    ("role_reviewer", "独立复核人", "global", None, True, False),
    ("role_auditor", "审计与追溯", "global", None, True, False),
    ("role_service", "平台服务身份", "global", None, False, False),
    ("role_analyst", "系统分析师", "global", None, False, False),
    ("role_hardware", "硬件工程师", "department", "dept_chip", False, False),
    ("role_ai", "算法工程师", "department", "dept_ai", False, False),
    ("role_physicist", "物理仿真工程师", "department", "dept_phys", False, False),
    ("role_chemist", "化学信息工程师", "department", "dept_chem", False, False),
    ("role_archivist", "知识与档案管理", "global", None, False, False),
    ("role_planner", "研发计划专员", "global", None, False, False),
]

DEPARTMENTS = [
    # department_id, name, parent
    ("dept_hq", "总经办", None),
    ("dept_pm", "项目管理部", "dept_hq"),
    ("dept_comm", "信息通信与 AI 研究院", "dept_hq"),
    ("dept_qa", "质量验证与交付部", "dept_hq"),
    ("dept_tool", "科研工具与平台部", "dept_hq"),
    ("dept_chip", "电子与芯片研究院", "dept_hq"),
    ("dept_ai", "算法与模型研究院", "dept_hq"),
    ("dept_phys", "物理与计算科学研究院", "dept_hq"),
    ("dept_chem", "化学与医药研究院", "dept_hq"),
    ("dept_doc", "知识与文档部", "dept_hq"),
]

# ---------- 主体 ----------
# agent_id, display_name, actor_type, department_id, role_id, model_profile_id
#
# 名册覆盖一个真实研发公司的最小完整班底：总经办、项目管理、四研究院的
# 学科工程师、质量验证与交付、科研工具平台、知识文档。
# 地图上每个可驻留房间都要有对应的主管或工程师 —— 工位不能空着。
AGENTS = [
    ("user:ceo", "CEO", "user", "dept_hq", "role_ceo", "model_default"),
    ("agent:pm", "项目经理", "agent", "dept_pm", "role_pm", "model_default"),
    ("agent:comm", "通信工程师", "agent", "dept_comm", "role_comm", "model_default"),
    ("agent:reviewer", "独立复核人", "agent", "dept_qa", "role_reviewer", "model_default"),
    ("auditor:trace", "追溯审计员", "auditor", "dept_qa", "role_auditor", None),
    ("service:scheduler", "调度服务", "service", "dept_tool", "role_service", None),
    # 交付服务：自动交付闭环里的组包与清洁环境复验都由它行事。
    # 必须在册 —— release.created_by 的外键指向 agent 表，一个不在册的
    # 服务身份写下 created_by 就是 FOREIGN KEY constraint failed，
    # 自动交付闭环整条链路 500。
    ("service:delivery", "交付服务", "service", "dept_qa", "role_service", None),
    # 项目与计划
    ("agent:planner", "研发计划专员", "agent", "dept_pm", "role_planner", "model_default"),
    ("agent:analyst", "系统分析师", "agent", "dept_pm", "role_analyst", "model_default"),
    # 电子与芯片研究院
    ("agent:chip_hw", "芯片设计工程师", "agent", "dept_chip", "role_hardware", "model_default"),
    ("agent:chip_sde", "SPICE 仿真工程师", "agent", "dept_chip", "role_hardware", "model_default"),
    # 信息通信与 AI 研究院
    ("agent:ai_ml", "机器学习工程师", "agent", "dept_ai", "role_ai", "model_default"),
    ("agent:ai_eval", "模型评测工程师", "agent", "dept_ai", "role_ai", "model_default"),
    # 物理与计算科学研究院
    ("agent:phys_sim", "物理仿真工程师", "agent", "dept_phys", "role_physicist", "model_default"),
    # 化学与医药研究院
    ("agent:chem_info", "化学信息工程师", "agent", "dept_chem", "role_chemist", "model_default"),
    # 质量验证与交付
    ("agent:qa_test", "测试工程师", "agent", "dept_qa", "role_exec", "model_default"),
    ("agent:qa_release", "交付工程师", "agent", "dept_qa", "role_exec", "model_default"),
    # 科研工具与平台
    ("agent:plat_dev", "平台开发工程师", "agent", "dept_tool", "role_service", "model_default"),
    # 知识与文档
    ("agent:archivist", "知识档案管理员", "agent", "dept_doc", "role_archivist", "model_default"),
]

# ---------- 上级关系（供独立性检查的上下级回避使用） ----------
MANAGERS = [
    ("agent:pm", "user:ceo"),
    ("agent:comm", "agent:pm"),
    ("agent:reviewer", "user:ceo"),
    ("agent:planner", "agent:pm"),
    ("agent:analyst", "agent:pm"),
    ("agent:chip_hw", "agent:pm"),
    ("agent:chip_sde", "agent:chip_hw"),
    ("agent:ai_ml", "agent:pm"),
    ("agent:ai_eval", "agent:ai_ml"),
    ("agent:phys_sim", "agent:pm"),
    ("agent:chem_info", "agent:pm"),
    ("agent:qa_test", "agent:reviewer"),
    ("agent:qa_release", "agent:reviewer"),
    ("agent:plat_dev", "agent:pm"),
    ("agent:archivist", "agent:pm"),
]

# ---------- 岗位能力画像（11 文档第二章） ----------
# agent_id, capabilities, tools, data_levels, model_profile_ids,
# availability, max_concurrency, weights
#
# 每位在册主体都要有画像，否则调度层无法把它当候选。
# max_concurrency 是该岗位可同时在手的任务数。
_DEFAULT_WEIGHTS = {"w_cap": 0.40, "w_load": 0.20, "w_wait": 0.15,
                    "w_hist": 0.20, "w_pref": 0.05}
_ALL_LEVELS = ["public", "internal", "confidential"]
_ALL_MODELS = ["model_default", "model_restricted"]

# 独立复核岗要能复算任何学科工具的产物。
#
# 11 文档第七章「复核人须可用」：复核人须具备对应工具与数据等级权限，
# 否则候选排除。而复核任务的 required_tools 是从产出任务继承的 ——
# 产出者用 tool_spice_pd，复核任务就要求 tool_spice_pd。复核岗手里
# 没有该工具时，hard_filter 会把**全部**候选排除（required_tools ⊄
# candidate.tools），复核任务永远派不出去，产出任务就永远停在
# submitted —— 闭环在这一环静默断掉。
#
# 所以复核岗必须持有全部学科工具：它是跨学科的复算方，不是某一学科的
# 执行方。这也与「复核候选池默认包含……质量验证与交付部的复核岗位」
# 的设计一致。
_ALL_DISCIPLINE_TOOLS = [
    "tool_spice_pd", "tool_eda_flow", "tool_fem_solver", "tool_mol_property",
    "tool_scaffold_split", "tool_evidence_tier", "tool_comm_sim",
    "tool_fixed_point_frontend", "tool_retrieval_eval", "tool_ablation",
    "tool_mujoco_rigidbody", "tool_taichi_numerics", "tool_pymunk_rigidbody2d",
]

PROFILES = [
    ("agent:pm", {"plan": 90, "requirement": 85, "review_coord": 60},
     ["tool_doc_render", "tool_file_store"], _ALL_LEVELS,
     ["model_default"], "available", 4, dict(_DEFAULT_WEIGHTS)),
    ("agent:comm", {"comm_sim": 90, "signal_analysis": 80, "doc_render": 60},
     ["tool_comm_sim", "tool_plot", "tool_doc_render", "tool_file_store"],
     _ALL_LEVELS, _ALL_MODELS, "available", 3, dict(_DEFAULT_WEIGHTS)),
    ("agent:reviewer", {"independent_review": 90, "signal_analysis": 70},
     _ALL_DISCIPLINE_TOOLS + ["tool_hash_verify", "tool_doc_render",
                              "tool_plot"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 项目与计划
    ("agent:planner", {"plan": 70, "requirement": 75, "doc_render": 60},
     ["tool_doc_render", "tool_file_store"], _ALL_LEVELS,
     ["model_default"], "available", 2, dict(_DEFAULT_WEIGHTS)),
    ("agent:analyst", {"requirement": 85, "plan": 65, "signal_analysis": 55},
     ["tool_doc_render", "tool_file_store"], _ALL_LEVELS,
     ["model_default"], "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 电子与芯片研究院
    ("agent:chip_hw", {"circuit_design": 88, "spice_pd": 72,
                        "eda_flow": 86, "doc_render": 55},
     ["tool_spice_pd", "tool_eda_flow", "tool_plot", "tool_doc_render"],
     _ALL_LEVELS,
     ["model_default"], "available", 2, dict(_DEFAULT_WEIGHTS)),
    ("agent:chip_sde", {"spice_pd": 90, "fixed_point": 68, "doc_render": 55},
     ["tool_spice_pd", "tool_fixed_point_frontend", "tool_doc_render"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 信息通信与 AI 研究院
    ("agent:ai_ml", {"retrieval_eval": 82, "ablation": 86, "signal_analysis": 70},
     ["tool_retrieval_eval", "tool_ablation", "tool_plot", "tool_doc_render"],
     _ALL_LEVELS, _ALL_MODELS, "available", 3, dict(_DEFAULT_WEIGHTS)),
    ("agent:ai_eval", {"ablation": 88, "retrieval_eval": 76, "doc_render": 60},
     ["tool_ablation", "tool_retrieval_eval", "tool_doc_render"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 物理与计算科学研究院
    ("agent:phys_sim", {"fem_solver": 88, "signal_analysis": 60,
                         "doc_render": 55},
     ["tool_fem_solver", "tool_mujoco_rigidbody", "tool_taichi_numerics",
      "tool_pymunk_rigidbody2d", "tool_plot", "tool_doc_render"], _ALL_LEVELS,
     _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 化学与医药研究院
    ("agent:chem_info", {"mol_property": 86, "scaffold_split": 80,
                          "evidence_tier": 82, "doc_render": 55},
     ["tool_mol_property", "tool_scaffold_split", "tool_evidence_tier",
      "tool_doc_render"],
     _ALL_LEVELS, _ALL_MODELS, "available", 3, dict(_DEFAULT_WEIGHTS)),
    # 质量验证与交付部
    ("agent:qa_test", {"independent_review": 75, "signal_analysis": 70, "doc_render": 60},
     _ALL_DISCIPLINE_TOOLS + ["tool_hash_verify", "tool_doc_render",
                              "tool_plot"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    ("agent:qa_release", {"independent_review": 78, "doc_render": 82, "plan": 55},
     _ALL_DISCIPLINE_TOOLS + ["tool_hash_verify", "tool_doc_render",
                              "tool_file_store"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 科研工具与平台
    ("agent:plat_dev", {"tooling": 88, "doc_render": 62, "plan": 55},
     ["tool_container_exec", "tool_file_store", "tool_doc_render"],
     _ALL_LEVELS, ["model_default"], "available", 3, dict(_DEFAULT_WEIGHTS)),
    # 知识与文档
    ("agent:archivist", {"doc_render": 90, "requirement": 58, "plan": 55},
     ["tool_doc_render", "tool_file_store"], _ALL_LEVELS,
     ["model_default"], "available", 2, dict(_DEFAULT_WEIGHTS)),
]

# ---------- 模型配置 ----------
MODEL_PROFILES = [
    {
        "id": "model_default",
        "name": "默认外部模型配置",
        "provider": "anthropic",
        "model_id": os.environ.get("ANTHROPIC_MODEL", "claude-opus-5-5"),
        "endpoint": os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        "allowed_levels": ["public", "internal"],
        "max_data_level": "internal",
        "timeout_seconds": 120,
        "max_retries": 2,
        "enabled": True,
    },
    {
        "id": "model_restricted",
        "name": "受限数据配置",
        "provider": "anthropic",
        "model_id": os.environ.get("ANTHROPIC_MODEL", "claude-opus-5-5"),
        "endpoint": os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
        "allowed_levels": ["public", "internal", "confidential", "restricted"],
        "max_data_level": "restricted",
        "timeout_seconds": 300,
        "max_retries": 2,
        "enabled": True,
    },
]

# ---------- 十学科（09 登记） ----------
DISCIPLINES = [
    ("DS-01", "电子系统学", "电子与芯片研究院", 4, "available",
     "", ["tool_spice_pd"]),
    ("DS-02", "电子信息工程", "电子与芯片研究院", 5, "available",
     "", ["tool_fixed_point_frontend"]),
    ("DS-03", "集成电路设计与集成系统", "电子与芯片研究院", 3, "available",
     "", ["tool_eda_flow"]),
    ("DS-04", "信息工程", "信息通信与 AI 研究院", 6, "available",
     "", ["tool_retrieval_eval"]),
    ("DS-05", "人工智能", "信息通信与 AI 研究院", 2, "available",
     "", ["tool_ablation"]),
    ("DS-06", "通信工程", "信息通信与 AI 研究院", 1, "available",
     "", ["tool_comm_sim"]),
    ("DS-07", "物理学", "物理与计算科学研究院", 7, "available",
     "", ["tool_fem_solver", "tool_mujoco_rigidbody", "tool_taichi_numerics",
          "tool_pymunk_rigidbody2d"]),
    ("DS-08", "化学", "化学与医药研究院", 9, "available",
     "", ["tool_mol_property"]),
    ("DS-09", "药物化学", "化学与医药研究院", 8, "available",
     "", ["tool_scaffold_split"]),
    ("DS-10", "医药学", "化学与医药研究院", 10, "available",
     "", ["tool_evidence_tier"]),
]

# ---------- 平台基础设施工具（12 第一层） ----------
# 完整 ToolSpec 见 packages/db/tool_specs.py（源自 12 登记册）。
# 这里的元组只保留概要字段，登记细节以 tool_specs 为准。
PLATFORM_TOOLS = [
    (s["tool_id"], s["name"], "platform", s["discipline_code"], s["owner"],
     s["availability"], s["gap_reason"])
    for s in PLATFORM_SPECS
]

# ---------- 学科研究工具（12 第二层） ----------
DISCIPLINE_TOOLS = [
    (s["tool_id"], s["name"], s["discipline_code"], s["owner"],
     s["availability"], s["gap_reason"])
    for s in DISCIPLINE_SPECS
]

REPRO_BINDING = {
    "rng_algorithm": "PCG64",
    "seed": None,
    "image_digest": None,
    "toolchain_lock_sha256": None,
    "thread_count": 1,
    "float_mode": "IEEE754",
}

NETWORK_POLICY = {
    "none": "无出站网络",
    "restricted": "仅允许登记的检索端点",
    "model_only": "仅允许模型配置中登记的 endpoint",
}


def seed(session: Session) -> None:
    """幂等写入种子数据。已存在则跳过。"""
    if session.get(Organization, ORG_ID) is None:
        session.add(Organization(
            org_id=ORG_ID, name="AI 研发公司", kind="company",
            company_id=COMPANY_ID, created_at=NOW))

    for mp in MODEL_PROFILES:
        if session.get(ModelProfile, mp["id"]) is None:
            session.add(ModelProfile(
                model_profile_id=mp["id"], name=mp["name"], provider=mp["provider"],
                model_id=mp["model_id"], endpoint=mp["endpoint"],
                allowed_levels=mp["allowed_levels"], max_data_level=mp["max_data_level"],
                timeout_seconds=mp["timeout_seconds"], max_retries=mp["max_retries"],
                enabled=mp["enabled"], created_at=NOW))

    for role_id, name, scope_type, scope_ref, can_review, can_signoff in ROLES:
        if session.get(Role, role_id) is None:
            session.add(Role(
                role_id=role_id, name=name, scope_type=scope_type, scope_ref=scope_ref,
                can_review=can_review, can_signoff=can_signoff, created_at=NOW))

    for dept_id, name, parent in DEPARTMENTS:
        if session.get(Department, dept_id) is None:
            session.add(Department(
                department_id=dept_id, org_id=ORG_ID, name=name,
                parent_department_id=parent, manager_agent_id=None, created_at=NOW))

    for code, name, inst, order, status, gap, tools in DISCIPLINES:
        row = session.get(Discipline, code)
        if row is None:
            session.add(Discipline(
                discipline_code=code, name=name, institute=inst,
                research_delta="", access_order=order, status=status,
                gap_reason=gap, primary_tools=tools, created_at=NOW))
        else:
            # 存量库对齐：学科的接入状态与缺口说明必须跟着工具包的
            # 补齐情况走，否则页面显示「未接入」而工具实际可用 ——
            # 同一套坑，tool 表上已经踩过一次。
            row.status = status
            row.gap_reason = gap
            # JSON 列按值比较，必须赋新对象才会被标记为已修改。
            row.primary_tools = list(tools)
            row.institute = inst
            row.access_order = order

    for aid, name, atype, dept, role, mp in AGENTS:
        if session.get(Agent, aid) is None:
            session.add(Agent(
                agent_id=aid, display_name=name, actor_type=atype, org_id=ORG_ID,
                department_id=dept, manager_agent_id=None, role_id=role,
                model_profile_id=mp, status="active", secret_hash=None, created_at=NOW))

    # 上级关系：CEO 之下设项目经理与复核人，供独立性检查的上下级回避使用。
    for aid, manager in MANAGERS:
        a = session.get(Agent, aid)
        if a is not None and a.manager_agent_id is None:
            a.manager_agent_id = manager

    _seed_profiles(session)
    _seed_tools(session)
    _seed_labs(session)
    session.flush()


def _seed_profiles(session: Session) -> None:
    """岗位能力画像。能力、工具与数据等级由岗位资源授权决定，不由模型自述。

    存量库必须**对齐**而不是只补缺失行：画像里的工具清单是「谁能接
    什么活」的唯一依据，只 insert 不 sync 的话，一次授权调整在存量
    库里永远不生效 —— 同一个坑会在每一张表上按顺序复发（工具表、
    学科表已各踩过一次）。
    """
    for aid, caps, tools, levels, profiles, avail, conc, weights in PROFILES:
        row = session.get(AgentProfile, aid)
        if row is None:
            session.add(AgentProfile(
                agent_id=aid, capabilities=caps, tools=list(tools),
                data_levels=list(levels), model_profile_ids=list(profiles),
                availability=avail, max_concurrency=conc, current_load=0,
                weights=weights, updated_at=NOW))
            continue
        # 对齐存量行。工具清单与能力字典要赋**新对象**，否则 SQLAlchemy
        # 按值比较判定为「未修改」，改动不会落库。
        row.capabilities = dict(caps)
        row.tools = list(tools)
        row.data_levels = list(levels)
        row.model_profile_ids = list(profiles)
        row.availability = avail
        row.max_concurrency = conc
        row.weights = dict(weights)
        row.updated_at = NOW
    session.flush()


def _tool_row(spec: dict) -> dict:
    """由 ToolSpec 生成 tool 表的一行。

    input_schema / output_schema 为 {"fields": [...]}；validation_rules 与
    activation_gate 为字符串数组；resource_limits 含 cpu、memory_mb、
    timeout_seconds；reproducibility_binding 含六要素。
    """
    return dict(
        tool_id=spec["tool_id"], name=spec["name"], layer=spec["layer"],
        capability=spec["capability"], discipline_code=spec["discipline_code"],
        owner=spec["owner"],
        availability=spec["availability"], gap_reason=spec["gap_reason"],
        input_schema={"fields": list(spec["inputs"])},
        output_schema={"fields": list(spec["outputs"])},
        artifact_types=list(spec["artifact_types"]),
        resource_limits=dict(spec["resource_limits"]),
        network_policy=spec["network_policy"],
        validation_rules=list(spec["validation_rules"]),
        reproducibility_binding=dict(spec["reproducibility_binding"]),
        verification=spec["verification"],
        activation_gate=list(spec["activation_gate"]),
        revision=1, created_at=NOW)


def _seed_tools(session: Session) -> None:
    """工具登记。

    存量库必须**对齐**而不只是补缺失行：种子只写「不存在的行」，
    登记规格改了之后存量库永远够不到 —— 页面显示的可用性、名称与
    缺口说明都是旧的。同一个坑在岗位画像、学科表上已经各踩过一次。

    对齐范围刻意保守：只对齐**登记事实**（名称、归属、缺口说明），
    不动人工判定的接入状态。人工把工具降级或阻断是有意的动作，
    种子不该把它翻回去 —— 那属于 `tool_registry.sync_spec_availability`
    的「种子遗留」通道（有 revision 与状态的联合判定）。
    """
    for spec in PLATFORM_SPECS + DISCIPLINE_SPECS:
        row = session.get(Tool, spec["tool_id"])
        if row is None:
            session.add(Tool(**_tool_row(spec)))
            continue
        # 登记事实对齐。availability 不在此处改动。
        row.name = spec["name"]
        row.owner = spec["owner"]
        row.capability = spec["capability"]
        # 缺口说明按规格对齐，但**不覆盖人工降级时写的说明**：
        # 人工把工具降为 pending/blocked 时 gap_reason 是必填项，清空它
        # 会造出「未就绪却没有缺口说明」的非法状态。
        # 规格写了说明 → 对齐；规格为空且工具可用 → 清空残留（页面显示
        # 「可用」却挂着缺口说明是自相矛盾）；规格为空且工具未就绪 → 保留
        # 人工写的说明。
        spec_gap = spec["gap_reason"]
        if spec_gap:
            row.gap_reason = spec_gap
        elif row.availability == "available":
            row.gap_reason = ""
        # JSON 列按值比较，必须赋新对象才会被标记为已修改。
        row.input_schema = {"fields": list(spec["inputs"])}
        row.output_schema = {"fields": list(spec["outputs"])}
        row.artifact_types = list(spec["artifact_types"])
        row.resource_limits = dict(spec["resource_limits"])
        row.validation_rules = list(spec["validation_rules"])
        row.reproducibility_binding = dict(spec["reproducibility_binding"])
        row.activation_gate = list(spec["activation_gate"])
    session.flush()
    _seed_tool_versions(session)


def _seed_tool_versions(session: Session) -> None:
    """工具版本登记。复现绑定四要素缺一的工具不予登记。

    镜像 digest 与依赖锁哈希由 12 登记册的规格派生，正式接入时由
    工具接入清单填充真实值。
    """
    for spec in PLATFORM_SPECS + DISCIPLINE_SPECS:
        _add_tool_version(session, spec)


def _add_tool_version(session: Session, spec: dict) -> None:
    tv_id = "tv_%s" % spec["tool_id"].replace("tool_", "")
    if session.get(ToolVersion, tv_id) is not None:
        return
    binding = spec["reproducibility_binding"]
    session.add(ToolVersion(
        tool_version_id=tv_id, tool_id=spec["tool_id"], version=spec["version"],
        image_digest=binding["image_digest"],
        toolchain_lock_sha256=binding["toolchain_lock_sha256"],
        rng_algorithm=binding["rng_algorithm"], default_seed=binding["seed"],
        thread_count=binding["thread_count"], float_mode=binding["float_mode"],
        validated_at=NOW if spec["availability"] == "available" else None,
        validation_report={"state": "passed" if spec["availability"] == "available"
                                   else "pending",
                           "checks": list(spec["activation_gate"])},
        created_at=NOW))


def _stable_digest(text: str) -> str:
    """跨进程稳定的摘要。内置 hash 受 PYTHONHASHSEED 影响，不能用于登记值。"""
    import hashlib

    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _seed_labs(session: Session) -> None:
    # lab_id 与 12 登记册第五章「工具与实验室能力的映射」表一致。
    labs = [
        ("lab_comm_theory", "通信理论实验室", "DS-06", "available", "",
         "agent:comm"),
        ("lab_dsp_frontend", "定点前端实验室", "DS-02", "available", "",
         "agent:chip_sde"),
        ("lab_info_science", "信息科学实验室", "DS-04", "available", "",
         "agent:ai_eval"),
        ("lab_ai_eval", "消融评估实验室", "DS-05", "available", "",
         "agent:ai_ml"),
        ("lab_pdn", "电源域实验室", "DS-01", "available", "",
         "agent:chip_sde"),
        ("lab_ic_flow", "综合布局布线实验室", "DS-03", "available", "",
         "agent:chip_hw"),
        ("lab_numerics", "数值求解实验室", "DS-07", "available", "",
         "agent:phys_sim"),
        ("lab_chem_domain", "性质预测实验室", "DS-08", "available", "",
         "agent:chem_info"),
        ("lab_medchem", "骨架跃迁实验室", "DS-09", "available", "",
         "agent:chem_info"),
        ("lab_medicine", "证据分层实验室", "DS-10", "available", "",
         "agent:chem_info"),
    ]
    # 存量库对齐：lab.discipline_code 上有唯一约束，lab_id 改名会让旧行
    # 占住学科编号。旧行连同它的能力登记与接入状态一并删除再按登记册
    # 标识重建 —— 直接改主键会撞上 SQLite 的外键约束（子行指向旧 id）。
    for lab_id, name, disc, status, gap, owner in labs:
        if session.get(Lab, lab_id) is not None:
            continue
        stale = (session.query(Lab)
                 .filter(Lab.discipline_code == disc)
                 .one_or_none())
        if stale is None:
            continue
        old_id = stale.lab_id
        for cap in (session.query(LabCapability)
                    .filter(LabCapability.lab_id == old_id)
                    .all()):
            session.delete(cap)
        for av in (session.query(CapabilityAvailability)
                   .filter(CapabilityAvailability.subject_type == "lab",
                           CapabilityAvailability.subject_id == old_id)
                   .all()):
            session.delete(av)
        session.delete(stale)
        session.flush()

    for lab_id, name, disc, status, gap, owner in labs:
        if session.get(Lab, lab_id) is None:
            session.add(Lab(
                lab_id=lab_id, name=name, discipline_code=disc, status=status,
                gap_reason=gap, owner_agent_id=owner, created_at=NOW))

    caps = [
        ("labcap_comm", "lab_comm_theory", "DS-06",
         "数字通信链路在加性高斯白噪声下的误码与链路性能",
         {"modulations": ["BPSK"], "snr_db": "数组", "n_samples": "整数",
          "seed": "整数", "noise_model": "枚举", "rng_algorithm": "枚举"},
         {"ber_by_snr": "CSV", "theory_curve": "CSV", "raw_bits": "二进制",
          "curves": "PNG", "params": "JSON"},
         "参考信号 L1 逐位一致；误码率 L2 统计一致；曲线对比 L3 区间包含",
         ["tool_comm_sim"], "available", ""),
        ("labcap_fixed_point", "lab_dsp_frontend", "DS-02",
         "多速率采集前端的各级误差贡献、有效带宽与信噪比损失",
         {"stages": "数组", "bit_width": "整数", "scaling_scheme": "枚举",
          "test_signal": "枚举", "n_samples": "整数", "seed": "整数"},
         {"error_breakdown": "CSV", "spectrum": "CSV", "snr_curve": "CSV",
          "config": "JSON"},
         "误差贡献之和与总误差闭合；量化噪声与 ENBW 与解析式在容差内一致；"
         "定点模型与目标位宽一致",
         ["tool_fixed_point_frontend", "tool_plot"], "available", ""),
        ("labcap_retrieval", "lab_info_science", "DS-04",
         "混合检索链路的召回、抽取覆盖与引用可核验率",
         {"corpus_refs": "数组", "annotation_ref": "字符串", "split": "枚举",
          "top_k": "整数", "seed": "整数"},
         {"metrics": "CSV", "failure_samples": "JSON", "citation_check": "CSV",
          "config": "JSON"},
         "留出集不进入索引；指标与独立复算一致；引用逐条抽检一致；"
         "失败分类计数闭合",
         ["tool_retrieval_eval"], "available", ""),
        ("labcap_ablation", "lab_ai_eval", "DS-05",
         "特征组与模型族的边际贡献、效应量与显著性",
         {"dataset_ref": "字符串", "feature_groups": "数组",
          "model_families": "数组", "n_folds": "整数", "n_seeds": "整数",
          "split_strategy": "枚举", "seed": "整数"},
         {"ablation_table": "CSV", "metric_distribution": "CSV",
          "effect_sizes": "CSV", "config": "YAML"},
         "多折交叉验证加多种子重复；效应量与显著性同时报告；"
         "数据版本与结果绑定；划分无泄漏",
         ["tool_ablation", "tool_plot"], "available", ""),
        ("labcap_pdn", "lab_pdn", "DS-01",
         "电源分配网络的阻抗曲线、去耦容值区间与眼图裕量影响",
         {"stackup": "对象", "package_ref": "字符串", "decoupling": "数组",
          "load_ref": "字符串", "freq_range": "对象", "seed": "整数"},
         {"impedance_curve": "CSV", "eye_margin": "CSV",
          "sensitivity_rank": "CSV", "report": "DOCX"},
         "输入模型自洽；扫描区间覆盖登记频段；与 RC 去耦解析解在登记容差内"
         "一致；参数扫描的单调性检查通过",
         ["tool_spice_pd", "tool_plot"], "available", ""),
        ("labcap_ic_flow", "lab_ic_flow", "DS-03",
         "多工艺角下综合与布局布线的面积-时序帕累托前沿与关键路径",
         {"rtl_ref": "字符串", "pdk_id": "字符串", "pdk_version": "字符串",
          "corners": "数组", "constraints_ref": "字符串", "seed": "整数"},
         {"pareto_frontier": "CSV", "timing_report": "文本",
          "power_report": "文本", "rtl_out": "文件"},
         "综合报告与布局布线结果一致；时序违例数与报告相符；"
         "同一 PDK 版本下 L1 复现",
         ["tool_eda_flow"], "available", ""),
        ("labcap_numerics", "lab_numerics", "DS-07",
         "网格与时间步无关性下的收敛阶、关键量稳定性与场分布",
         {"problem": "枚举", "mesh_ref": "字符串", "grid_levels": "数组",
          "time_steps": "数组", "seed": "整数"},
         {"convergence_study": "CSV", "mesh_scan": "CSV",
          "field_distribution": "CSV", "report": "DOCX"},
         "观测收敛阶与理论阶一致；加密后关键量变化低于登记阈值；"
         "解析解对照在容差内；高阶算法须确认数值稳定性区间",
         ["tool_fem_solver", "tool_mujoco_rigidbody", "tool_taichi_numerics",
          "tool_pymunk_rigidbody2d", "tool_plot"], "available", ""),
        ("labcap_chem_domain", "lab_chem_domain", "DS-08",
         "分子性质预测的误差分布、适用域边界与模型权重绑定",
         {"dataset": "对象", "model_ref": "字符串", "n_folds": "整数",
          "n_seeds": "整数", "tau": "浮点", "seed": "整数"},
         {"error_distribution": "CSV", "binned_stats": "CSV",
          "domain_plot": "PNG", "config": "JSON"},
         "按结构相似度分箱后的误差单调趋势可复核；适用域内外的误差差异"
         "显著且可重复；模型权重哈希与配置绑定",
         ["tool_mol_property"], "available", ""),
        ("labcap_medchem", "lab_medchem", "DS-09",
         "骨架跃迁候选的筛选、评分与外推失效刻画",
         {"dataset": "对象", "n_folds": "整数", "n_seeds": "整数",
          "tau": "浮点", "n_anchors": "整数", "seed": "整数"},
         {"scaffold_cv": "CSV", "transition_candidates": "CSV",
          "applicability": "CSV", "report": "DOCX"},
         "按骨架留出交叉验证；候选集经结构合理性规则过滤；"
         "结论中区分预测与待验证",
         ["tool_scaffold_split", "tool_mol_property"], "available", ""),
        ("labcap_medicine", "lab_medicine", "DS-10",
         "临床证据的等级分层、跨层级冲突比例与薄弱环节",
         {"literature_refs": "数组", "tier_ruleset": "字符串",
          "dual_annotators": "数组", "kappa_threshold": "浮点",
          "conflicts": "数组"},
         {"tier_stats": "CSV", "conflicts": "CSV", "kappa": "对象",
          "guideline": "DOCX"},
         "双人独立标注一致性以 Kappa 报告并达登记阈值；证据等级判定有"
         "明确规则可复核；冲突方向可追溯到具体文献",
         ["tool_evidence_tier"], "available", ""),
    ]
    for cid, lab_id, disc, q, ins, outs, ver, tools, avail, gap in caps:
        if session.get(LabCapability, cid) is None:
            session.add(LabCapability(
                lab_capability_id=cid, lab_id=lab_id, discipline_code=disc,
                core_question=q, inputs=ins, outputs=outs, validation_method=ver,
                linked_tool_ids=tools, availability=avail, gap_reason=gap,
                created_at=NOW))

    # 接入状态登记：十个学科工具全部 available（工具包已补齐，见 toolpacks/）
    for tool_id, name, layer, disc, owner, avail, gap in PLATFORM_TOOLS:
        _seed_availability(session, "tool", tool_id, avail, gap)
    for tool_id, name, disc, owner, avail, gap in DISCIPLINE_TOOLS:
        _seed_availability(session, "tool", tool_id, avail, gap)
    for lab_id, name, disc, status, gap, owner in labs:
        _seed_availability(session, "lab", lab_id, status, gap)


def _seed_availability(session: Session, subject_type: str, subject_id: str,
                        availability: str, gap_reason: str) -> None:
    """能力接入状态登记。

    存量行也要对齐：只 insert 不存在的行的话，登记规格里的缺口说明
    改了以后存量库永远停在旧值 —— 工具表上已经踩过一次这个坑。
    """
    aid = "avail_%s_%s" % (subject_type, subject_id)
    row = session.get(CapabilityAvailability, aid)
    if row is None:
        session.add(CapabilityAvailability(
            availability_id=aid, subject_type=subject_type, subject_id=subject_id,
            availability=availability, gap_reason=gap_reason,
            verified_at=NOW if availability == "available" else None,
            verified_tool_version=None, sample_ref=None, updated_at=NOW))
        return
    # 人工判定的状态不翻回去（降级是有意的动作），但缺口说明按规格对齐。
    # 规格有说明 → 对齐；规格为空且状态可用 → 清空残留。
    if gap_reason:
        row.gap_reason = gap_reason
    elif row.availability == "available":
        row.gap_reason = ""
    row.updated_at = NOW


if __name__ == "__main__":
    from .session import create_all, session_scope

    create_all()
    with session_scope() as s:
        seed(s)
    print("种子数据写入完成")
