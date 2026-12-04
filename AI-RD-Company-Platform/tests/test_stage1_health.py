# -*- coding: utf-8 -*-
"""健康检查与主体解析。"""
from __future__ import annotations

from tests.conftest import CEO, as_, code_of


def test_healthz(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_readyz(client):
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json()["checks"]["database"]["status"] == "ok"


def test_contract_health(client):
    resp = client.get("/healthz/contract")
    assert resp.status_code == 200
    data = resp.json()
    assert data["endpoints"] == 84
    assert data["events"] == 50
    assert data["errors"] == 35


def test_missing_actor_header_rejected(client):
    resp = client.get("/api/v1/projects")
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_unknown_actor_keeps_type_base_perms_only(client):
    """未知主体一律不授予任何权限位。

    身份前缀不是身份证明：`auditor:unknown` 只说明这个标识声称是审计
    身份，不证明它是谁。不在册的审计身份拿不到跨项目只读导出权。
    """
    resp = client.get("/api/v1/projects", headers=as_("auditor:unknown"))
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_known_auditor_has_no_project_membership(client):
    """在册的审计身份保留审计权限位，但不具备项目成员可见性。"""
    resp = client.get("/api/v1/projects", headers=as_("auditor:trace"))
    assert resp.status_code == 200
    assert resp.json()["items"] == []


def test_unknown_service_identity_rejected(client):
    """未知服务身份不能领作业 —— 那等于任何人都能伪造工具执行结果。"""
    resp = client.post("/api/v1/jobs/reclaim", headers=as_("service:ghost"),
                       json={})
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_unknown_owner_id_rejected_not_500(client):
    """写不在册的主体标识是 403，不是外键违约的 500。"""
    from tests.conftest import PM, make_project, make_requirement

    pid = make_project(client)
    rv = make_requirement(client, pid)
    resp = client.post("/api/v1/projects/%s/tasks" % pid, headers=as_(PM), json={
        "key": "T-GHOST",
        "title": "指派给不存在的主体",
        "requirement_version_id": rv["requirement_version_id"],
        "owner_id": "agent:ghost",
    })
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_service_identity_is_not_member(client):
    """服务身份只有 service 权限位，不具备成员权限。"""
    resp = client.get("/api/v1/projects", headers=as_("service:scheduler"))
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_bad_actor_namespace_rejected(client):
    resp = client.get("/api/v1/projects", headers=as_("ceo"))
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"
