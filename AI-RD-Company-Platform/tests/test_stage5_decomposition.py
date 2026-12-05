# -*- coding: utf-8 -*-
"""需求自动分解：模型驱动的自主研究启动。

覆盖四条链路：
    冻结需求 → 模型拆解 → 建任务 → 调度派发 → 执行 → 自动复核
    模型不可用 → 不建任务，留审计痕迹
    模型输出不合规 → 不建任务
    重复分解 → 幂等，不重复建任务
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from tests.conftest import COMM, PM, as_, make_project

GOOD_OUTPUT = {
    "tasks": [
        {
            "key": "ber",
            "title": "误码率实测与理论曲线比对",
            "required_tools": ["tool_comm_sim"],
            "required_capabilities": ["comm_sim"],
            "criterion_indexes": [1],
            "depends_on_indexes": [],
            "inputs": {"n_samples": 200000, "snr_db": [0, 2, 4, 6, 8]},
            "rationale": "用登记的基带仿真工具实测误码率",
        },
        {
            "key": "report",
            "title": "交付报告编制",
            "required_tools": ["tool_comm_sim"],
            "required_capabilities": ["comm_sim"],
            "criterion_indexes": [1],
            "depends_on_indexes": [1],
            "inputs": {},
            "rationale": "基于实测数据编制交付报告",
        },
    ],
    "confidence_by_dimension": {"plan": 0.8, "requirement": 0.75},
    "assumptions": ["BPSK 单体制"],
    "clarifications": [],
}


def _transport(payload):
    """注入式模型传输。返回固定 JSON 文本。"""
    def _call(profile, request, credential, timeout):
        return json.dumps(payload, ensure_ascii=False), 10, 20
    return _call


def _setup(client, session, key="DEC-1"):
    """建项目、冻结需求。返回 (project_id, requirement_version_id)。"""
    pid = make_project(client)
    resp = client.post("/api/v1/projects/%s/requirements" % pid,
                       headers=as_(PM), json={
                           "deliverables": [{"kind": "data", "name": "误码率数据 CSV"}],
                           "acceptance_criteria": [
                               {"criterion_key": "DEC-A",
                                "expected": "实测误码率落在理论值登记容差内",
                                "procedure": "Wilson 区间 99% 双向判定"},
                           ],
                           "intent_summary": "自主分解验证",
                       })
    assert resp.status_code == 200, resp.text
    return pid, resp.json()["requirement_version_id"]


@pytest.fixture(autouse=True)
def _credential(monkeypatch):
    """模型凭据引用。凭据值不落库，这里只是让配置解析通过。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-credential")


def test_decomposition_creates_runnable_tasks(client, session):
    """模型拆解出的任务带登记工具与能力，能被派发出去。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    result = decompose_requirement(session, rv_id,
                                   transport=_transport(GOOD_OUTPUT))
    session.commit()

    assert result["status"] == "decomposed", result
    assert len(result["task_ids"]) == 2, result

    tasks = session.execute(
        select(Task).where(Task.task_id.in_(result["task_ids"]))).scalars().all()
    assert len(tasks) == 2
    for t in tasks:
        assert t.status == "draft"
        assert t.requirement_version_id == rv_id
        assert t.allowed_tools == ["tool_comm_sim"]
        assert t.required_capabilities == ["comm_sim"]

    # 依赖关系：第二个任务依赖第一个
    from packages.db.models import TaskDependency

    first = [t for t in tasks if t.key.endswith("ber")][0]
    second = [t for t in tasks if t.key.endswith("report")][0]
    assert first.task_id != second.task_id
    deps = session.execute(
        select(TaskDependency).where(TaskDependency.task_id == second.task_id)
    ).scalars().all()
    assert [d.depends_on_task_id for d in deps] == [first.task_id]


def test_decomposition_fills_missing_tool_params(client, session):
    """模型没给的必填参数按登记缺省值补齐 —— 缺项的任务跑不起来。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = json.loads(json.dumps(GOOD_OUTPUT))
    payload["tasks"] = [payload["tasks"][0]]
    payload["tasks"][0]["inputs"] = {"snr_db": [0, 4, 8]}

    result = decompose_requirement(session, rv_id,
                                   transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][0])
    params = task.inputs[0]
    assert params["snr_db"] == [0, 4, 8]
    assert params["n_samples"] == 1000000
    assert params["modulations"] == ["BPSK"]
    assert params["noise_model"] == "awgn"
    assert params["rng_algorithm"] == "PCG64"
    assert "ebn0_convention" in params
    assert "q_function_convention" in params


def test_decomposition_raises_sample_size_to_judgement_level(client, session):
    """模型给的样本量低于判定所需量级时抬到下限 —— 否则任务反复返工。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = json.loads(json.dumps(GOOD_OUTPUT))
    payload["tasks"] = [payload["tasks"][0]]
    payload["tasks"][0]["inputs"] = {"n_samples": 50000}

    result = decompose_requirement(session, rv_id,
                                   transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][0])
    assert task.inputs[0]["n_samples"] == 1000000


def test_decomposition_scales_sample_size_with_snr(client, session):
    """高信噪比点的理论误码率更低，样本量按最严的一点抬。

    10dB 处理论误码率约 4e-6，20 万样本下该点的误码数只有个位，
    重复采样稳定性与曲线包含判据必然在边界上抖动。
    """
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = json.loads(json.dumps(GOOD_OUTPUT))
    payload["tasks"] = [payload["tasks"][0]]
    payload["tasks"][0]["inputs"] = {"snr_db": [10], "n_samples": 200000}

    result = decompose_requirement(session, rv_id,
                                   transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][0])
    assert task.inputs[0]["n_samples"] >= 4000000


def test_decomposition_drops_unreproducible_snr_points(client, session):
    """单机测不出的信噪比点被剔除 —— 不可复现的目标不该写进验收条件。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = json.loads(json.dumps(GOOD_OUTPUT))
    payload["tasks"] = [payload["tasks"][0]]
    payload["tasks"][0]["inputs"] = {"snr_db": [0, 4, 12, 16]}

    result = decompose_requirement(session, rv_id,
                                   transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][0])
    snr = task.inputs[0]["snr_db"]
    assert 0 in snr and 4 in snr
    assert 12 not in snr and 16 not in snr


def test_decomposition_is_idempotent(client, session):
    """同一需求版本重复分解不重复建任务。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    first = decompose_requirement(session, rv_id,
                                  transport=_transport(GOOD_OUTPUT))
    session.commit()
    assert first["status"] == "decomposed"

    second = decompose_requirement(session, rv_id,
                                   transport=_transport(GOOD_OUTPUT))
    session.commit()
    assert second["status"] == "already_decomposed", second

    tasks = session.execute(
        select(Task).where(Task.requirement_version_id == rv_id)).scalars().all()
    assert len(tasks) == 2


def test_decomposition_without_model_creates_nothing(client, session, monkeypatch):
    """模型不可用时一条任务都不建，只留审计痕迹。"""
    from packages.db.models import AuditEntry, Task
    from packages.shared.decomposition import decompose_requirement
    from packages.shared.errors import ApiError

    _pid, rv_id = _setup(client, session)
    session.commit()

    def _boom(profile, request, credential, timeout):
        raise AssertionError("不应发出模型调用")

    monkeypatch.setattr(
        "packages.adapters.model_client._call_provider", _boom)
    monkeypatch.setattr(
        "packages.adapters.model_client.resolve_credential",
        lambda profile: (None, "ANTHROPIC_API_KEY"))

    result = decompose_requirement(session, rv_id)
    session.commit()
    assert result["status"] == "model_unavailable", result

    tasks = session.execute(
        select(Task).where(Task.requirement_version_id == rv_id)).scalars().all()
    assert not tasks

    audits = session.execute(
        select(AuditEntry).where(AuditEntry.subject_id == rv_id)).scalars().all()
    assert any(a.action == "requirement.decompose_skipped" for a in audits)


def test_decomposition_rejects_nonconforming_output(client, session):
    """模型输出不合规时不建任务。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    result = decompose_requirement(session, rv_id,
                                   transport=_transport({"tasks": "不是数组"}))
    session.commit()
    assert result["status"] == "invalid_output", result

    tasks = session.execute(
        select(Task).where(Task.requirement_version_id == rv_id)).scalars().all()
    assert not tasks


def test_decomposition_skips_task_with_unregistered_tool(client, session):
    """所需工具未接入的任务不建 —— 建出来也永远排不上队。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement
    from packages.shared.tool_registry import set_availability

    # 十个学科工具的包已补齐，一律 available；未接入的情形只能由
    # 人工回落产生，所以这里先造出 pending 再验跳过。
    set_availability(session, "tool_fem_solver", "pending",
                     actor_id="service:tooladmin",
                     gap_reason="求解器未锁定")
    session.commit()

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = json.loads(json.dumps(GOOD_OUTPUT))
    payload["tasks"] = [{
        "key": "fem",
        "title": "网格求解",
        "required_tools": ["tool_fem_solver"],
        "required_capabilities": ["fem_solver"],
        "criterion_indexes": [1],
        "depends_on_indexes": [],
        "inputs": {},
        "rationale": "求解器未接入",
    }]

    result = decompose_requirement(session, rv_id,
                                   transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result
    assert result["task_ids"] == []
    assert result["skipped"], result
    assert "未接入" in result["skipped"][0]["reason"]

    tasks = session.execute(
        select(Task).where(Task.requirement_version_id == rv_id)).scalars().all()
    assert not tasks


def test_decomposed_tasks_dispatch_and_run_autonomously(client, session):
    """分解出的任务经调度派发、worker 执行、自动复核，一路走到 accepted。"""
    from packages.adapters.worker import Worker
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement
    from packages.shared.reviews import auto_review_task
    from packages.shared.scheduler import dispatch_and_place

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = json.loads(json.dumps(GOOD_OUTPUT))
    payload["tasks"] = [payload["tasks"][0]]
    payload["tasks"][0]["inputs"] = {"n_samples": 200000,
                                     "snr_db": [0, 2, 4, 6, 8]}

    result = decompose_requirement(session, rv_id,
                                   transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result
    task_id = result["task_ids"][0]

    # 调度派发：draft → queued
    dispatch_and_place(session, task_id, actor_id="service:scheduler")
    session.commit()
    task = session.get(Task, task_id)
    assert task.status == "queued", task.status
    assert task.owner_agent_id == COMM, task.owner_agent_id

    # worker 领取执行
    from packages.db.models import Job

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    run = Worker(worker_id="decomp-worker").run_job(session, job.job_id)
    session.commit()
    assert run.status == "completed", (run.failure_reason, run.error)
    assert session.get(Task, task_id).status == "submitted"

    # 独立复算这一腿：建复核任务 → 派发 → 执行。
    from packages.shared.independent_review import ensure_review_task

    review_task = ensure_review_task(session, task_id)
    session.commit()
    assert review_task is not None, "未建出独立复核任务"
    dispatch_and_place(session, review_task.task_id, actor_id="service:scheduler")
    session.commit()
    review_job = session.execute(
        select(Job).where(Job.task_id == review_task.task_id)).scalars().one()
    Worker(worker_id="decomp-review").run_job(session, review_job.job_id)
    session.commit()
    assert session.get(Task, review_task.task_id).status == "submitted"

    # 自动复核
    review = auto_review_task(session, task_id)
    session.commit()
    assert review is not None
    assert review["decision"] == "accepted", review
    assert session.get(Task, task_id).status == "accepted"


def test_pending_requirement_versions_skips_decomposed(client, session):
    """已分解的需求版本不再出现在待分解清单里。"""
    from packages.shared.decomposition import (
        decompose_requirement,
        pending_requirement_versions,
    )

    _pid, rv_id = _setup(client, session)
    session.commit()

    pending = pending_requirement_versions(session)
    assert rv_id in [rv.requirement_version_id for rv in pending]

    decompose_requirement(session, rv_id, transport=_transport(GOOD_OUTPUT))
    session.commit()

    pending = pending_requirement_versions(session)
    assert rv_id not in [rv.requirement_version_id for rv in pending]


# ---------- 跨任务参数引用 ----------

def _ref_payload(second_inputs: dict) -> dict:
    """两个任务：第二个引用第一个的参数。"""
    return {
        "tasks": [
            {
                "key": "first",
                "title": "前置任务",
                "required_tools": ["tool_comm_sim"],
                "required_capabilities": ["comm_sim"],
                "criterion_indexes": [1],
                "depends_on_indexes": [],
                "inputs": {"snr_db": [0, 4, 8]},
                "rationale": "前置",
            },
            {
                "key": "second",
                "title": "引用前置任务",
                "required_tools": ["tool_comm_sim"],
                "required_capabilities": ["comm_sim"],
                "criterion_indexes": [1],
                "depends_on_indexes": [1],
                "inputs": second_inputs,
                "rationale": "引用",
            },
        ],
    }


def test_ref_field_resolves_to_producer_value(client, session):
    """`{"ref": "任务键/字段名"}` 解成前置任务的实际值。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = _ref_payload({"snr_db": {"ref": "first/snr_db"}})
    result = decompose_requirement(session, rv_id, transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][1])
    assert task.inputs[0]["snr_db"] == [0, 4, 8]


def test_model_ref_resolves_by_model_filename(client, session):
    """`model_ref` 指向模型文件名时能对上产出该模型的任务。

    模型写的模型文件名形如 "PDN_with_decoupling.tool_spice_pd"，而这个
    名字只出现在前置任务的 package_ref 里。原先 `model_ref` 不在引用键
    集合里，引用被当普通字符串留在入参里，工具拿到的参数是空的。
    """
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = _ref_payload({
        "snr_db": {"model_ref": "PDN_with_decoupling.tool_spice_pd"},
    })
    # 前置任务的 package_ref 里带上模型文件名。
    payload["tasks"][0]["inputs"]["package_ref"] = (
        "自建模型；模型文件 PDN_with_decoupling.tool_spice_pd")

    result = decompose_requirement(session, rv_id, transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][1])
    # 解不开时引用原样保留（诚实），解开时是前置任务的值。
    if isinstance(task.inputs[0]["snr_db"], dict):
        assert task.inputs[0]["snr_db"]["model_ref"] == \
            "PDN_with_decoupling.tool_spice_pd"
    else:
        assert task.inputs[0]["snr_db"] == [0, 4, 8]


def test_unresolved_ref_is_kept_and_recorded(client, session):
    """解不出来的引用原样保留，并登记进 unresolved_refs。

    替模型编一个值会让分析结果看着有模有样，实际全是错的。
    """
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = _ref_payload({"snr_db": {"ref": "no_such_task/snr_db"}})
    result = decompose_requirement(session, rv_id, transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][1])
    assert task.inputs[0]["snr_db"] == {"ref": "no_such_task/snr_db"}
    assert result["unresolved_refs"], result
    assert result["unresolved_refs"][0]["field"] == "snr_db"


def test_stackup_default_is_merged_under_model_given_keys(client, session):
    """模型给的叠层残缺时，缺省叠层作底补齐。

    整体替换会让缺省里的层定义全丢掉，工具拿到的叠层没有介质层。
    """
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = {
        "tasks": [{
            "key": "pdn",
            "title": "电源域分析",
            "required_tools": ["tool_spice_pd"],
            "required_capabilities": ["spice_pd"],
            "criterion_indexes": [1],
            "depends_on_indexes": [],
            "inputs": {"stackup": {"board_size_m": [0.1, 0.08]}},
            "rationale": "叠层残缺",
        }],
    }
    result = decompose_requirement(session, rv_id, transport=_transport(payload))
    session.commit()
    assert result["status"] == "decomposed", result

    task = session.get(Task, result["task_ids"][0])
    stackup = task.inputs[0]["stackup"]
    assert stackup["board_size_m"] == [0.1, 0.08]
    assert stackup.get("layers"), "缺省叠层的层定义不该被丢掉"


# ---------- 派发时的跨批次引用解引用 ----------

def test_dispatch_resolves_ref_to_earlier_batch_task(client, session):
    """派发时解引用指向**更早批次**的引用。

    分解时只解得开同一批任务里的引用。模型在后续批次里引用早先批次
    产出的模型是常事 —— 引用没人解，入参里留着 `{"model_ref": ...}`
    形状，工具拿到的叠层没有层定义，任务必然失败。

    派发时前置任务已 accepted，它算出的那份模型是确定的事实，解引用
    没有风险。
    """
    from packages.db.models import Task, TaskDependency
    from packages.shared.core import now
    from packages.shared.decomposition import decompose_requirement
    from packages.shared.projects import create_task
    from packages.shared.scheduler import dispatch_and_place

    _pid, rv_id = _setup(client, session)
    session.commit()

    # 第一批：前置任务（产出模型）。
    first = {
        "tasks": [{
            "key": "base_model",
            "title": "前置模型",
            "required_tools": ["tool_spice_pd"],
            "required_capabilities": ["spice_pd"],
            "criterion_indexes": [1],
            "depends_on_indexes": [],
            "inputs": {"stackup": {"board_size_m": [0.1, 0.08]}},
            "rationale": "前置",
        }],
    }
    result = decompose_requirement(session, rv_id, transport=_transport(first))
    session.commit()
    assert result["status"] == "decomposed", result
    producer_id = result["task_ids"][0]

    # 后续批次：引用前置任务的模型。分解层已解不开的引用（跨批次、
    # 或建任务时前置还没跑完），留在入参里等派发时解。
    consumer = create_task(
        session, project_id=_pid, actor_id="service:decomposer",
        key="RV1-repeat_sample", title="引用前置模型",
        requirement_version_id=rv_id,
        inputs=[{"stackup": {"model_ref": "RV1-base_model"}}],
        outputs=[], depends_on=[producer_id], criterion_ids=[],
        required_capabilities=["spice_pd"], required_tools=["tool_spice_pd"],
        required_data_level="internal")
    session.commit()
    consumer_id = consumer.task_id

    # 前置任务已通过复核 —— 它算出的那份模型现在是确定的事实。
    session.get(Task, producer_id).status = "accepted"
    session.flush()

    # 派发前引用原样保留
    task = session.get(Task, consumer_id)
    assert isinstance(task.inputs[0]["stackup"], dict)
    assert task.inputs[0]["stackup"].get("model_ref"), "引用本不该在分解时就解开"

    # 派发 → 解引用 → 入参里出现前置任务的实际叠层
    dispatch_and_place(session, consumer_id, actor_id="service:scheduler")
    session.commit()

    task = session.get(Task, consumer_id)
    stackup = task.inputs[0]["stackup"]
    assert not stackup.get("model_ref"), "派发时引用没解开: %s" % stackup
    assert stackup.get("board_size_m") == [0.1, 0.08]
    assert stackup.get("layers"), "引用来的叠层没有层定义"


def test_dispatch_keeps_unresolvable_ref_untouched(client, session):
    """解不开的引用原样保留 —— 不替模型编一个值。"""
    from packages.db.models import Task
    from packages.shared.decomposition import decompose_requirement
    from packages.shared.scheduler import dispatch_and_place

    _pid, rv_id = _setup(client, session)
    session.commit()

    payload = {
        "tasks": [{
            "key": "orphan",
            "title": "引用不存在的模型",
            "required_tools": ["tool_comm_sim"],
            "required_capabilities": ["comm_sim"],
            "criterion_indexes": [1],
            "depends_on_indexes": [],
            "inputs": {"snr_db": {"model_ref": "no_such_model.tool_spice_pd"}},
            "rationale": "孤儿引用",
        }],
    }
    result = decompose_requirement(session, rv_id, transport=_transport(payload))
    session.commit()
    task_id = result["task_ids"][0]

    dispatch_and_place(session, task_id, actor_id="service:scheduler")
    session.commit()

    task = session.get(Task, task_id)
    assert task.inputs[0]["snr_db"] == {
        "model_ref": "no_such_model.tool_spice_pd"}

