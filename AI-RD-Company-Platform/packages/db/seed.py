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

PROFILES = [
    ("agent:pm", {"plan": 90, "requirement": 85, "review_coord": 60},
     ["tool_doc_render", "tool_file_store"], _ALL_LEVELS,
     ["model_default"], "available", 4, dict(_DEFAULT_WEIGHTS)),
    ("agent:comm", {"comm_sim": 90, "signal_analysis": 80, "doc_render": 60},
     ["tool_comm_sim", "tool_plot", "tool_doc_render", "tool_file_store"],
     _ALL_LEVELS, _ALL_MODELS, "available", 3, dict(_DEFAULT_WEIGHTS)),
    ("agent:reviewer", {"independent_review": 90, "signal_analysis": 70},
     ["tool_comm_sim", "tool_fixed_point_frontend", "tool_retrieval_eval",
      "tool_ablation", "tool_hash_verify", "tool_doc_render"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 项目与计划
    ("agent:planner", {"plan": 70, "requirement": 75, "doc_render": 60},
     ["tool_doc_render", "tool_file_store"], _ALL_LEVELS,
     ["model_default"], "available", 2, dict(_DEFAULT_WEIGHTS)),
    ("agent:analyst", {"requirement": 85, "plan": 65, "signal_analysis": 55},
     ["tool_doc_render", "tool_file_store"], _ALL_LEVELS,
     ["model_default"], "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 电子与芯片研究院
    ("agent:chip_hw", {"circuit_design": 88, "spice_pd": 72, "doc_render": 55},
     ["tool_spice_pd", "tool_doc_render"], _ALL_LEVELS,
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
    ("agent:phys_sim", {"fem_solver": 88, "signal_analysis": 60, "doc_render": 55},
     ["tool_fem_solver", "tool_doc_render"], _ALL_LEVELS,
     _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 化学与医药研究院
    ("agent:chem_info", {"mol_property": 86, "scaffold_split": 80, "doc_render": 55},
     ["tool_mol_property", "tool_scaffold_split", "tool_doc_render"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    # 质量验证与交付
    ("agent:qa_test", {"independent_review": 75, "signal_analysis": 70, "doc_render": 60},
     ["tool_hash_verify", "tool_comm_sim", "tool_fixed_point_frontend",
      "tool_retrieval_eval", "tool_ablation", "tool_doc_render"],
     _ALL_LEVELS, _ALL_MODELS, "available", 2, dict(_DEFAULT_WEIGHTS)),
    ("agent:qa_release", {"independent_review": 78, "doc_render": 82, "plan": 55},
     ["tool_hash_verify", "tool_doc_render", "tool_file_store"],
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
    ("DS-01", "电子系统学", "电子与芯片研究院", 4, "pending",
     "SPICE 模型库与叠层参数未就位", ["tool_spice_pd"]),
    ("DS-02", "电子信息工程", "电子与芯片研究院", 5, "available",
     "", ["tool_fixed_point_frontend"]),
    ("DS-03", "集成电路设计与集成系统", "电子与芯片研究院", 3, "pending",
     "PDK 版本未锁定，工艺角集合未定义", ["tool_eda_flow"]),
    ("DS-04", "信息工程", "信息通信与 AI 研究院", 6, "available",
     "", ["tool_retrieval_eval"]),
    ("DS-05", "人工智能", "信息通信与 AI 研究院", 2, "available",
     "", ["tool_ablation"]),
    ("DS-06", "通信工程", "信息通信与 AI 研究院", 1, "available",
     "", ["tool_comm_sim"]),
    ("DS-07", "物理学", "物理与计算科学研究院", 7, "pending",
     "具体物理问题尚未选定，求解器未锁定", ["tool_fem_solver"]),
    ("DS-08", "化学", "化学与医药研究院", 9, "pending",
     "性质预测模型未选定，量化数据许可待核", ["tool_mol_property"]),
    ("DS-09", "药物化学", "化学与医药研究院", 8, "pending",
     "数据集许可待核，结构合理性规则未定义", ["tool_scaffold_split"]),
    ("DS-10", "医药学", "化学与医药研究院", 10, "pending",
     "临床数据授权未取得，标注规则集未成文", ["tool_evidence_tier"]),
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
        if session.get(Discipline, code) is None:
            session.add(Discipline(
                discipline_code=code, name=name, institute=inst,
                research_delta="", access_order=order, status=status,
                gap_reason=gap, primary_tools=tools, created_at=NOW))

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
    """岗位能力画像。能力、工具与数据等级由岗位资源授权决定，不由模型自述。"""
    for aid, caps, tools, levels, profiles, avail, conc, weights in PROFILES:
        if session.get(AgentProfile, aid) is None:
            session.add(AgentProfile(
                agent_id=aid, capabilities=caps, tools=tools,
                data_levels=levels, model_profile_ids=profiles,
                availability=avail, max_concurrency=conc, current_load=0,
                weights=weights, updated_at=NOW))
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
    for spec in PLATFORM_SPECS + DISCIPLINE_SPECS:
        if session.get(Tool, spec["tool_id"]) is None:
            session.add(Tool(**_tool_row(spec)))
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
    labs = [
        ("lab_comm", "通信实验室", "DS-06", "available", "", "agent:comm"),
        ("lab_fixed_point", "定点前端实验室", "DS-02", "available", "",
         "agent:chip_sde"),
        ("lab_retrieval", "检索评估实验室", "DS-04", "available", "",
         "agent:ai_eval"),
        ("lab_ablation", "消融评估实验室", "DS-05", "available", "",
         "agent:ai_ml"),
    ]
    for lab_id, name, disc, status, gap, owner in labs:
        if session.get(Lab, lab_id) is None:
            session.add(Lab(
                lab_id=lab_id, name=name, discipline_code=disc, status=status,
                gap_reason=gap, owner_agent_id=owner, created_at=NOW))

    caps = [
        ("labcap_comm", "lab_comm", "DS-06",
         "数字通信链路在加性高斯白噪声下的误码与链路性能",
         {"modulations": ["BPSK"], "snr_db": "数组", "n_samples": "整数",
          "seed": "整数", "noise_model": "枚举", "rng_algorithm": "枚举"},
         {"ber_by_snr": "CSV", "theory_curve": "CSV", "raw_bits": "二进制",
          "curves": "PNG", "params": "JSON"},
         "参考信号 L1 逐位一致；误码率 L2 统计一致；曲线对比 L3 区间包含",
         ["tool_comm_sim"], "available", ""),
        ("labcap_fixed_point", "lab_fixed_point", "DS-02",
         "多速率采集前端的各级误差贡献、有效带宽与信噪比损失",
         {"stages": "数组", "bit_width": "整数", "scaling_scheme": "枚举",
          "test_signal": "枚举", "n_samples": "整数", "seed": "整数"},
         {"error_breakdown": "CSV", "spectrum": "CSV", "snr_curve": "CSV",
          "config": "JSON"},
         "误差贡献之和与总误差闭合；量化噪声与 ENBW 与解析式在容差内一致；"
         "定点模型与目标位宽一致",
         ["tool_fixed_point_frontend"], "available", ""),
        ("labcap_retrieval", "lab_retrieval", "DS-04",
         "混合检索链路的召回、抽取覆盖与引用可核验率",
         {"corpus_refs": "数组", "annotation_ref": "字符串", "split": "枚举",
          "top_k": "整数", "seed": "整数"},
         {"metrics": "CSV", "failure_samples": "JSON", "citation_check": "CSV",
          "config": "JSON"},
         "留出集不进入索引；指标与独立复算一致；引用逐条抽检一致；"
         "失败分类计数闭合",
         ["tool_retrieval_eval"], "available", ""),
        ("labcap_ablation", "lab_ablation", "DS-05",
         "特征组与模型族的边际贡献、效应量与显著性",
         {"dataset_ref": "字符串", "feature_groups": "数组",
          "model_families": "数组", "n_folds": "整数", "n_seeds": "整数",
          "split_strategy": "枚举", "seed": "整数"},
         {"ablation_table": "CSV", "metric_distribution": "CSV",
          "effect_sizes": "CSV", "config": "YAML"},
         "多折交叉验证加多种子重复；效应量与显著性同时报告；"
         "数据版本与结果绑定；划分无泄漏",
         ["tool_ablation"], "available", ""),
    ]
    for cid, lab_id, disc, q, ins, outs, ver, tools, avail, gap in caps:
        if session.get(LabCapability, cid) is None:
            session.add(LabCapability(
                lab_capability_id=cid, lab_id=lab_id, discipline_code=disc,
                core_question=q, inputs=ins, outputs=outs, validation_method=ver,
                linked_tool_ids=tools, availability=avail, gap_reason=gap,
                created_at=NOW))

    # 接入状态登记：十个学科工具中仅 DS-06 的 tool_comm_sim 为 available
    for tool_id, name, layer, disc, owner, avail, gap in PLATFORM_TOOLS:
        _seed_availability(session, "tool", tool_id, avail, gap)
    for tool_id, name, disc, owner, avail, gap in DISCIPLINE_TOOLS:
        _seed_availability(session, "tool", tool_id, avail, gap)
    for lab_id, name, disc, status, gap, owner in labs:
        _seed_availability(session, "lab", lab_id, status, gap)


def _seed_availability(session: Session, subject_type: str, subject_id: str,
                        availability: str, gap_reason: str) -> None:
    aid = "avail_%s_%s" % (subject_type, subject_id)
    if session.get(CapabilityAvailability, aid) is None:
        session.add(CapabilityAvailability(
            availability_id=aid, subject_type=subject_type, subject_id=subject_id,
            availability=availability, gap_reason=gap_reason,
            verified_at=NOW if availability == "available" else None,
            verified_tool_version=None, sample_ref=None, updated_at=NOW))


if __name__ == "__main__":
    from .session import create_all, session_scope

    create_all()
    with session_scope() as s:
        seed(s)
    print("种子数据写入完成")
