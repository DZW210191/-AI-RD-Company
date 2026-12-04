# -*- coding: utf-8 -*-
"""独立复核任务：产出者之外的复算。

覆盖这条链路：
    产出任务 submitted → 自动建复核任务（异种子）→ 复核任务被派发
    → 复核人执行 → 产出任务的复核结论以两轮结果比对为依据

以及四条不应发生的事：
- 复核任务不递归建复核任务；
- 产出返工后按轮次建新的复核任务，不复用上一轮的结论；
- 产出者本人不被派发复核任务；
- 复算侧工具判据不通过时，复核结论仍以「比对」为准，而不是拿
  复算侧的一次抽样涨落当缺陷。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from tests.conftest import COMM, PM, REVIEWER, as_, make_project

SIM_PARAMS = {
    "modulations": ["BPSK"],
    "snr_db": [0, 2, 4, 6, 8],
    "n_samples": 200000,
    "seed": 20260101,
    "noise_model": "awgn",
    "rng_algorithm": "PCG64",
    "ebn0_convention": "Es = 1（每比特1符号），噪声方差按每复符号归一 = 1/(2*Eb/N0)",
    "q_function_convention": "Q(x) = 0.5*erfc(x/sqrt(2))",
}


def _setup(client, session, key: str = "REV-1") -> tuple[str, str, str]:
    """建项目、冻结需求、建产出任务。返回 (project_id, task_id, criterion_id)。"""
    from packages.db.models import AcceptanceCriterion

    pid = make_project(client)
    resp = client.post("/api/v1/projects/%s/requirements" % pid,
                       headers=as_(PM), json={
                           "deliverables": [{"kind": "data", "name": "误码率数据 CSV"}],
                           "acceptance_criteria": [
                               {"criterion_key": "REV-A",
                                "expected": "实测误码率落在理论值登记容差内",
                                "procedure": "Wilson 区间 99% 双向判定"},
                           ],
                           "intent_summary": "独立复核链路验证",
                       })
    assert resp.status_code == 200, resp.text
    rv_id = resp.json()["requirement_version_id"]

    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM), json={
        "key": key,
        "title": "产出任务 " + key,
        "requirement_version_id": rv_id,
        "required_capabilities": [],
        "required_tools": ["tool_comm_sim"],
        "required_data_level": "internal",
        "producer_agent_id": COMM,
        "inputs": [dict(SIM_PARAMS)],
    })
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["task_id"]

    with session.begin():
        crit = session.execute(
            select(AcceptanceCriterion)
            .where(AcceptanceCriterion.requirement_version_id == rv_id)
        ).scalars().one()
        criterion_id = crit.criterion_id
    return pid, task_id, criterion_id


def _make_job(session, task_id: str, tool_id: str = "tool_comm_sim",
              tool_version: str = "1.0.0") -> str:
    from packages.db.models import Job
    from packages.shared.core import new_id, now

    job = Job(job_id=new_id("job_"), task_id=task_id, state="pending",
              priority=100, attempt=0, required_tool_id=tool_id,
              required_tool_version=tool_version, max_attempts=3,
              not_before=now(), created_at=now(), updated_at=now())
    session.add(job)
    session.flush()
    return job.job_id


def _queue(session, task_id: str) -> None:
    """把任务推到 queued（模拟派发落位的效果）。"""
    from packages.db.models import Task
    from packages.shared.projects import transition_task

    for to_status in ("ready", "queued"):
        task = session.get(Task, task_id)
        if task.status == to_status:
            continue
        transition_task(session=session, task_id=task_id, to_status=to_status,
                        expected_revision=task.revision, actor_id="service:scheduler")


def _status(session, task_id: str) -> str:
    from packages.db.models import Task

    return session.get(Task, task_id).status


def _run(session, task_id: str, worker_id: str) -> None:
    """领取并执行该任务的作业。"""
    from packages.adapters.worker import Worker
    from packages.db.models import Job

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    Worker(worker_id=worker_id).run_job(session, job.job_id)
    session.commit()


def _dispatch(session, task_id: str) -> None:
    """按真实派发路径落位：draft → queued，并派给一个候选。"""
    from packages.shared.scheduler import dispatch_and_place

    dispatch_and_place(session, task_id, actor_id="service:scheduler")
    session.commit()


def _produce_and_review(session, client, key: str) -> dict:
    """跑完产出与复算两轮，返回自动复核结论。

    产出任务跑完 → 建复核任务 → 复核任务派发执行 → 产出任务自动复核。
    """
    from packages.shared.reviews import auto_review_task

    _pid, task_id, _criterion = _setup(client, session, key=key)
    _queue(session, task_id)
    _make_job(session, task_id)
    session.commit()
    _run(session, task_id, "rev-producer")

    assert _status(session, task_id) == "submitted"

    # 第一次自动复核：复核任务刚建出来，还没跑 —— 不下结论。
    assert auto_review_task(session, task_id) is None
    session.commit()

    review_task = _find_review_task(session, task_id)
    assert review_task is not None
    # 走真实派发：复核任务由派发层选中非产出者承接。
    _dispatch(session, review_task.task_id)
    _run(session, review_task.task_id, "rev-reviewer")

    result = auto_review_task(session, task_id)
    session.commit()
    return result


def _find_review_task(session, task_id: str):
    from packages.db.models import Task

    return session.execute(
        select(Task).where(Task.parent_task_id == task_id)).scalars().first()


# ---------- 建复核任务 ----------

def test_review_task_is_created_with_independence_fields(client, session):
    """复核任务带 review_only 与产出者标记，父子关联指向产出任务。"""
    from packages.shared.independent_review import ensure_review_task

    _pid, task_id, _criterion = _setup(client, session, key="REV-FIELDS")
    session.commit()

    review = ensure_review_task(session, task_id)
    session.commit()
    assert review is not None
    assert review.review_only is True
    assert review.producer_agent_id == COMM
    assert review.parent_task_id == task_id
    assert review.required_capabilities == ["independent_review"]
    assert review.allowed_tools == ["tool_comm_sim"]


def test_review_task_uses_different_seed(client, session):
    """复核种子必须与产出种子不同 —— 同种子不是独立复算。"""
    from packages.shared.independent_review import (
        REVIEW_SEED_OFFSET, ensure_review_task,
    )

    _pid, task_id, _criterion = _setup(client, session, key="REV-SEED")
    session.commit()

    review = ensure_review_task(session, task_id)
    session.commit()
    producer_seed = session.get(type(review), task_id).inputs[0]["seed"]
    review_seed = review.inputs[0]["seed"]
    assert review_seed != producer_seed
    assert review_seed == producer_seed + REVIEW_SEED_OFFSET


def test_review_task_does_not_recurse(client, session):
    """复核任务不再建复核任务 —— 否则复核链没有尽头。"""
    from packages.shared.independent_review import ensure_review_task

    _pid, task_id, _criterion = _setup(client, session, key="REV-NOREC")
    session.commit()

    review = ensure_review_task(session, task_id)
    session.commit()
    assert ensure_review_task(session, review.task_id) is None
    session.commit()

    assert len(session.execute(
        select(type(review)).where(type(review).parent_task_id == review.task_id)
    ).scalars().all()) == 0


def test_review_task_is_idempotent(client, session):
    """重复调用不会建出第二个复核任务。"""
    from packages.shared.independent_review import ensure_review_task

    _pid, task_id, _criterion = _setup(client, session, key="REV-IDEM")
    session.commit()

    first = ensure_review_task(session, task_id)
    session.commit()
    second = ensure_review_task(session, task_id)
    session.commit()
    assert first.task_id == second.task_id


def test_second_round_review_task_gets_new_ordinal(client, session):
    """产出返工重跑后配新一轮复核 —— 不复用上一轮的结论。"""
    from packages.shared.independent_review import (
        ensure_review_task, review_key,
    )

    _pid, task_id, _criterion = _setup(client, session, key="REV-ROUND")
    session.commit()

    first = ensure_review_task(session, task_id)
    session.commit()
    assert first.key == review_key("REV-ROUND", 1)

    # 产出跑完一轮成功：轮次编号为 1，复核任务仍是第 1 轮那个。
    _queue(session, task_id)
    _make_job(session, task_id)
    session.commit()
    _run(session, task_id, "rev-round-1")
    session.commit()

    same = ensure_review_task(session, task_id)
    session.commit()
    assert same.key == review_key("REV-ROUND", 1)
    assert same.task_id == first.task_id

    # 产出被复核打回后再跑一轮成功：这是第 2 轮产出，配第 2 轮复核。
    from packages.db.models import Job, Task

    task = session.get(Task, task_id)
    task.status = "rework"
    task.revision += 1
    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    job.state = "pending"
    job.max_attempts = max(int(job.max_attempts), int(job.attempt) + 1)
    session.commit()
    _queue(session, task_id)
    session.commit()
    _run(session, task_id, "rev-round-2")
    session.commit()

    second = ensure_review_task(session, task_id)
    session.commit()
    assert second.key == review_key("REV-ROUND", 2)
    assert second.task_id != first.task_id


# ---------- 派发的独立性 ----------

def test_producer_is_excluded_from_review_candidates(client, session):
    """产出者本人不得成为复核任务的候选人。"""
    from packages.shared.scheduler import (
        hard_filter, load_candidates, load_dispatch_task,
    )

    _pid, task_id, _criterion = _setup(client, session, key="REV-CAND")
    session.commit()

    from packages.shared.independent_review import ensure_review_task

    review = ensure_review_task(session, task_id)
    session.commit()

    dt = load_dispatch_task(session, review.task_id)
    candidates = load_candidates(session)
    passed, rejected = hard_filter(dt, candidates)
    passed_ids = [c.agent_id for c in passed]
    assert COMM not in passed_ids
    assert REVIEWER in passed_ids
    # 产出者被排除的原因记在 rejected 里。
    assert len(rejected) >= 1


# ---------- 比对判据 ----------

def test_auto_review_uses_independent_recompute(client, session):
    """复核结论以复算那一轮为依据，复核人是真正重算过的人。"""
    result = _produce_and_review(session, client, key="REV-AUTO")
    assert result is not None, "自动复核未产出结论"
    assert result["decision"] == "accepted", result
    assert result["source"] == "independent_recompute"
    assert result["reviewer_id"] == REVIEWER
    assert result["reviewer_id"] != COMM
    assert result["mismatches"] == []
    assert result["failed_checks"] == []


def test_review_records_independence_digest(client, session):
    """复核结论登记异环境摘要 —— 证明确实换了种子重算。"""
    from packages.db.models import Review
    from packages.shared.independent_review import (
        independence_digest, effective_seed,
    )

    result = _produce_and_review(session, client, key="REV-DIGEST")
    assert result is not None
    row = session.execute(
        select(Review).where(Review.review_id == result["review_id"])
    ).scalars().one()
    assert row.independence_env_digest
    assert row.independence_env_digest.startswith("sha256:")

    # 摘要必须因种子而异：同种子重算得到的摘要与产出那轮相同，
    # 那就不构成独立性证据。
    from packages.db.models import Run, Task

    producer = session.get(Task, result["task_id"])
    review_task = session.get(Task, result["review_task_id"])
    producer_run = session.execute(
        select(Run).where(Run.task_id == producer.task_id)
        .order_by(Run.attempt.desc()).limit(1)).scalars().one()
    review_run = session.get(Run, result["basis_run_id"])

    producer_digest = independence_digest(
        session, producer_run, effective_seed(session, producer))
    review_digest = independence_digest(
        session, review_run, effective_seed(session, review_task))
    assert producer_digest != review_digest
    assert effective_seed(session, producer) != effective_seed(session, review_task)


def test_review_task_is_closed_after_comparison(client, session):
    """复核任务在比对完成后收尾 —— 不留在 submitted 假装还在等复核。"""
    from packages.db.models import Task

    _pid, task_id, _criterion = _setup(client, session, key="REV-CLOSE")
    _queue(session, task_id)
    _make_job(session, task_id)
    session.commit()
    _run(session, task_id, "close-producer")

    result = _produce_and_review_tail(session, client, task_id)
    assert result is not None
    review_task = session.get(Task, result["review_task_id"])
    assert review_task.status == "accepted"


def _produce_and_review_tail(session, client, task_id: str) -> dict:
    """产出已跑完，只跑复算这一腿并出结论。"""
    from packages.shared.reviews import auto_review_task

    # 复核任务由自动复核链路建出。
    auto_review_task(session, task_id)
    session.commit()
    review_task = _find_review_task(session, task_id)
    assert review_task is not None
    _dispatch(session, review_task.task_id)
    _run(session, review_task.task_id, "close-reviewer")
    result = auto_review_task(session, task_id)
    session.commit()
    return result


def test_review_task_runs_to_submitted_even_when_tool_criteria_fail(client, session):
    """复算侧工具判据不通过时，复核任务仍然算「做成了」。

    工具退出码反映的是产出方的产物在复算环境下的表现 —— 那是比对的
    对象，不是复算任务自身的成败。若按退出码判，复核任务会因抽样
    涨落进返工循环，而结论该由比对给出。
    """
    from packages.shared.independent_review import ensure_review_task

    _pid, task_id, _criterion = _setup(client, session, key="REV-TOOLFAIL")
    session.commit()

    review = ensure_review_task(session, task_id)
    session.commit()

    # 复算用的种子恰好落在容差边缘：抽样涨落会让工具判据不通过。
    review.inputs = [dict(SIM_PARAMS, seed=SIM_PARAMS["seed"] + 7919)]
    session.commit()

    _queue(session, review.task_id)
    _make_job(session, review.task_id)
    session.commit()
    _run(session, review.task_id, "rev-toolfail")

    assert _status(session, review.task_id) == "submitted"


def test_review_task_goes_to_rework_when_no_measurements(client, session):
    """复算没测到东西才算复算没做成 —— 那时才进返工。"""
    from packages.db.models import Job
    from packages.shared.independent_review import ensure_review_task

    _pid, task_id, _criterion = _setup(client, session, key="REV-NOMEAS")
    session.commit()

    review = ensure_review_task(session, task_id)
    session.commit()

    # 复算用的参数让工具直接报错退出：没有校验结果，什么也没测到。
    bad = dict(SIM_PARAMS, modulations=["QPSK"])
    review.inputs = [bad]
    session.commit()

    _queue(session, review.task_id)
    _make_job(session, review.task_id)
    session.commit()
    _run(session, review.task_id, "rev-nomeas")

    assert _status(session, review.task_id) == "rework"

    # 作业必须回到队列，否则复算的重跑永远排不上队。
    job = session.execute(
        select(Job).where(Job.task_id == review.task_id)).scalars().one()
    assert job.state == "pending"


# ---------- 测量抽取与比对的单元口径 ----------

def test_extract_measurements_uses_ordinal_as_point_key():
    """工具条目不带点位字段时，用出现序号定位同一次测量。"""
    from packages.shared.independent_review import extract_measurements

    results = [
        {"criterion": "ber_within_tolerance",
         "actual": {"p_hat": 0.078, "errors": 15600, "n_samples": 200000},
         "tolerance_applied": {"effective": 0.0118}},
        {"criterion": "ber_within_tolerance",
         "actual": {"p_hat": 0.037, "errors": 7400, "n_samples": 200000},
         "tolerance_applied": {"effective": 0.0056}},
    ]
    out = extract_measurements(results)
    assert set(out) == {"ber_within_tolerance#0", "ber_within_tolerance#1"}
    assert out["ber_within_tolerance#0"]["values"]["p_hat"] == 0.078
    # 计数不是比率，不参与比对。
    assert "errors" not in out["ber_within_tolerance#0"]["values"]


def test_compare_measurements_flags_out_of_tolerance_difference():
    """差值超出 2 倍登记容差即判不一致。"""
    from packages.shared.independent_review import (
        compare_measurements, extract_measurements,
    )

    producer = extract_measurements([
        {"criterion": "ber", "actual": {"p_hat": 0.078},
         "tolerance_applied": {"effective": 0.0118}}])
    review = extract_measurements([
        {"criterion": "ber", "actual": {"p_hat": 0.120},
         "tolerance_applied": {"effective": 0.0118}}])
    mismatches = compare_measurements(producer, review)
    assert len(mismatches) == 1
    assert mismatches[0]["delta"] == pytest.approx(0.042)
    assert mismatches[0]["limit"] == pytest.approx(0.0236)


def test_compare_measurements_accepts_sampling_noise():
    """抽样涨落（差值小于 2 倍容差）不判不一致。"""
    from packages.shared.independent_review import (
        compare_measurements, extract_measurements,
    )

    producer = extract_measurements([
        {"criterion": "ber", "actual": {"p_hat": 0.078},
         "tolerance_applied": {"effective": 0.0118}}])
    review = extract_measurements([
        {"criterion": "ber", "actual": {"p_hat": 0.0792},
         "tolerance_applied": {"effective": 0.0118}}])
    assert compare_measurements(producer, review) == []
