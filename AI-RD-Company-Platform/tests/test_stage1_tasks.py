# -*- coding: utf-8 -*-
"""阶段1：任务生命周期 —— 乐观并发、依赖环、状态机、幂等键。"""
from __future__ import annotations

from tests.conftest import (
    CEO, COMM, PM, REVIEWER, as_, code_of, make_project, make_requirement,
    make_task,
)


def test_task_create_and_read(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-A")
    resp = client.get("/api/v1/tasks/%s" % t["task_id"], headers=as_(PM))
    assert resp.status_code == 200
    data = resp.json()
    assert data["key"] == "T-A"
    assert data["status"] == "draft"
    assert data["revision"] == 1


def test_duplicate_task_key_conflicts(client):
    pid = make_project(client)
    make_task(client, pid, key="T-A")
    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM),
                       json={"key": "T-A", "title": "重复键"})
    assert resp.status_code == 409
    assert code_of(resp) == "CONFLICT"


def test_optimistic_concurrency_revision_conflict(client):
    """乐观并发：expected_revision 不符时拒绝写入。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-B")
    resp = client.patch("/api/v1/tasks/%s" % t["task_id"], headers=as_(PM),
                        json={"expected_revision": 99, "title": "陈旧写入"})
    assert resp.status_code == 409
    assert code_of(resp) == "REVISION_CONFLICT"
    assert resp.json()["details"]["current_revision"] == 1


def test_patch_with_correct_revision_succeeds(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-B")
    resp = client.patch("/api/v1/tasks/%s" % t["task_id"], headers=as_(PM),
                        json={"expected_revision": 1, "title": "新标题"})
    assert resp.status_code == 200
    assert resp.json()["revision"] == 2


def test_transition_revision_mismatch_rejected(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-C")
    resp = client.post("/api/v1/tasks/%s/transitions" % t["task_id"], headers=as_(PM),
                       json={"to_status": "ready", "expected_revision": 42})
    assert resp.status_code == 409
    assert code_of(resp) == "REVISION_CONFLICT"


def test_illegal_transition_rejected(client):
    """draft → accepted 不是合法迁移。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-C")
    resp = client.post("/api/v1/tasks/%s/transitions" % t["task_id"], headers=as_(CEO),
                       json={"to_status": "accepted", "expected_revision": 1})
    assert resp.status_code == 409
    assert code_of(resp) == "CONFLICT"


def test_dependency_chain_allowed_and_recorded(client):
    """depends_on 指向前置任务，形成合法的串行链。"""
    pid = make_project(client)
    a = make_task(client, pid, key="T-A")
    b = make_task(client, pid, key="T-B", depends_on=[a["task_id"]])
    resp = client.get("/api/v1/tasks/%s/dependencies" % b["task_id"],
                      headers=as_(PM))
    assert resp.status_code == 200
    preds = resp.json()["predecessors"]
    assert any(d.get("depends_on_task_id") == a["task_id"] for d in preds)


def test_dependency_cycle_rejected(client):
    """写入时若已有边构成环，拒绝并返回 422 DEPENDENCY_CYCLE。

    任务标识由服务端生成，经 API 无法自造环；此路径覆盖的是
    库中已存在成环边（例如外部写入）时的守卫行为。
    """
    from packages.db.models import TaskDependency
    from packages.shared.core import new_id, now
    from packages.db.session import get_session_factory

    pid = make_project(client)
    a = make_task(client, pid, key="T-A")
    b = make_task(client, pid, key="T-B", depends_on=[a["task_id"]])

    # 手工插入一条反向边，使 A -> B -> A 成环
    with get_session_factory()() as s:
        s.add(TaskDependency(dependency_id=new_id("dep_"), task_id=a["task_id"],
                             depends_on_task_id=b["task_id"],
                             kind="finish_to_start", created_at=now()))
        s.commit()

    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM),
                       json={"key": "T-C", "title": "触发环检测",
                             "depends_on": [a["task_id"]],
                             "requirement_version_id": a["requirement_version_id"]})
    assert resp.status_code == 422
    assert code_of(resp) == "DEPENDENCY_CYCLE"


def test_missing_requirement_version_rejected(client):
    """13 文档规定 task.requirement_version_id 非空，缺失时 422 而非 500。"""
    pid = make_project(client)
    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM),
                       json={"key": "T-NO-RV", "title": "缺需求版本"})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_task_history_is_ordered_and_append_only(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-D")
    tid = t["task_id"]
    r1 = client.post("/api/v1/tasks/%s/transitions" % tid, headers=as_(PM),
                     json={"to_status": "ready", "expected_revision": 1})
    assert r1.status_code == 200
    r2 = client.post("/api/v1/tasks/%s/transitions" % tid, headers=as_(PM),
                     json={"to_status": "queued", "expected_revision": 2})
    assert r2.status_code == 200

    resp = client.get("/api/v1/tasks/%s/history" % tid, headers=as_(PM))
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) >= 3
    # 历史按事件序号升序返回，只追加不修改
    times = [i["occurred_at"] for i in items]
    assert times == sorted(times)
    revs = [i["revision"] for i in items if i.get("revision") is not None]
    assert revs == sorted(revs)
    types = {i["to_status"] for i in items if i.get("to_status")}
    assert {"ready", "queued"} <= types


def test_meeting_action_item_idempotency_key(client):
    """同一幂等键重复确认只派发一次；同键用于另一行动项则拒绝。"""
    from packages.db.models import ActionItem
    from packages.shared.core import new_id, now
    from packages.db.session import get_session_factory

    pid = make_project(client)
    make_requirement(client, pid, PM, marker="MTG")
    resp = client.post("/api/v1/meetings", headers=as_(PM), json={
        "project_id": pid, "title": "周会", "participants": [PM, COMM],
        "agenda": [{"topic": "进度"}],
    })
    assert resp.status_code == 200, resp.text
    mid = resp.json()["meeting_id"]

    with get_session_factory()() as s:
        a1 = new_id("ai_")
        a2 = new_id("ai_")
        s.add(ActionItem(action_item_id=a1, meeting_id=mid, description="动作一",
                         owner_agent_id=COMM, status="open", created_at=now()))
        s.add(ActionItem(action_item_id=a2, meeting_id=mid, description="动作二",
                         owner_agent_id=COMM, status="open", created_at=now()))
        s.commit()

    payload = {"idempotency_key": "k-1",
               "task_spec": {"key": "T-AI-1", "title": "行动项派发的任务"}}
    r1 = client.post("/api/v1/meetings/%s/action-items/%s/confirm" % (mid, a1),
                     headers=as_(PM), json=payload)
    assert r1.status_code == 200, r1.text
    assert r1.json()["status"] == "confirmed"
    task_id = r1.json()["task_id"]

    # 重复确认同一行动项：幂等命中，返回同一任务
    r2 = client.post("/api/v1/meetings/%s/action-items/%s/confirm" % (mid, a1),
                     headers=as_(PM), json=payload)
    assert r2.status_code == 200
    assert r2.json()["task_id"] == task_id

    # 同一幂等键用于另一行动项：拒绝
    r3 = client.post("/api/v1/meetings/%s/action-items/%s/confirm" % (mid, a2),
                     headers=as_(PM), json=payload)
    assert r3.status_code == 422
    assert code_of(r3) == "IDEMPOTENCY_KEY_REUSED"
