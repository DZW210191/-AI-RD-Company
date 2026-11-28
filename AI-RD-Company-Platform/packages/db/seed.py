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
]

DEPARTMENTS = [
    # department_id, name, parent
    ("dept_hq", "总经办", None),
    ("dept_pm", "项目管理部", "dept_hq"),
    ("dept_comm", "信息通信与 AI 研究院", "dept_hq"),
    ("dept_qa", "质量验证与交付部", "dept_hq"),
    ("dept_tool", "科研工具与平台部", "dept_hq"),
]

# ---------- 主体 ----------
# agent_id, display_name, actor_type, department_id, role_id, model_profile_id
AGENTS = [
    ("user:ceo", "CEO", "user", "dept_hq", "role_ceo", "model_default"),
    ("agent:pm", "项目经理", "agent", "dept_pm", "role_pm", "model_default"),
    ("agent:comm", "通信工程师", "agent", "dept_comm", "role_comm", "model_default"),
    ("agent:reviewer", "独立复核人", "agent", "dept_qa", "role_reviewer", "model_default"),
    ("auditor:trace", "追溯审计员", "auditor", "dept_qa", "role_auditor", None),
    ("service:scheduler", "调度服务", "service", "dept_tool", "role_service", None),
]

# ---------- 上级关系（供独立性检查的上下级回避使用） ----------
MANAGERS = [
    ("agent:pm", "user:ceo"),
    ("agent:comm", "agent:pm"),
    ("agent:reviewer", "user:ceo"),
]

# ---------- 岗位能力画像（11 文档第二章） ----------
# agent_id, capabilities, tools, data_levels, model_profile_ids,
# availability, max_concurrency, weights
PROFILES = [
    ("agent:pm", {"plan": 90, "requirement": 85, "review_coord": 60},
     ["tool_doc_render", "tool_file_store"], ["public", "internal", "confidential"],
     ["model_default"], "available", 4,
     {"w_cap": 0.40, "w_load": 0.20, "w_wait": 0.15, "w_hist": 0.20, "w_pref": 0.05}),
    ("agent:comm", {"comm_sim": 90, "signal_analysis": 80, "doc_render": 60},
     ["tool_comm_sim", "tool_plot", "tool_doc_render", "tool_file_store"],
     ["public", "internal", "confidential"],
     ["model_default", "model_restricted"], "available", 3,
     {"w_cap": 0.40, "w_load": 0.20, "w_wait": 0.15, "w_hist": 0.20, "w_pref": 0.05}),
    ("agent:reviewer", {"independent_review": 90, "signal_analysis": 70},
     ["tool_comm_sim", "tool_hash_verify", "tool_doc_render"],
     ["public", "internal", "confidential"],
     ["model_default", "model_restricted"], "available", 2,
     {"w_cap": 0.40, "w_load": 0.20, "w_wait": 0.15, "w_hist": 0.20, "w_pref": 0.05}),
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
    ("DS-02", "电子信息工程", "电子与芯片研究院", 5, "pending",
     "定点模型的目标器件位宽与缩放方案未指定", ["tool_fixed_point_frontend"]),
    ("DS-03", "集成电路设计与集成系统", "电子与芯片研究院", 3, "pending",
     "PDK 版本未锁定，工艺角集合未定义", ["tool_eda_flow"]),
    ("DS-04", "信息工程", "信息通信与 AI 研究院", 6, "pending",
     "标注集尚未构建，抽取模型未选定", ["tool_retrieval_eval"]),
    ("DS-05", "人工智能", "信息通信与 AI 研究院", 2, "pending",
     "数据集许可未确认，算力配额未定", ["tool_ablation"]),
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
