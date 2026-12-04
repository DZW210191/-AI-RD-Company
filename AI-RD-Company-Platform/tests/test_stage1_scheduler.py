# -*- coding: utf-8 -*-
"""阶段1：调度器。

覆盖：硬过滤、软打分、独立性约束（产出者不得自签、上下级回避）、
依赖未满足阻塞、人工改派、重复派发防护。
"""
from __future__ import annotations

from tests.conftest import CEO, COMM, PM, REVIEWER, as_, code_of, make_project, make_task

from packages.shared.scheduler import (
    Candidate,
    DispatchTask,
    hard_filter,
    independence_violation,
    soft_score,
)


def _cand(agent_id: str, role: str = "role_comm", **kw) -> Candidate:
    base = dict(capabilities=["cap_comm"], tools=["tool_comm_sim"],
                max_data_level="internal", availability="available",
                max_concurrency=2, current_load=0, wait_time=0.0,
                success_rate=1.0, manager_id=None, project_ids=[],
                model_profile_id="mp_1")
    base.update(kw)
    return Candidate(agent_id=agent_id, role=role, **base)


def test_hard_filter_rejects_missing_capability():
    task = DispatchTask(task_id="t_1", project_id="p_1",
                         required_capabilities=["cap_comm"])
    passed, rejected = hard_filter(task, [_cand("a1", capabilities=["cap_other"])])
    assert passed == []
    assert len(rejected) == 1


def test_hard_filter_rejects_missing_tool():
    task = DispatchTask(task_id="t_1", project_id="p_1",
                         required_tools=["tool_comm_sim"])
    passed, rejected = hard_filter(task, [_cand("a1", tools=["tool_other"])])
    assert passed == []
    assert len(rejected) == 1


def test_hard_filter_rejects_insufficient_data_level():
    """任务要求 confidential 级别时，能力仅 public 的候选被排除。"""
    task = DispatchTask(task_id="t_1", project_id="p_1",
                         required_data_level="confidential")
    passed, rejected = hard_filter(task, [_cand("a1", max_data_level="public")])
    assert passed == []
    assert len(rejected) == 1


def test_hard_filter_rejects_unavailable_agent():
    task = DispatchTask(task_id="t_1", project_id="p_1")
    passed, rejected = hard_filter(task, [_cand("a1", availability="pending")])
    assert passed == []
    assert len(rejected) == 1


def test_hard_filter_rejects_other_project():
    """跨项目不可见：候选未被授予该项目则排除。"""
    task = DispatchTask(task_id="t_1", project_id="p_1")
    passed, rejected = hard_filter(task, [_cand("a1", project_ids=["p_other"])])
    assert passed == []
    assert len(rejected) == 1


def test_soft_score_prefers_lower_load():
    """同能力下，负载低者得分高。"""
    task = DispatchTask(task_id="t_1", project_id="p_1")
    scored = soft_score(task, [_cand("a_busy", current_load=2),
                               _cand("a_idle", current_load=0)])
    assert scored[0][0].agent_id == "a_idle"


def test_soft_score_ties_break_by_agent_id():
    """同分按 agent_id 字典序，保证结果可复现。"""
    task = DispatchTask(task_id="t_1", project_id="p_1")
    scored = soft_score(task, [_cand("b_agent"), _cand("a_agent")])
    assert scored[0][0].agent_id == "a_agent"


def test_independence_producer_cannot_self_review():
    task = DispatchTask(task_id="t_1", project_id="p_1", review_only=True,
                         producer_agent_id="agent:comm")
    assert independence_violation(task, _cand("agent:comm")) == "产出者不得自签"


def test_independence_manager_must_avoid_subordinate():
    """上下级回避：直属上级不得复核下级产物。"""
    task = DispatchTask(task_id="t_1", project_id="p_1", review_only=True,
                         producer_agent_id="agent:comm")
    cand = _cand("agent:pm", manager_id="agent:comm")
    assert independence_violation(task, cand) == "上下级回避"


def test_independence_not_applied_to_normal_task():
    """非复核任务不做独立性检查。"""
    task = DispatchTask(task_id="t_1", project_id="p_1",
                         producer_agent_id="agent:comm")
    assert independence_violation(task, _cand("agent:comm")) is None


def test_hard_filter_applies_independence_only_for_review():
    task = DispatchTask(task_id="t_1", project_id="p_1", review_only=True,
                         producer_agent_id="agent:comm")
    passed, rejected = hard_filter(task, [_cand("agent:comm"),
                                          _cand("agent:reviewer",
                                                can_review=True)])
    assert [c.agent_id for c in passed] == ["agent:reviewer"]
    assert len(rejected) == 1


def test_hard_filter_rejects_review_candidate_without_review_authority():
    """复核任务只派给有复核资格的岗位。

    复核任务的执行人就是复核人 —— 岗位没有复核资格，他做出来的复算
    签不了字，签不了字的复算等于没做。
    """
    task = DispatchTask(task_id="t_1", project_id="p_1", review_only=True,
                         producer_agent_id="agent:comm")
    passed, rejected = hard_filter(task, [_cand("agent:qa_test",
                                                can_review=False)])
    assert passed == []
    assert len(rejected) == 1


def test_dispatch_rejects_self_review_assignment(client):
    """人工改派：复核任务不得派给产出者本人。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-REV", review_only=True,
                  producer_agent_id=COMM)
    resp = client.post("/api/v1/tasks/%s/dispatch" % t["task_id"],
                       headers=as_(PM),
                       json={"agent_id": COMM, "expected_revision": t["revision"],
                             "reason": "试图自签"})
    assert resp.status_code == 409
    assert code_of(resp) == "DISPATCH_REJECTED"


def test_dispatch_rejects_manager_of_producer(client):
    """人工改派：产出者的直属上级不得复核。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-REV", review_only=True,
                  producer_agent_id=COMM)
    resp = client.post("/api/v1/tasks/%s/dispatch" % t["task_id"],
                       headers=as_(PM),
                       json={"agent_id": PM, "expected_revision": t["revision"],
                             "reason": "试图复核下级"})
    assert resp.status_code == 409
    assert code_of(resp) == "DISPATCH_REJECTED"


def test_dispatch_to_independent_reviewer_succeeds(client):
    """人工改派：独立复核人可被指派，任务进入 queued。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-REV", review_only=True,
                  producer_agent_id=COMM)
    resp = client.post("/api/v1/tasks/%s/dispatch" % t["task_id"],
                       headers=as_(PM),
                       json={"agent_id": REVIEWER, "expected_revision": t["revision"],
                             "reason": "指派独立复核人"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["owner_id"] == REVIEWER
    after = client.get("/api/v1/tasks/%s" % t["task_id"], headers=as_(PM))
    assert after.json()["status"] == "queued"


def test_dispatch_requires_revision(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-D")
    resp = client.post("/api/v1/tasks/%s/dispatch" % t["task_id"],
                       headers=as_(PM),
                       json={"agent_id": COMM, "reason": "缺版本号"})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_dispatch_revision_conflict(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-D")
    resp = client.post("/api/v1/tasks/%s/dispatch" % t["task_id"],
                       headers=as_(PM),
                       json={"agent_id": COMM, "expected_revision": 99,
                             "reason": "陈旧写入"})
    assert resp.status_code == 409
    assert code_of(resp) == "REVISION_CONFLICT"


def test_dispatch_requires_reason(client):
    """改派必须提供理由，理由入审计。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-D")
    resp = client.post("/api/v1/tasks/%s/dispatch" % t["task_id"],
                       headers=as_(PM),
                       json={"agent_id": COMM, "expected_revision": t["revision"]})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_dispatch_unknown_agent_rejected(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-D")
    resp = client.post("/api/v1/tasks/%s/dispatch" % t["task_id"],
                       headers=as_(PM),
                       json={"agent_id": "agent:ghost",
                             "expected_revision": t["revision"], "reason": "x"})
    assert resp.status_code == 409
    assert code_of(resp) == "NO_CAPABLE_AGENT"


def test_dependency_not_met_blocks_dispatch(client):
    """前置任务未 accepted 时不得派发。"""
    from packages.shared.scheduler import dispatch_and_place
    from packages.db.session import get_session_factory
    from packages.shared.errors import ApiError

    pid = make_project(client)
    a = make_task(client, pid, key="T-A")
    b = make_task(client, pid, key="T-B", depends_on=[a["task_id"]])

    with get_session_factory()() as s:
        try:
            dispatch_and_place(s, b["task_id"], actor_id=PM)
            raised = None
        except ApiError as exc:
            raised = exc
        s.rollback()
    assert raised is not None
    assert raised.code == "DEPENDENCY_NOT_MET"


def test_scheduler_queue_lists_ready_tasks(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-Q")
    client.post("/api/v1/tasks/%s/transitions" % t["task_id"], headers=as_(PM),
                json={"to_status": "ready", "expected_revision": t["revision"]})

    resp = client.post("/api/v1/scheduler/queue", headers=as_(PM),
                       json={"project_id": pid})
    assert resp.status_code == 200, resp.text
    keys = [i["key"] for i in resp.json()["items"]]
    assert "T-Q" in keys
    assert "load" in resp.json()


def test_agent_profile_returns_capabilities(client):
    resp = client.get("/api/v1/agents/%s/profile" % COMM, headers=as_(PM))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["agent_id"] == COMM
    assert "capabilities" in data
    assert data["max_data_level"] in ("public", "internal", "confidential",
                                      "restricted")
