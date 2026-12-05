# -*- coding: utf-8 -*-
"""自主执行闭环：没有人手工点，任务自己走完。

覆盖三条链路：
    queued → worker 领取 → running → 提交 → submitted → 自动复核 → accepted
    失败 → rework → 作业回队 → 重新领取 → 重跑
    复核人由规则选出，产出者不得自签

这里的每一步都由服务身份完成，没有一次手工推进 —— 这正是与既有
阶段 3 测试的区别：那边用手工 _advance_to_submitted 模拟提交，
这边验证的是真实无人值守路径。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from tests.conftest import COMM, PM, as_, make_project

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


def _setup_task(client, session, key: str = "AUTO-1",
                inputs=None) -> tuple[str, str, str]:
    """建项目、冻结需求、建任务。返回 (project_id, task_id, criterion_id)。"""
    from packages.db.models import AcceptanceCriterion

    pid = make_project(client)
    resp = client.post("/api/v1/projects/%s/requirements" % pid,
                       headers=as_(PM), json={
                           "deliverables": [{"kind": "data", "name": "误码率数据 CSV"}],
                           "acceptance_criteria": [
                               {"criterion_key": "AUTO-A",
                                "expected": "实测误码率落在理论值登记容差内",
                                "procedure": "Wilson 区间 99% 双向判定"},
                           ],
                           "intent_summary": "自主执行闭环验证",
                       })
    assert resp.status_code == 200, resp.text
    rv_id = resp.json()["requirement_version_id"]

    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM), json={
        "key": key,
        "title": "自主执行闭环任务 " + key,
        "requirement_version_id": rv_id,
        "required_capabilities": [],
        "required_tools": ["tool_comm_sim"],
        "required_data_level": "internal",
        "producer_agent_id": COMM,
        "inputs": [inputs if inputs is not None else SIM_PARAMS],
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
    """把任务推到 queued —— 这是派发落位的效果，这里直接模拟其结果。

    只做缺失的那一步：返工任务已被推到 ready 时不该再走 ready→ready。
    """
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


def _run_review_leg(session, task_id: str) -> None:
    """跑完独立复算这一腿：建复核任务 → 派发 → 执行。

    自动复核的判定依据是产出那一轮与独立复算那一轮的比对，复核任务
    没跑完时不下结论 —— 这是设计，不是缺陷。
    """
    from packages.adapters.worker import Worker
    from packages.db.models import Job, Task
    from packages.shared.independent_review import ensure_review_task
    from packages.shared.scheduler import dispatch_and_place

    review = ensure_review_task(session, task_id)
    session.commit()
    assert review is not None, "未建出独立复核任务"

    dispatch_and_place(session, review.task_id, actor_id="service:scheduler")
    session.commit()

    job = session.execute(
        select(Job).where(Job.task_id == review.task_id)).scalars().one()
    Worker(worker_id="autonomy-review").run_job(session, job.job_id)
    session.commit()
    assert session.get(Task, review.task_id).status == "submitted"


# ---------- 成功路径 ----------

def test_autonomous_run_reaches_accepted_without_manual_push(client, session):
    """queued 任务被 worker 领取后，一路走到 accepted，无人手工推进。"""
    from packages.adapters.worker import Worker
    from packages.shared.reviews import auto_review_task

    _pid, task_id, _criterion = _setup_task(client, session)
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    assert _status(session, task_id) == "queued"

    result = Worker(worker_id="autonomy-test").run_job(session, job_id)
    session.commit()
    assert result.status == "completed", \
        "%s / %s" % (result.failure_reason, result.error)

    # 提交后任务自动到了 submitted —— 不是手工推进出来的
    assert _status(session, task_id) == "submitted"

    _run_review_leg(session, task_id)

    review = auto_review_task(session, task_id)
    session.commit()
    assert review is not None, "自动复核未产出结论"
    assert review["decision"] == "accepted", review
    assert review["failed_checks"] == []
    assert _status(session, task_id) == "accepted"


def test_autonomous_reviewer_is_independent_of_producer(client, session):
    """自动复核选的复核人不得是产出者本人，也不得与产出者构成上下级。"""
    from packages.db.models import Agent, Task
    from packages.shared.reviews import select_reviewer

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-IND")
    task = session.get(Task, task_id)
    reviewer_id = select_reviewer(session, task)
    assert reviewer_id is not None
    assert reviewer_id != COMM

    reviewer = session.get(Agent, reviewer_id)
    producer = session.get(Agent, COMM)
    assert reviewer.manager_agent_id != COMM
    assert producer.manager_agent_id != reviewer_id


def test_auto_review_records_review_and_test_results(client, session):
    """自动复核落库：Review 与 TestResult 都写，且复核人记名。"""
    from packages.adapters.worker import Worker
    from packages.db.models import Review, TestResult
    from packages.shared.reviews import auto_review_task

    _pid, task_id, criterion_id = _setup_task(client, session, key="AUTO-REC")
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    Worker(worker_id="autonomy-rec").run_job(session, job_id)
    session.commit()

    _run_review_leg(session, task_id)

    review = auto_review_task(session, task_id)
    session.commit()
    assert review is not None

    row = session.execute(
        select(Review).where(Review.review_id == review["review_id"])
    ).scalars().one()
    assert row.decision == "accepted"
    assert row.reviewer_agent_id == review["reviewer_id"]

    trs = session.execute(
        select(TestResult).where(TestResult.review_id == row.review_id)
    ).scalars().all()
    assert trs, "自动复核未登记验收项结果"
    assert trs[0].criterion_id == criterion_id
    assert trs[0].status == "passed"


def test_auto_review_skips_task_without_run_evidence(client, session):
    """没有运行记录的任务不被自动复核 —— 无据不判。"""
    from packages.shared.reviews import auto_review_task

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-NOEV")
    _queue(session, task_id)
    session.commit()

    assert auto_review_task(session, task_id) is None
    assert _status(session, task_id) == "queued"


# ---------- 失败路径 ----------

def test_failed_run_moves_task_to_rework_and_job_requeues(client, session):
    """运行失败 → 任务回到 rework，作业放回队列等待下一轮。"""
    from packages.adapters.worker import Worker
    from packages.db.models import Job

    bad = dict(SIM_PARAMS)
    bad["modulations"] = ["QPSK"]  # 未登记体制，工具进程真实非零退出
    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-FAIL", inputs=bad)
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    result = Worker(worker_id="autonomy-fail").run_job(session, job_id)
    session.commit()
    assert result.status == "failed", result.error
    assert _status(session, task_id) == "rework"

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    # 作业必须回到队列：留在 failed 就再没有下一次领取的机会，返工是死的。
    assert job.state == "pending"
    assert job.attempt == 1


def test_rework_task_is_promoted_and_rerun_completes(client, session):
    """返工任务被推回就绪态并重新入队，重跑后自动走到 accepted。"""
    from packages.adapters.worker import Worker
    from packages.db.models import Job, Task
    from packages.shared.autonomy import promote_rework_tasks
    from packages.shared.reviews import auto_review_task

    bad = dict(SIM_PARAMS)
    bad["modulations"] = ["QPSK"]
    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-REWORK", inputs=bad)
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    failed = Worker(worker_id="autonomy-rw-1").run_job(session, job_id)
    session.commit()
    assert failed.status == "failed"

    # 返工轮次：修正参数并把作业放回队列
    with session.begin():
        task = session.get(Task, task_id)
        task.inputs = [SIM_PARAMS]
        task.revision += 1
        job = session.execute(
            select(Job).where(Job.task_id == task_id)).scalars().one()
        job.state = "pending"
        job.max_attempts = max(int(job.max_attempts), int(job.attempt) + 1)
    session.commit()

    # 自主层把返工任务推回就绪态
    promoted = promote_rework_tasks(session)
    session.commit()
    assert task_id in promoted
    assert _status(session, task_id) == "ready"

    # 就绪 → 排队 → 领取 → 执行 → 提交 → 复核
    _queue(session, task_id)
    session.commit()

    retest = Worker(worker_id="autonomy-rw-2").run_job(session, job_id)
    session.commit()
    assert retest.status == "completed", retest.error
    assert _status(session, task_id) == "submitted"

    _run_review_leg(session, task_id)

    review = auto_review_task(session, task_id)
    session.commit()
    assert review is not None
    assert review["decision"] == "accepted"
    assert _status(session, task_id) == "accepted"


def test_rework_task_is_promoted_without_manual_job_reset(client, session):
    """返工链路不靠手工把作业改回 pending —— 自主层自己收尾。

    运行失败时作业被置为 failed，若不自动回队，返工任务就永远停在
    返工态：推不动、派不出、跑不了。
    """
    from packages.adapters.worker import Worker
    from packages.db.models import Job, Task
    from packages.shared.autonomy import promote_rework_tasks

    bad = dict(SIM_PARAMS)
    bad["modulations"] = ["QPSK"]
    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-REWORK2",
                                             inputs=bad)
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    failed = Worker(worker_id="autonomy-rw-a").run_job(session, job_id)
    session.commit()
    assert failed.status == "failed"
    assert _status(session, task_id) == "rework"

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    assert job.state == "pending", "作业未自动回队，返工链断了"

    # 自主层把返工任务推回就绪态，无需任何手工干预
    promoted = promote_rework_tasks(session)
    session.commit()
    assert task_id in promoted
    assert _status(session, task_id) == "ready"


def test_rework_reseeds_before_rerun(client, session):
    """返工时换一次种子 —— 同一 seed 重跑会逐位复现同样的失败。"""
    from packages.db.models import Task
    from packages.shared.autonomy import promote_rework_tasks

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-SEED")
    job_id = _make_job(session, task_id)
    task = session.get(Task, task_id)
    task.status = "rework"
    task.revision += 1
    session.commit()

    before = session.get(Task, task_id).inputs[0]["seed"]
    promote_rework_tasks(session)
    session.commit()
    after = session.get(Task, task_id).inputs[0]["seed"]
    assert after != before


# ---------- 回归：领取与执行不得重复租约 ----------

def test_run_loop_claims_and_executes_without_double_lease(client, session):
    """run_loop 走的是「领取 → 执行」两步，领取已持有租约。

    执行器不得再次领取 —— 重复领取必然撞上作业已处于 leased 的冲突，
    作业永远排不上队。
    """
    from packages.adapters.worker import Worker

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-LOOP")
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    results = Worker(worker_id="autonomy-loop").run_loop(session, max_jobs=3,
                                                        idle_sleep=0.01)
    session.commit()

    assert len(results) == 1, results
    assert results[0].job_id == job_id
    assert results[0].status == "completed", results[0].error
    assert _status(session, task_id) == "submitted"


def test_placed_job_carries_registered_tool_version(client, session):
    """落位建出的作业必须带登记工具版本。

    缺版本时运行记录无法指向登记版本（run.tool_version_id 是非空外键），
    领取阶段即以坏外键失败。
    """
    from packages.db.models import Job, Task
    from packages.shared.scheduler import dispatch_and_place

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-VER")
    session.commit()

    with session.begin():
        task = session.get(Task, task_id)
        task.status = "ready"
        task.owner_agent_id = None

    dispatch_and_place(session, task_id, actor_id="service:scheduler")
    session.commit()

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    assert job.required_tool_id == "tool_comm_sim"
    assert job.required_tool_version == "1.0.0"


# ---------- 幂等性 ----------

def test_autonomy_advance_is_idempotent(client, session):
    """重复推进不产生额外迁移，也不打断主流程。"""
    from packages.shared.autonomy import advance_on_submit, advance_to_running

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-IDEM")
    _queue(session, task_id)
    session.commit()

    assert advance_to_running(session, task_id) == "running"
    session.commit()
    # 已在 running，重复推进保持原状
    assert advance_to_running(session, task_id) == "running"
    assert advance_on_submit(session, task_id, "completed") == "submitted"
    session.commit()
    # 已在 submitted，重复提交推进保持原状
    assert advance_on_submit(session, task_id, "completed") == "submitted"
    assert _status(session, task_id) == "submitted"


def test_autonomy_does_not_push_draft_task(client, session):
    """未落位的 draft 任务不被自动推上执行台 —— 不越权替人派发。"""
    from packages.shared.autonomy import advance_to_running

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-DRAFT")
    session.commit()
    assert _status(session, task_id) == "draft"

    assert advance_to_running(session, task_id) == "draft"
    assert _status(session, task_id) == "draft"


# ---------- 返工上限不得被自动派发架空 ----------

def test_rework_limit_blocks_task_and_is_not_auto_dispatched(client, session):
    """返工轮次用尽后，任务停下且不再被自动派发复活。

    这是实测踩到的坑：派发层复用原作业时把 state 从 cancelled 拉回
    pending、又把 max_attempts 抬高，返工上限因此形同虚设 —— 脏任务
    的 attempt 一路涨到二百多轮，永远领得到、永远跑不完，且排在别的
    项目的正常作业前面把 worker 饿死。
    """
    from packages.adapters.worker import Worker
    from packages.db.models import Job, Task
    from packages.shared.autonomy import (
        REWORK_LIMIT_MARKER,
        REWORK_ROUND_LIMIT,
        requeue_job,
    )
    from packages.shared.scheduler import pending_task_ids

    bad = dict(SIM_PARAMS)
    bad["modulations"] = ["QPSK"]
    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-LIMIT",
                                             inputs=bad)
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    # 真跑一次失败：任务进 rework，作业被自动放回队列。
    failed = Worker(worker_id="autonomy-limit-1").run_job(session, job_id)
    session.commit()
    assert failed.status == "failed"
    assert _status(session, task_id) == "rework"

    # 把 attempt 顶到上限，模拟返工轮次用尽。
    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    job.attempt = REWORK_ROUND_LIMIT
    job.max_attempts = REWORK_ROUND_LIMIT
    session.flush()
    assert requeue_job(session, task_id, reason="参数错") is False
    session.commit()

    task = session.get(Task, task_id)
    assert task.status == "blocked"
    assert REWORK_LIMIT_MARKER in (task.block_reason or "")
    assert job.state == "cancelled", "超限后作业必须保持取消态"

    # 自动派发不得再把它捡起来。
    assert task_id not in pending_task_ids(session)


def test_dispatch_does_not_revive_cancelled_job(client, session):
    """派发落位不得复活已取消的作业。"""
    from packages.db.models import Job, Task
    from packages.shared.errors import ApiError
    from packages.shared.scheduler import dispatch_and_place

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-REVIVE")
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    job.state = "cancelled"
    # 任务退回 ready：派发落位接受 ready/blocked/draft 三态。
    task = session.get(Task, task_id)
    task.status = "ready"
    task.revision += 1
    session.commit()

    with pytest.raises(ApiError) as exc:
        dispatch_and_place(session, task_id, actor_id="service:scheduler")
    assert "已取消" in str(exc.value)

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    assert job.state == "cancelled", "作业不得被复活"
    assert _status(session, task_id) != "queued"


def test_manual_dispatch_keeps_attempt_above_history(client, session):
    """人工改派不得把 attempt 压回历史运行记录之下。

    运行记录以 (task_id, attempt) 唯一。改派把 attempt 归零后，下一次
    领取建出的运行记录会与历史撞唯一约束 —— 作业领得到，却交不了结果。
    这是实测踩到的坑：改派后任务一直停在 running，worker 日志报唯一
    约束冲突。
    """
    from packages.db.models import Job, Run
    from packages.db.models import Task
    from packages.shared.core import new_id, now

    _pid, task_id, _criterion = _setup_task(client, session, key="AUTO-ATT")
    _queue(session, task_id)
    job_id = _make_job(session, task_id)
    session.commit()

    # 造出三轮历史运行记录：attempt 1、2、3。
    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    for attempt in (1, 2, 3):
        session.add(Run(
            run_id=new_id("run_"), task_id=task_id, job_id=job_id,
            attempt=attempt, tool_id="tool_comm_sim", tool_version="1.0.0",
            tool_version_id="tv_comm_sim", runtime_digest="sha256:x",
            rng_algorithm="PCG64", seed=1, input_digests=[], exit_code=1,
            failure_reason="nonzero_exit", retryable=True, output_refs=[],
            validation_results=[], duration_ms=1, started_at=now(),
            finished_at=now(), created_at=now()))
    job.attempt = 3
    job.state = "cancelled"
    job.max_attempts = 3
    session.flush()

    # 人工改派。
    resp = client.post("/api/v1/tasks/%s/dispatch" % task_id, headers=as_(PM),
                        json={"agent_id": COMM, "expected_revision":
                              session.get(Task, task_id).revision,
                              "reason": "解阻重跑"})
    assert resp.status_code == 200, resp.text
    session.expire_all()

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().one()
    assert job.state == "pending"
    assert job.attempt >= 3, "attempt 必须高于历史运行记录的最大 attempt"
    assert job.max_attempts > job.attempt, "上限必须够再领一次"
