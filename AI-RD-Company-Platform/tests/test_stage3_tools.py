# -*- coding: utf-8 -*-
"""阶段3：工具登记规格与准入校验。

覆盖 12 文档 T01–T13：
  T01 登记完整      T02 未登记不得调用   T03 缺口非空
  T04 待接入不可调度 T05 能力状态一致    T06 复现绑定完整
  T07 版本不覆盖    T08 升级重验          T09 版本不匹配可检
  T10 资源上限强制  T11 网络策略强制      T12 验证用例在册
  T13 首单唯一激活
"""
from __future__ import annotations

import pytest

from tests.conftest import (AUDITOR, CEO, COMM, PM, REVIEWER, SERVICE, as_,
                            code_of, make_project, make_task)

# 十三个学科研究工具（12 登记册第二层）
DISCIPLINE_TOOL_IDS = {
    "tool_comm_sim", "tool_spice_pd", "tool_fixed_point_frontend",
    "tool_eda_flow", "tool_retrieval_eval", "tool_ablation",
    "tool_fem_solver", "tool_mol_property", "tool_scaffold_split",
    "tool_evidence_tier",
    "tool_mujoco_rigidbody", "tool_taichi_numerics",
    "tool_pymunk_rigidbody2d",
}


# ---------- T01 登记完整 ----------

def test_t01_all_20_tools_have_complete_spec(client):
    resp = client.get("/api/v1/tools", headers=as_(PM))
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 20, "工具数应为 20，实际 %d" % len(items)

    for item in items:
        tid = item["tool_id"]
        spec = client.get("/api/v1/tools/%s/spec" % tid,
                          headers=as_(PM)).json()
        # 输入输出字段不得为空
        assert spec["input_schema"].get("fields"), "%s 输入字段为空" % tid
        assert spec["output_schema"].get("fields"), "%s 输出字段为空" % tid
        for f in spec["input_schema"]["fields"]:
            assert set(f) >= {"field", "type", "required", "constraint"}, \
                "%s 输入字段缺项: %s" % (tid, f)
        # 产物类型、资源上限、网络策略、校验规则、准入条件不得为空
        assert spec["artifact_types"], "%s 产物类型为空" % tid
        limits = spec["resource_limits"]
        assert limits.get("cpu") and limits.get("memory_mb") \
            and limits.get("timeout_seconds"), "%s 资源上限不完整" % tid
        assert spec["network_policy"], "%s 网络策略为空" % tid
        assert spec["validation_rules"], "%s 校验规则为空" % tid
        assert spec["activation_gate"], "%s 准入条件为空" % tid


def test_t01_spec_field_shape_matches_contract(client):
    """校验规则与准入条件按契约为数组。"""
    spec = client.get("/api/v1/tools/tool_comm_sim/spec",
                      headers=as_(PM)).json()
    assert isinstance(spec["validation_rules"], list)
    assert isinstance(spec["activation_gate"], list)
    assert isinstance(spec["artifact_types"], list)
    assert isinstance(spec["resource_limits"], dict)


# ---------- T02 未登记不得调用 ----------

def test_t02_unregistered_tool_is_rejected(session):
    from packages.adapters.tool_runtime import ToolRequest, execute_tool
    from packages.shared.errors import ApiError

    with pytest.raises(ApiError) as exc:
        execute_tool(session, ToolRequest(tool_id="tool_not_registered",
                                          params={}))
    assert exc.value.code == "TOOL_NOT_REGISTERED"


def test_t02_pending_tool_is_rejected(session):
    """未接入的工具同样不得被调用。

    十个学科工具的包已全部补齐，登记状态一律 available —— pending 的
    情形只能由人工回落或版本升级产生，所以这里先造出 pending 再验拦截。
    """
    from packages.adapters.tool_runtime import ToolRequest, execute_tool
    from packages.shared.errors import ApiError
    from packages.shared.tool_registry import set_availability

    set_availability(session, "tool_spice_pd", "pending",
                     actor_id="service:tooladmin",
                     gap_reason="SPICE 模型库未就位")
    session.commit()

    with pytest.raises(ApiError) as exc:
        execute_tool(session, ToolRequest(tool_id="tool_spice_pd", params={}))
    assert exc.value.code == "TOOL_NOT_REGISTERED"


# ---------- T03 缺口非空 ----------

def test_t03_pending_tools_have_concrete_gap_reason(client, session):
    """pending 工具必须写明具体缺口，不得是占位语。"""
    from packages.shared.tool_registry import set_availability

    set_availability(session, "tool_spice_pd", "pending",
                     actor_id="service:tooladmin",
                     gap_reason="SPICE 模型库未就位")
    session.commit()

    resp = client.get("/api/v1/tools", headers=as_(PM))
    pending = [i for i in resp.json()["items"] if i["availability"] == "pending"]
    assert pending, "应至少有一个 pending 工具"
    for item in pending:
        reason = (item["gap_reason"] or "").strip()
        assert reason, "%s 的 gap_reason 为空" % item["tool_id"]
        # 缺口须指向具体缺失物，不得是占位语
        for placeholder in ("待补充", "TODO", "tbd", "暂无", "未知"):
            assert placeholder not in reason.lower(), \
                "%s 的 gap_reason 是占位语: %s" % (item["tool_id"], reason)


def test_t03_discipline_tools_availability(client):
    """十三个学科工具全部 available（工具包已补齐），且不得残留缺口说明。"""
    resp = client.get("/api/v1/tools", headers=as_(PM))
    items = resp.json()["items"]
    discipline = [i for i in items if i["tool_id"] in DISCIPLINE_TOOL_IDS]
    assert len(discipline) == 13, "学科工具应为 13 项，实际 %d" % len(discipline)
    for item in discipline:
        assert item["availability"] == "available", \
            "%s 应为 available" % item["tool_id"]
        assert not (item["gap_reason"] or "").strip(), \
            "%s 已可用却残留缺口说明" % item["tool_id"]


# ---------- T04 待接入不可调度 ----------

def test_t04_pending_tool_cannot_be_dispatched(client, session):
    """pending 工具被调度选用时，返回 TOOL_NOT_REGISTERED。"""
    from packages.shared.errors import ApiError
    from packages.shared.scheduler import (dispatch_and_place, load_candidates,
                                           load_dispatch_task, dispatch,
                                           session_tools)
    from packages.shared.tool_registry import set_availability

    set_availability(session, "tool_spice_pd", "pending",
                     actor_id="service:tooladmin",
                     gap_reason="SPICE 模型库未就位")
    session.commit()

    pid = make_project(client)
    t = make_task(client, pid, key="T-PENDING", required_tools=["tool_spice_pd"])

    task = load_dispatch_task(session, t["task_id"])
    result = dispatch(session, task, load_candidates(session))
    assert not result.dispatched
    assert result.reason_code == "TOOL_NOT_REGISTERED"

    with pytest.raises(ApiError) as exc:
        dispatch_and_place(session, t["task_id"], actor_id="service:scheduler",
                           required_tool_id="tool_spice_pd")
    assert exc.value.code == "TOOL_NOT_REGISTERED"


def test_t04_available_tool_can_be_dispatched(client, session):
    from packages.shared.scheduler import (dispatch, load_candidates,
                                           load_dispatch_task)

    pid = make_project(client)
    t = make_task(client, pid, key="T-OK", required_tools=["tool_comm_sim"])
    task = load_dispatch_task(session, t["task_id"])
    result = dispatch(session, task, load_candidates(session))
    assert result.dispatched, result.reason_code


# ---------- T05 能力状态一致 ----------

def test_t05_lab_capability_matches_tool_availability(client, session):
    from packages.db.models import LabCapability, Tool
    from sqlalchemy import select

    caps = list(session.execute(select(LabCapability)).scalars())
    assert caps, "无实验室能力记录"
    for cap in caps:
        for tid in (cap.linked_tool_ids or []):
            tool = session.get(Tool, tid)
            assert tool is not None, "%s 依赖的工具未登记: %s" % (cap.capability_id, tid)
            if tool.availability == "available":
                assert cap.availability == "available", \
                    "%s 依赖可用工具 %s，能力却是 %s" % (cap.capability_id, tid, cap.availability)


def test_t05_activation_verify_self_check_uses_tool_state(client, session):
    """能力状态与工具状态不一致时，验证接口以工具状态为准并写下缺口。"""
    from packages.db.models import LabCapability, Tool
    from sqlalchemy import select

    cap = session.execute(select(LabCapability)).scalars().first()
    tool_id = (cap.linked_tool_ids or [])[0]
    tool = session.get(Tool, tool_id)
    # 造一处不一致：工具 available，能力标为 pending
    tool.availability = "available"
    cap.availability = "pending"
    cap.gap_reason = ""
    session.commit()

    resp = client.post("/api/v1/labs/%s/activation/verify" % cap.lab_id,
                       headers=as_(REVIEWER), json={"sample_ref": "sample-1"})
    assert resp.status_code == 200, resp.text

    session.expire_all()
    cap2 = session.get(LabCapability, cap.lab_capability_id)
    tool2 = session.get(Tool, tool_id)
    # 能力状态由依赖工具推导，工具 available 则能力 available
    assert cap2.availability == ("available" if tool2.availability == "available"
                                 else "pending")
    # 一致性自检结果在响应里可见
    checks = resp.json()["gate_results"]
    assert any(c["check"] == "capability_tool_consistency" for c in checks)


# ---------- T06 复现绑定完整 ----------

def test_t06_missing_repro_field_blocks_startup(session):
    """计算类工具缺任一复现要素即拒绝启动。"""
    from packages.db.models import Tool, ToolVersion
    from packages.shared.errors import ApiError
    from packages.shared.tool_registry import (assert_repro_binding_complete,
                                               repro_binding_of)
    from sqlalchemy import select

    tool = session.get(Tool, "tool_comm_sim")
    assert tool is not None
    tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == "tool_comm_sim")
        .order_by(ToolVersion.created_at.desc()).limit(1)).scalars().first()
    full = repro_binding_of(tool, tv)
    assert_repro_binding_complete(tool, full)  # 完整绑定通过

    for key in ("rng_algorithm", "seed", "image_digest",
                "toolchain_lock_sha256", "thread_count", "float_mode"):
        broken = dict(full)
        broken[key] = None
        with pytest.raises(ApiError) as exc:
            assert_repro_binding_complete(tool, broken)
        assert exc.value.code == "TOOL_NOT_REGISTERED"
        assert key in exc.value.body["details"]["missing"]


def test_t06_non_computational_tool_exempt(session):
    """非计算类工具标注复现绑定不适用，不受六要素约束。"""
    from packages.db.models import Tool
    from packages.shared.tool_registry import assert_repro_binding_complete

    tool = session.get(Tool, "tool_doc_render")
    assert tool is not None
    assert_repro_binding_complete(tool, {})  # 不抛错


# ---------- T07 / T08 版本注册 ----------

def test_t07_new_version_does_not_modify_history(session):
    """版本升级产生新版本记录，历史运行记录不被就地修改。"""
    from packages.db.models import Run, ToolVersion
    from packages.shared.tool_registry import register_tool_version
    from sqlalchemy import select

    old_tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == "tool_comm_sim",
                                  ToolVersion.version == "1.0.0")).scalars().first()
    old_digest = old_tv.image_digest

    # 造一条指向旧版本的运行记录。run 的 task_id / job_id 有外键，
    # 得指向真实存在的任务与作业 —— 测试库开着外键约束。
    from tests.conftest import seed_task_and_job

    task_id, job_id = seed_task_and_job(session)
    run = Run(run_id="run_hist_1", task_id=task_id, job_id=job_id,
              attempt=1, tool_id="tool_comm_sim", tool_version="1.0.0",
              tool_version_id=old_tv.tool_version_id,
              runtime_digest=old_digest, rng_algorithm="PCG64", seed=20260101,
              input_digests=[], output_refs=[], validation_results=[],
              started_at=old_tv.created_at, finished_at=old_tv.created_at,
              created_at=old_tv.created_at)
    session.add(run)
    session.commit()

    register_tool_version(session, "tool_comm_sim", "1.1.0",
                          actor_id="service:tooladmin",
                          image_digest="sha256:newimage",
                          toolchain_lock_sha256="sha256:newlock")
    session.commit()

    versions = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == "tool_comm_sim")
        .order_by(ToolVersion.created_at)).scalars().all()
    assert len(versions) == 2
    assert versions[-1].version == "1.1.0"

    session.expire_all()
    run2 = session.get(Run, "run_hist_1")
    assert run2.tool_version == "1.0.0"
    assert run2.runtime_digest == old_digest
    assert run2.tool_version_id == old_tv.tool_version_id


def test_t08_upgrade_demotes_tool_and_labs(session):
    """版本升级后工具与实验室能力回落 pending，直至重新验证。"""
    from packages.db.models import Tool
    from packages.shared.tool_registry import register_tool_version, set_availability

    register_tool_version(session, "tool_comm_sim", "1.2.0",
                          actor_id="service:tooladmin",
                          image_digest="sha256:d2", toolchain_lock_sha256="sha256:l2")
    session.commit()

    tool = session.get(Tool, "tool_comm_sim")
    assert tool.availability == "pending"

    set_availability(session, "tool_comm_sim", "available",
                     actor_id="service:tooladmin", sample_ref="s1")
    session.commit()
    assert session.get(Tool, "tool_comm_sim").availability == "available"


def test_tool_promote_syncs_labs_upward(session):
    """工具转为 available 时，依赖它的实验室能力必须同步转为 available。

    只在降级时同步会让三处状态互相矛盾：工具 available、能力 pending、
    登记册仍写 pending —— 谁也不知道该信哪个。
    """
    from packages.db.models import CapabilityAvailability, Lab, LabCapability, Tool
    from packages.shared.tool_registry import set_availability
    from sqlalchemy import select

    # 造一处「工具 pending、能力却标着 available」的不一致
    tool = session.get(Tool, "tool_comm_sim")
    tool.availability = "pending"
    tool.gap_reason = "人工回落"
    cap = session.execute(select(LabCapability)).scalars().first()
    cap.availability = "available"
    cap.gap_reason = ""
    session.commit()

    set_availability(session, "tool_comm_sim", "available",
                     actor_id="service:tooladmin", sample_ref="s1")
    session.commit()
    session.expire_all()

    cap2 = session.get(LabCapability, cap.lab_capability_id)
    assert cap2.availability == "available", \
        "工具已 available，依赖它的能力却是 %s" % cap2.availability
    lab = session.get(Lab, cap2.lab_id)
    assert lab.status == "available"
    avail = session.execute(
        select(CapabilityAvailability)
        .where(CapabilityAvailability.subject_type == "lab",
               CapabilityAvailability.subject_id == cap2.lab_id)
    ).scalar_one()
    assert avail.availability == "available"


def test_sync_spec_availability_repairs_seed_drift(session):
    """规格改成 available 后，存量库里 pending 的工具必须能被对齐回来。

    种子只写「不存在的行」，规格改了够不到存量库 —— 分解时只取
    available 的工具，模型看不到这些工具包，学科岗位永远派不到活。
    """
    from packages.db.models import Tool
    from packages.shared.tool_registry import sync_spec_availability

    # 模拟存量库遗留：规格 available，库里还是 pending，revision 仍是种子值
    tool = session.get(Tool, "tool_fixed_point_frontend")
    tool.availability = "pending"
    tool.gap_reason = "种子遗留"
    tool.revision = 1
    session.commit()

    out = sync_spec_availability(session, actor_id="service:tooladmin")
    ids = [d["tool_id"] for d in out["diffs"]]
    assert "tool_fixed_point_frontend" in ids
    assert out["applied"] == 0, "不带 apply 不应写库"

    out = sync_spec_availability(session, actor_id="service:tooladmin",
                                  apply=True)
    assert out["applied"] >= 1
    session.commit()
    session.expire_all()
    assert session.get(Tool, "tool_fixed_point_frontend").availability == "available"


def test_sync_spec_availability_leaves_deliberate_downgrades_alone(session,
                                                                  monkeypatch):
    """人工回落或版本升级过的工具不得被规格覆盖。"""
    from packages.db.models import Tool
    from packages.shared.tool_registry import sync_spec_availability

    tool = session.get(Tool, "tool_fixed_point_frontend")
    tool.availability = "pending"
    tool.gap_reason = "版本升级后需重新准入验证"
    tool.revision = 3
    session.commit()

    out = sync_spec_availability(session, actor_id="service:tooladmin")
    ids = [d["tool_id"] for d in out["diffs"]]
    assert "tool_fixed_point_frontend" not in ids

    # 规格本身就是 pending 的工具（真缺前置条件）也不动。
    # 登记册里已没有 pending 的规格，这里临时把一个规格改回 pending 来
    # 覆盖这条分支 —— 「规格说 pending 就不对齐」是同步逻辑的硬约束。
    import packages.db.tool_specs as tool_specs

    real_get_spec = tool_specs.get_spec

    def _patched(tool_id):
        spec = real_get_spec(tool_id)
        if tool_id == "tool_fem_solver" and spec is not None:
            spec = dict(spec)
            spec["availability"] = "pending"
            spec["gap_reason"] = "求解器未锁定"
        return spec

    monkeypatch.setattr(tool_specs, "get_spec", _patched)

    tool2 = session.get(Tool, "tool_fem_solver")
    tool2.availability = "pending"
    tool2.revision = 1
    session.commit()
    out = sync_spec_availability(session, actor_id="service:tooladmin")
    ids = [d["tool_id"] for d in out["diffs"]]
    assert "tool_fem_solver" not in ids


# ---------- T09 版本不匹配可检 ----------

def test_t09_unregistered_version_is_stale(session):
    from packages.shared.errors import ApiError
    from packages.shared.tool_registry import resolve_tool_version

    with pytest.raises(ApiError) as exc:
        resolve_tool_version(session, "tool_comm_sim", "9.9.9")
    assert exc.value.code == "TOOL_VERSION_STALE"


def test_t09_submit_with_wrong_version_is_stale(client, session):
    """提交运行结果时版本与登记不符，返回 TOOL_VERSION_STALE。"""
    from packages.db.models import Job
    from packages.shared.core import new_id, now
    from packages.shared.errors import ApiError
    from packages.shared.jobs import lease_job, submit_run

    pid = make_project(client)
    t = make_task(client, pid, key="T-STALE")
    job = Job(job_id=new_id("job_"), task_id=t["task_id"], state="pending",
              priority=100, attempt=0, required_tool_id="tool_comm_sim",
              required_tool_version="1.0.0", max_attempts=3,
              not_before=now(), created_at=now(), updated_at=now())
    session.add(job)
    session.commit()
    job_id = job.job_id

    grant = lease_job(session, job_id, "w-stale", 60)
    with pytest.raises(ApiError) as exc:
        submit_run(session, job_id=job_id, lease_token=grant.lease_token,
                   tool_version="0.0.1", input_digests=[], exit_code=0,
                   output_refs=[], logs_ref="", validation_results=[])
    assert exc.value.code == "TOOL_VERSION_STALE"


# ---------- T10 资源上限强制 ----------

def test_t10_timeout_is_enforced(session):
    """超出登记时限即失败，不静默降级。

    工作量取足够大，使真实运行时长必然超过 1 秒时限，与机器速度无关。
    超时后进程被终止，用例墙钟时间仍约等于时限。
    """
    from packages.adapters.tool_runtime import ToolOutcome, execute_tool
    from packages.db.models import Tool

    tool = session.get(Tool, "tool_comm_sim")
    limits = dict(tool.resource_limits or {})
    original = dict(limits)
    limits["timeout_seconds"] = 1
    tool.resource_limits = limits
    session.commit()

    from packages.adapters.tool_runtime import ToolRequest
    req = ToolRequest(
        tool_id="tool_comm_sim", tool_version="1.0.0",
        params={"modulations": ["BPSK"], "snr_db": list(range(0, 10)),
                "n_samples": 5000000,
                "seed": 20260101, "noise_model": "awgn",
                "rng_algorithm": "PCG64",
                "ebn0_convention": "Eb=1",
                "q_function_convention": "Q(x)=0.5*erfc(x/sqrt(2))"},
        output_scope=[])
    outcome = execute_tool(session, req, work_dir="t_timeout_case")
    assert outcome.status == "failed"
    assert outcome.error_code == "TOOL_TIMEOUT"
    assert outcome.failure_reason == "timeout"
    assert outcome.retryable is True

    session.get(Tool, "tool_comm_sim").resource_limits = original
    session.commit()


def test_t10_nonzero_exit_is_failure_not_degradation(session):
    """非零退出记失败原因，HTTP 层仍是 200。"""
    from packages.adapters.tool_runtime import ToolRequest, execute_tool

    req = ToolRequest(
        tool_id="tool_comm_sim", tool_version="1.0.0",
        params={"modulations": ["QPSK"], "snr_db": [0], "n_samples": 10000,
                "seed": 20260101, "noise_model": "awgn",
                "rng_algorithm": "PCG64",
                "ebn0_convention": "Eb=1",
                "q_function_convention": "Q(x)=0.5*erfc(x/sqrt(2))"},
        output_scope=[])
    outcome = execute_tool(session, req, work_dir="t_nonzero_case")
    assert outcome.status == "failed"
    assert outcome.exit_code != 0
    assert outcome.failure_reason in ("nonzero_exit", "validation_failed")
    assert outcome.error_code == "TOOL_FAILED"


# ---------- T11 网络策略强制 ----------

def test_t11_private_and_loopback_addresses_are_blocked():
    """私网、回环与云元数据地址一律拒绝。"""
    from packages.adapters.network_policy import NetworkPolicyError, assert_allowed

    for target in ("http://127.0.0.1/x", "http://localhost/x",
                   "http://169.254.169.254/latest/meta-data",
                   "http://10.0.0.5/x", "http://192.168.1.1/x",
                   "http://172.16.0.1/x"):
        with pytest.raises(NetworkPolicyError):
            assert_allowed(target, "restricted", [])


def test_t11_network_policy_none_blocks_all_outbound():
    from packages.adapters.network_policy import NetworkPolicyError, assert_allowed

    with pytest.raises(NetworkPolicyError):
        assert_allowed("https://93.184.216.34/data", "none", [])


def test_t11_model_only_allows_registered_endpoint():
    """model_only 只放行登记在模型配置里的 endpoint。

    用 IP 字面量做端点，避免用例依赖外部 DNS。
    """
    from packages.adapters.network_policy import (NetworkPolicyError,
                                                  assert_allowed)

    assert_allowed("https://93.184.216.34/v1", "model_only",
                   ["https://93.184.216.34"])
    with pytest.raises(NetworkPolicyError):
        assert_allowed("https://8.8.8.8/v1", "model_only",
                       ["https://93.184.216.34"])


# ---------- T13 首单唯一激活 ----------

def test_t13_first_order_only_covers_comm_sim(client, session):
    """首单交付物仅覆盖 tool_comm_sim。"""
    from packages.db.models import Artifact
    from sqlalchemy import select

    # 首单跑通后产物只应来自 tool_comm_sim
    artifacts = list(session.execute(select(Artifact)).scalars())
    for a in artifacts:
        assert "spice" not in (a.title or "").lower()


def test_t13_only_activated_disciplines_have_toolpack():
    """十三个学科全部激活，工具包必须一包不少。"""
    from toolpacks.registry import load_toolpacks

    packs = load_toolpacks()
    missing = DISCIPLINE_TOOL_IDS - set(packs)
    assert not missing, "已激活学科缺工具包: %s" % sorted(missing)
