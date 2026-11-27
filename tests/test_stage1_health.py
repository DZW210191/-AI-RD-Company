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
    assert data["endpoints"] == 81
    assert data["events"] == 49
    assert data["errors"] == 35


def test_missing_actor_header_rejected(client):
    resp = client.get("/api/v1/projects")
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_unknown_actor_keeps_type_base_perms_only(client):
    """无对应主体记录的审计身份保留类型基础权限，但无项目成员可见性。"""
    resp = client.get("/api/v1/projects", headers=as_("auditor:unknown"))
    assert resp.status_code == 200
    assert resp.json()["items"] == []


def test_service_identity_is_not_member(client):
    """服务身份只有 service 权限位，不具备成员权限。"""
    resp = client.get("/api/v1/projects", headers=as_("service:scheduler"))
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_bad_actor_namespace_rejected(client):
    resp = client.get("/api/v1/projects", headers=as_("ceo"))
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"
