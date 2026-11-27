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
    CapabilityAvailability,
    Department,
    Discipline,
    Lab,
    LabCapability,
    ModelProfile,
    Organization,
    Role,
    Tool,
)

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
     "活性数据集许可未确认，骨架切分脚本未就位", ["tool_scaffold_split"]),
    ("DS-10", "材料科学", "物理与计算科学研究院", 10, "pending",
     "材料数据源未确定，性质计算工具链未锁定", ["tool_evidence_tier"]),
]

# ---------- 平台基础设施工具（12 第一层） ----------
PLATFORM_TOOLS = [
    ("tool_file_store", "文件存储与版本化", "platform", None, "科研工具与平台部", "available", ""),
    ("tool_doc_render", "文档与图稿生成", "platform", None, "软件与产品工程部", "available", ""),
    ("tool_search_fetch", "公网检索与资料抓取", "platform", None, "信息通信与 AI 研究院", "available", ""),
    ("tool_model_call", "外部模型调用", "platform", None, "科研工具与平台部", "available", ""),
    ("tool_container_exec", "受控容器执行", "platform", None, "科研工具与平台部", "available", ""),
    ("tool_plot", "曲线 图表与图件绘制", "platform", None, "软件与产品工程部", "available", ""),
    ("tool_hash_verify", "哈希与清单校验", "platform", None, "质量验证与交付部", "available", ""),
]

# ---------- 学科研究工具（12 第二层） ----------
DISCIPLINE_TOOLS = [
    ("tool_comm_sim", "数字基带链路仿真与误码性能评估", "DS-06", "信息通信与 AI 研究院",
     "available", ""),
    ("tool_spice_pd", "电源域阻抗与去耦网络分析", "DS-01", "电子与芯片研究院",
     "pending", "SPICE 模型库与叠层参数未就位"),
    ("tool_fixed_point_frontend", "多级抽取与定点量化前端分析", "DS-02", "电子与芯片研究院",
     "pending", "定点模型的目标器件位宽与缩放方案未指定"),
    ("tool_eda_flow", "开源 EDA 综合布局布线流程", "DS-03", "电子与芯片研究院",
     "pending", "PDK 版本未锁定，工艺角集合未定义"),
    ("tool_retrieval_eval", "检索抽取引用链路评估", "DS-04", "信息通信与 AI 研究院",
     "pending", "标注集尚未构建，抽取模型未选定"),
    ("tool_ablation", "特征组与模型族消融评估", "DS-05", "信息通信与 AI 研究院",
     "pending", "数据集许可未确认，算力配额未定"),
    ("tool_fem_solver", "有限差分与有限元求解", "DS-07", "物理与计算科学研究院",
     "pending", "具体物理问题尚未选定，求解器未锁定"),
    ("tool_mol_property", "分子性质预测与适用域刻画", "DS-08", "化学与医药研究院",
     "pending", "性质预测模型未选定，量化数据许可待核"),
    ("tool_scaffold_split", "骨架切分与构效关系分析", "DS-09", "化学与医药研究院",
     "pending", "活性数据集许可未确认，骨架切分脚本未就位"),
    ("tool_evidence_tier", "文献证据分层与可核验标注", "DS-10", "物理与计算科学研究院",
     "pending", "材料数据源未确定，性质计算工具链未锁定"),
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

    _seed_tools(session)
    _seed_labs(session)
    session.flush()


def _tool_row(tool_id, name, layer, disc_code, owner, availability, gap, cap, verification):
    return dict(
        tool_id=tool_id, name=name, layer="platform" if layer == "platform" else "discipline",
        capability=cap, discipline_code=disc_code, owner=owner,
        availability=availability, gap_reason=gap,
        input_schema={"fields": []}, output_schema={"fields": []},
        artifact_types=[], resource_limits={"cpu": 1, "memory_mb": 1024,
                                            "timeout_seconds": 1800},
        network_policy=NETWORK_POLICY["none"],
        validation_rules={"rules": []},
        reproducibility_binding=dict(REPRO_BINDING),
        verification=verification, activation_gate={"state": "passed"
                                                   if availability == "available" else "pending"},
        revision=1, created_at=NOW)


def _seed_tools(session: Session) -> None:
    for tool_id, name, layer, disc, owner, avail, gap in PLATFORM_TOOLS:
        if session.get(Tool, tool_id) is None:
            session.add(Tool(**_tool_row(
                tool_id, name, layer, disc, owner, avail, gap,
                name, "L2")))
    for tool_id, name, disc, owner, avail, gap in DISCIPLINE_TOOLS:
        if session.get(Tool, tool_id) is None:
            session.add(Tool(**_tool_row(
                tool_id, name, "discipline", disc, owner, avail, gap,
                name,
                ("L1 参考信号 / L2 误码率 / L3 曲线对比"
                 if tool_id == "tool_comm_sim" else "L2"))))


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
         {"modulations": ["BPSK", "QPSK"], "snr_db": "数组", "n_samples": "整数"},
         {"ber_by_snr": "CSV", "curves": "PNG", "params": "JSON"},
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
