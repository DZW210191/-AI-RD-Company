# -*- coding: utf-8 -*-
"""阶段1：作业租约与运行结果层。

覆盖：租约领取、租约代次单调递增、代次失配提交被拒、超时回收回队、
重复提交被拒、工具版本未登记、取消作业。
"""
from __future__ import annotations

import datetime

from tests.conftest import CEO, SERVICE, as_, code_of, make_project, make_task


def _mk_job(client, task_id: str, tool_id: str = "tool_comm_sim",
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


def _expire_lease(client, job_id: str) -> None:
    """把当前未作废的租约到期时间推到过去。"""
    from packages.db.models import JobLease
    from packages.db.session import get_session_factory
    from packages.shared.core import now

    with get_session_factory()() as s:
        lease = s.query(JobLease).filter(
            JobLease.job_id == job_id, JobLease.released.is_(False)).one()
        lease.expires_at = now() - datetime.timedelta(seconds=5)
        s.commit()


def test_lease_grants_token_and_generation(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])

    resp = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                       json={"worker_id": "w1", "lease_seconds": 60})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["lease_generation"] == 1
    assert data["attempt"] == 1
    assert data["lease_token"]


def test_lease_rejected_while_already_leased(client):
    """作业处于 leased 时不得再次领取，避免两个执行器并行跑同一作业。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])

    r1 = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                     json={"worker_id": "w1", "lease_seconds": 60})
    assert r1.status_code == 200, r1.text
    assert r1.json()["lease_generation"] == 1

    r2 = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                     json={"worker_id": "w2", "lease_seconds": 60})
    assert r2.status_code == 409
    assert code_of(r2) == "CONFLICT"


def test_reclaim_then_requeue_allows_new_lease(client):
    """超时回收后作业回队，可再次领取，attempt 与代次同时递增。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])

    first = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                        json={"worker_id": "w1", "lease_seconds": 60}).json()

    _expire_lease(client, job_id)
    rec = client.post("/api/v1/jobs/reclaim", headers=as_(SERVICE), json={})
    assert rec.status_code == 200, rec.text
    assert job_id in rec.json()["reclaimed"]

    again = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                        json={"worker_id": "w2", "lease_seconds": 60})
    assert again.status_code == 200, again.text
    assert again.json()["lease_generation"] == 2
    assert again.json()["attempt"] == 2
    assert again.json()["lease_token"] != first["lease_token"]


def test_stale_generation_submit_rejected(client):
    """旧执行器的提交因代次失配被拒，且不覆盖新结果。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])

    old = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                      json={"worker_id": "w1", "lease_seconds": 60}).json()
    _expire_lease(client, job_id)
    client.post("/api/v1/jobs/reclaim", headers=as_(SERVICE), json={})
    client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                json={"worker_id": "w2", "lease_seconds": 60})

    resp = client.post("/api/v1/runs", headers=as_(SERVICE), json={
        "task_id": t["task_id"], "lease_token": old["lease_token"],
        "tool_version": "1.0.0", "input_digests": [], "exit_code": 0,
        "output_refs": [], "logs_ref": "logs/x", "validation_results": [],
    })
    assert resp.status_code == 409
    assert code_of(resp) == "CONFLICT"
    assert "代次" in resp.json()["message"]


def test_duplicate_submit_rejected(client):
    """同一次 attempt 的结果只能提交一次。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])
    lease = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                        json={"worker_id": "w1", "lease_seconds": 60}).json()

    payload = {"task_id": t["task_id"], "lease_token": lease["lease_token"],
               "tool_version": "1.0.0", "input_digests": [], "exit_code": 0,
               "output_refs": [], "logs_ref": "logs/x", "validation_results": []}
    r1 = client.post("/api/v1/runs", headers=as_(SERVICE), json=payload)
    assert r1.status_code == 200, r1.text
    assert r1.json()["status"] == "completed"

    r2 = client.post("/api/v1/runs", headers=as_(SERVICE), json=payload)
    assert r2.status_code == 409
    assert code_of(r2) == "CONFLICT"


def test_unregistered_tool_version_rejected(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"], tool_version="9.9.9")
    lease = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                        json={"worker_id": "w1", "lease_seconds": 60}).json()
    resp = client.post("/api/v1/runs", headers=as_(SERVICE), json={
        "task_id": t["task_id"], "lease_token": lease["lease_token"],
        "tool_version": "9.9.9", "input_digests": [], "exit_code": 0,
        "output_refs": [], "logs_ref": "logs/x", "validation_results": [],
    })
    assert resp.status_code == 409
    assert code_of(resp) == "TOOL_VERSION_STALE"


def test_expired_lease_reclaim_marks_run_timeout(client):
    """超时租约回收：未完成的运行标记为 lease_timeout 并可重试。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])

    client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                json={"worker_id": "w1", "lease_seconds": 60})

    _expire_lease(client, job_id)

    resp = client.post("/api/v1/jobs/reclaim", headers=as_(SERVICE), json={})
    assert resp.status_code == 200, resp.text
    assert job_id in resp.json()["reclaimed"]

    r = client.get("/api/v1/tasks/%s/runs" % t["task_id"], headers=as_(CEO))
    assert r.status_code == 200
    runs = r.json()["items"]
    assert any(x["failure_reason"] == "lease_timeout" for x in runs)
    assert any(x["retryable"] is True for x in runs)


def test_cancel_job_invalidates_lease(client):
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])
    lease = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(SERVICE),
                        json={"worker_id": "w1", "lease_seconds": 60}).json()

    resp = client.post("/api/v1/jobs/%s/cancel" % job_id, headers=as_(CEO),
                       json={"reason": "人工取消"})
    assert resp.status_code == 200, resp.text

    r = client.post("/api/v1/runs", headers=as_(SERVICE), json={
        "task_id": t["task_id"], "lease_token": lease["lease_token"],
        "tool_version": "1.0.0", "input_digests": [], "exit_code": 0,
        "output_refs": [], "logs_ref": "logs/x", "validation_results": [],
    })
    assert r.status_code == 409
    assert code_of(r) == "CONFLICT"


def test_lease_requires_service_identity(client):
    """领取作业仅限服务身份。"""
    pid = make_project(client)
    t = make_task(client, pid, key="T-JOB")
    job_id = _mk_job(client, t["task_id"])
    resp = client.post("/api/v1/jobs/%s/lease" % job_id, headers=as_(CEO),
                       json={"worker_id": "w1"})
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"
