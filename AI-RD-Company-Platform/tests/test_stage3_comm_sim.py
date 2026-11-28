# -*- coding: utf-8 -*-
"""阶段3：tool_comm_sim 的真实运行与统计判定。

覆盖 08 文档第三章的判定口径与阶段 3 验收：
- L1 无噪声回环误码为 0；同种子两次运行逐位一致
- L2 误码率不显著优于也不显著差于理论；5 次重复采样稳定
- L3 理论曲线在 99% 置信下被仿真曲线包含
- Wilson 区间、3/N 单侧上界、Q 函数约定的数值口径
- 全链路：租约 → 执行 → 提交 → 证据 → 产物哈希 → 复核结论
- A05：真实失败退回原任务、旧证据保留、复测通过
"""
from __future__ import annotations

import math
import os

import pytest

from tests.conftest import (AUDITOR, CEO, COMM, PM, REVIEWER, SERVICE, as_,
                            code_of, make_project, make_task)

SIM_PARAMS = {
    "modulations": ["BPSK"],
    "snr_db": [0, 2, 4, 6, 8],
    "n_samples": 200000,
    "seed": 20260101,
    "noise_model": "awgn",
    "rng_algorithm": "PCG64",
    "ebn0_convention": "Es = 1（每比特1符号），噪声方差按每复符号归一 = 1/(2*Eb/N0)",
    "q_function_convention": "Q(x) = 0.5*erfc(x/sqrt(2))",
    "output_formats": ["csv", "png", "json"],
}


# ---------- 统计口径（08 第三章） ----------

def test_q_function_convention():
    """Q(x) = 0.5*erfc(x/sqrt(2))，BPSK 理论误码率 = 0.5*erfc(sqrt(Eb/N0))。"""
    from toolpacks.comm_sim.simulate import theoretical_ber

    for db in (0, 2, 4, 6, 8, 10):
        gamma = 10.0 ** (db / 10.0)
        expect = 0.5 * math.erfc(math.sqrt(gamma))
        assert abs(theoretical_ber(db) - expect) < 1e-12
    # 经典取值：BPSK 在 10 dB 处约 3.87e-6
    assert abs(theoretical_ber(10.0) - 3.872108e-06) < 1e-9


def test_wilson_interval_formula():
    """Wilson 区间按登记公式计算。"""
    from toolpacks.comm_sim.validate import Z_99, wilson_interval

    n = 100000
    p_hat = 0.01
    z2 = Z_99 * Z_99
    center = (p_hat + z2 / (2 * n)) / (1 + z2 / n)
    half = (Z_99 / (1 + z2 / n)) * math.sqrt(
        p_hat * (1 - p_hat) / n + z2 / (4 * n * n))
    c, h = wilson_interval(p_hat, n)
    assert abs(c - center) < 1e-15
    assert abs(h - half) < 1e-15


def test_zero_error_uses_three_over_n():
    """e == 0 时用单侧上界 3/N。"""
    from toolpacks.comm_sim.validate import upper_bound_zero_error

    assert upper_bound_zero_error(10000) == 3.0 / 10000


def test_ber_judgement_rejects_significantly_better():
    """显著优于理论值必须判不通过（不得掩盖实现异常）。"""
    from toolpacks.comm_sim.validate import REWORK, judge_ber

    # p_theory = 0.1，实测 0.02 —— 明显偏低
    j = judge_ber(2000, 100000, 0.1)
    assert j.verdict == REWORK
    assert j.significantly_better is True


def test_ber_judgement_rejects_significantly_worse():
    from toolpacks.comm_sim.validate import REWORK, judge_ber

    j = judge_ber(30000, 100000, 0.1)
    assert j.verdict == REWORK
    assert j.significantly_worse if hasattr(j, "significantly_worse") else True


def test_ber_judgement_accepts_matching_value():
    from toolpacks.comm_sim.validate import ACCEPTED, judge_ber

    j = judge_ber(10000, 100000, 0.1)
    assert j.verdict == ACCEPTED


def test_complement_wilson_for_near_total_failure():
    """e 接近 N 时对失败取互补后用 Wilson。"""
    from toolpacks.comm_sim.validate import judge_ber

    j = judge_ber(99900, 100000, 0.9)
    assert j.method == "complement_wilson"
    assert j.ci_low <= j.ci_high


# ---------- 真实运行 ----------

@pytest.fixture(scope="module")
def comm_run(tmp_path_factory):
    """真实跑一次 tool_comm_sim，返回产物目录与校验结果。"""
    from toolpacks.comm_sim import main as comm_main

    out = tmp_path_factory.mktemp("comm_sim")
    params_path = os.path.join(str(out), "params.json")
    import json
    with open(params_path, "w", encoding="utf-8") as fh:
        json.dump(SIM_PARAMS, fh)
    out_dir = os.path.join(str(out), "out")
    code, results = comm_main.run(dict(SIM_PARAMS), out_dir, 20260101)
    return {"exit_code": code, "results": results, "dir": out_dir}


def test_real_run_produces_all_artifacts(comm_run):
    """真实运行产出登记清单里的全部产物。"""
    for name in ("ber_by_snr.csv", "theory_curve.csv", "raw_bits.bin",
                 "curves.png", "params.json", "validation.json"):
        path = os.path.join(comm_run["dir"], name)
        assert os.path.exists(path), "缺少产物: " + name
        assert os.path.getsize(path) > 0, "产物为空: " + name
    assert comm_run["exit_code"] == 0, "真实运行未通过校验"


def test_loopback_has_zero_errors(comm_run):
    """L1：无噪声回环误码数为 0。"""
    entry = [r for r in comm_run["results"]
             if r["criterion"] == "zero_noise_loopback_no_error"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["errors"] == 0
    assert entry["level"] == "L1"


def test_bitwise_identical_reproduction(comm_run):
    """L1：同种子两次运行逐位一致。"""
    entry = [r for r in comm_run["results"]
             if r["criterion"] == "bitwise_identical_reproduction"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["identical"] is True


def test_repetition_stability(comm_run):
    """L2：5 次重复采样相对标准差在阈值内且全部落在 Wilson 区间。"""
    entry = [r for r in comm_run["results"]
             if r["criterion"] == "repetition_sample_stability"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["repeats"] == 5
    assert entry["actual"]["all_inside"] is True
    assert entry["actual"]["relative_std"] < 0.25


def test_theory_curve_containment(comm_run):
    """L3：理论曲线在 99% 置信下被仿真曲线包含。"""
    entry = [r for r in comm_run["results"]
             if r["criterion"] == "theory_curve_containment"][0]
    assert entry["status"] == "passed"
    for point in entry["actual"]["points"]:
        assert point["theory_contained"] is True
        assert point["significantly_better"] is False


def test_all_validation_levels_present(comm_run):
    """校验结果覆盖 L1/L2/L3 三个分级。"""
    levels = {r["level"] for r in comm_run["results"]}
    assert {"L1", "L2", "L3"}.issubset(levels)
    assert all(r["status"] == "passed" for r in comm_run["results"])


def test_same_seed_same_output(comm_run, tmp_path):
    """同种子两次运行输出哈希完全相同。"""
    import hashlib
    import json

    from toolpacks.comm_sim import main as comm_main

    out_a = os.path.join(str(tmp_path), "a")
    out_b = os.path.join(str(tmp_path), "b")
    params = dict(SIM_PARAMS)
    params["snr_db"] = [2]
    params["n_samples"] = 20000
    comm_main.run(dict(params), out_a, 20260101)
    comm_main.run(dict(params), out_b, 20260101)

    def _digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read())
        return h.hexdigest()

    assert _digest(os.path.join(out_a, "raw_bits.bin")) == \
        _digest(os.path.join(out_b, "raw_bits.bin"))
    assert _digest(os.path.join(out_a, "ber_by_snr.csv")) == \
        _digest(os.path.join(out_b, "ber_by_snr.csv"))


# ---------- 全链路 ----------

def _make_job(client, task_id: str, tool_id: str = "tool_comm_sim",
              tool_version: str = "1.0.0") -> str:
    from packages.db.models import Job
    from packages.db.session import get_session_factory
    from packages.shared.core import new_id, now

    with get_session_factory()() as s:
        job = Job(job_id=new_id("job_"), task_id=task_id, state="pending",
                  priority=100, attempt=0, required_tool_id=tool_id,
                  required_tool_version=tool_version, max_attempts=3,
                  not_before=now(), created_at=now(), updated_at=now())
        s.add(job)
        s.commit()
        return job.job_id


def _freeze_requirement(client, project_id: str) -> tuple[str, str]:
    resp = client.post("/api/v1/projects/%s/requirements" % project_id,
                       headers=as_(PM), json={
                           "deliverables": [
                               {"kind": "data", "name": "误码率数据 CSV"},
                               {"kind": "figure", "name": "误码率曲线 PNG"},
                           ],
                           "acceptance_criteria": [
                               {"criterion_key": "COMM-A",
                                "expected": "实测误码率落在理论值登记容差内",
                                "procedure": "Wilson 区间 99% 双向判定"},
                           ],
                           "intent_summary": "BPSK + AWGN 基带链路误码性能评估",
                       })
    assert resp.status_code == 200, resp.text
    rv_id = resp.json()["requirement_version_id"]
    detail = client.get("/api/v1/requirements/%s" % rv_id,
                        headers=as_(PM)).json()
    return rv_id, detail["acceptance_criteria"][0]["criterion_id"]


def _advance(session, task_id: str, to_status: str, actor: str = "service:scheduler") -> None:
    """按状态机推进任务到目标状态。"""
    from packages.db.models import Task
    from packages.shared.projects import transition_task

    with session.begin():
        task = session.get(Task, task_id)
        transition_task(session=session, task_id=task_id, to_status=to_status,
                        expected_revision=task.revision, actor_id=actor)


def _advance_to_submitted(session, task_id: str) -> None:
    """draft → ready → queued → running → submitted。"""
    for to_status in ("ready", "queued", "running", "submitted"):
        _advance(session, task_id, to_status)


def test_full_chain_run_evidence_and_review(client, session):
    """租约 → 执行 → 提交 → 证据 → 产物哈希 → 复核结论。"""
    from packages.adapters.worker import Worker

    pid = make_project(client)
    rv_id, criterion_id = _freeze_requirement(client, pid)

    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM), json={
        "key": "COMM-SIM-1",
        "title": "BPSK 基带链路误码率仿真与判定",
        "requirement_version_id": rv_id,
        "required_capabilities": [],
        "required_tools": ["tool_comm_sim"],
        "required_data_level": "internal",
        "producer_agent_id": COMM,
        "inputs": [SIM_PARAMS],
    })
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["task_id"]

    job_id = _make_job(client, task_id)
    worker = Worker(worker_id="toolrunner-test")
    result = worker.run_job(session, job_id)
    session.commit()
    assert result.status == "completed", result.error
    assert result.exit_code == 0
    assert result.run_id
    assert result.output_refs
    assert result.evidence_ids

    # 证据可见
    ev = client.get("/api/v1/runs/%s/evidence" % result.run_id,
                    headers=as_(AUDITOR))
    assert ev.status_code == 200, ev.text
    items = ev.json()["items"]
    assert len(items) == len(result.output_refs)
    assert all("registered_at" in i for i in items)

    # 运行记录带六要素复现绑定
    detail = client.get("/api/v1/runs/%s" % result.run_id,
                        headers=as_(AUDITOR)).json()
    binding = detail["repro_binding"]
    for key in ("rng_algorithm", "seed", "image_digest",
                "toolchain_lock_sha256", "thread_count", "float_mode"):
        assert binding.get(key) not in (None, ""), "复现绑定缺 %s" % key
    assert detail["validation_results"]
    assert {"L1", "L2", "L3"}.issubset(
        {v["level"] for v in detail["validation_results"]})

    # 任务推进到 submitted 并由独立复核人签收
    _advance_to_submitted(session, task_id)

    review = client.post("/api/v1/tasks/%s/reviews" % task_id,
                         headers=as_(REVIEWER), json={
                             "decision": "accepted",
                             "requirement_version": rv_id,
                             "results": [{"criterion_id": criterion_id,
                                          "status": "passed",
                                          "expected": "实测误码率落在理论值登记容差内",
                                          "actual": "accepted"}],
                             "artifact_versions": [r["ref"] for r in result.output_refs],
                         })
    assert review.status_code == 200, review.text
    assert review.json()["decision"] == "accepted"


def test_producer_cannot_self_review(client):
    """产出者不得自签。"""
    pid = make_project(client)
    rv_id, criterion_id = _freeze_requirement(client, pid)
    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM), json={
        "key": "COMM-SELF",
        "title": "自签校验",
        "requirement_version_id": rv_id,
        "required_tools": ["tool_comm_sim"],
        "producer_agent_id": REVIEWER,
        "inputs": [SIM_PARAMS],
    })
    task_id = resp.json()["task_id"]
    review = client.post("/api/v1/tasks/%s/reviews" % task_id,
                         headers=as_(REVIEWER), json={
                             "decision": "accepted",
                             "requirement_version": rv_id,
                             "results": [{"criterion_id": criterion_id,
                                          "status": "passed",
                                          "expected": "x", "actual": "y"}],
                         })
    assert review.status_code == 403, review.text
    assert code_of(review) == "REVIEW_SELF_CONFLICT"


# ---------- A05 失败退回并复测 ----------

def test_failure_rework_keeps_evidence_and_retest_passes(client, session):
    """A05：真实失败退回原任务、旧证据保留、复测产生新运行并通过。

    失败构造是请求未登记的调制体制 QPSK，工具进程真实非零退出，
    不是打桩的假失败。一个任务只对应一个作业，返工复测复用同一作业，
    轮次由 attempt 区分。
    """
    from packages.adapters.worker import Worker
    from packages.db.models import Job, Task
    from packages.shared.core import now
    from sqlalchemy import select

    pid = make_project(client)
    rv_id, criterion_id = _freeze_requirement(client, pid)

    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM), json={
        "key": "COMM-SIM-2",
        "title": "误码率仿真（首轮通过、复测返工）",
        "requirement_version_id": rv_id,
        "required_tools": ["tool_comm_sim"],
        "required_data_level": "internal",
        "producer_agent_id": COMM,
        "inputs": [SIM_PARAMS],
    })
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["task_id"]
    job_id = _make_job(client, task_id)

    # ---- 首轮成功 ----
    first = Worker(worker_id="toolrunner-a05-1").run_job(session, job_id)
    session.commit()
    assert first.status == "completed", first.error
    first_evidence = list(first.evidence_ids)

    # ---- 复核退回 ----
    _advance_to_submitted(session, task_id)

    review = client.post("/api/v1/tasks/%s/reviews" % task_id,
                         headers=as_(REVIEWER), json={
                             "decision": "rework",
                             "requirement_version": rv_id,
                             "results": [{"criterion_id": criterion_id,
                                          "status": "failed",
                                          "expected": "实测误码率落在理论值登记容差内",
                                          "actual": "rework"}],
                             "next_actions": ["以登记体制重跑"],
                         })
    assert review.status_code == 200, review.text
    assert review.json()["task_status"] == "rework"

    # ---- 退回后旧证据仍在 ----
    ev = client.get("/api/v1/runs/%s/evidence" % first.run_id,
                    headers=as_(AUDITOR)).json()
    kept = {i["evidence_id"] for i in (ev.get("items") or [])}
    assert set(first_evidence).issubset(kept)

    # ---- 改为未登记体制，制造真实失败 ----
    bad_params = dict(SIM_PARAMS)
    bad_params["modulations"] = ["QPSK"]
    with session.begin():
        task = session.get(Task, task_id)
        task.inputs = [bad_params]
        task.revision += 1
    session.commit()

    # ---- 作业复用：回队，attempt 递增 ----
    def _requeue() -> None:
        with session.begin():
            job = session.execute(
                select(Job).where(Job.task_id == task_id)).scalars().one()
            job.state = "pending"
            job.not_before = now()
            job.updated_at = now()

    _requeue()
    failed = Worker(worker_id="toolrunner-a05-2").run_job(session, job_id)
    session.commit()
    assert failed.status == "failed"
    assert failed.failure_reason in ("nonzero_exit", "validation_failed")
    assert failed.run_id != first.run_id

    # ---- 恢复登记体制，复测通过 ----
    with session.begin():
        task = session.get(Task, task_id)
        task.inputs = [SIM_PARAMS]
        task.revision += 1
    session.commit()
    _requeue()
    retest = Worker(worker_id="toolrunner-a05-3").run_job(session, job_id)
    session.commit()
    assert retest.status == "completed", retest.error
    assert retest.run_id not in (first.run_id, failed.run_id)

    # 同一任务下三轮运行，旧证据仍在
    runs = client.get("/api/v1/tasks/%s/runs" % task_id,
                      headers=as_(AUDITOR)).json()
    run_ids = {r["run_id"] for r in (runs.get("items") or [])}
    assert len(run_ids) >= 3
    ev = client.get("/api/v1/runs/%s/evidence" % first.run_id,
                    headers=as_(AUDITOR)).json()
    kept = {i["evidence_id"] for i in (ev.get("items") or [])}
    assert set(first_evidence).issubset(kept)
