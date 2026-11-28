# -*- coding: utf-8 -*-
"""阶段1：记忆条目。

覆盖：写入三门槛（来源可核验、可见范围合法、敏感性已分级）、召回过滤与打分、
人工纠正的 supersedes 链、撤回、跨主体访问拒绝。
"""
from __future__ import annotations

from tests.conftest import (
    CEO, COMM, PM, REVIEWER, as_, code_of, make_project,
)


def _write(client, agent_id: str, actor: str, **over):
    payload = {"kind": "fact", "content_ref": "链路仿真收敛门限 0.01",
               "source_refs": [{"ref": "run_abc", "type": "run"}],
               "scope": "L2", "sensitivity": "internal",
               "access_level": "team"}
    payload.update(over)
    return client.post("/api/v1/agents/%s/memory" % agent_id, headers=as_(actor),
                       json=payload)


def test_memory_write_succeeds(client):
    resp = _write(client, COMM, COMM)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "active"
    assert data["revision"] == 1
    assert data["entry_id"]


def test_memory_write_without_source_rejected(client):
    """门槛一：记忆不作为事实来源，必须携带可核验来源。"""
    resp = _write(client, COMM, COMM, source_refs=[])
    assert resp.status_code == 422
    assert code_of(resp) == "MEMORY_SOURCE_REQUIRED"


def test_memory_write_scope_denied(client):
    """门槛：L1 只允许 private 可见级别。"""
    resp = _write(client, COMM, COMM, scope="L1", access_level="team")
    assert resp.status_code == 403
    assert code_of(resp) == "MEMORY_SCOPE_DENIED"


def test_memory_write_unknown_kind_rejected(client):
    resp = _write(client, COMM, COMM, kind="gossip")
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_memory_write_unknown_sensitivity_rejected(client):
    """门槛三：敏感性必须落在四级之内。"""
    resp = _write(client, COMM, COMM, sensitivity="topsecret")
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_memory_write_empty_content_rejected(client):
    resp = _write(client, COMM, COMM, content_ref="  ")
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_memory_search_filters_by_kind(client):
    _write(client, COMM, COMM, kind="fact")
    _write(client, COMM, COMM, kind="procedure",
           content_ref="复算流程：先归一化再求 BER")
    resp = client.get("/api/v1/agents/%s/memory/search" % COMM,
                      headers=as_(COMM), params={"q": "BER", "kind": "procedure"})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["kind"] == "procedure"


def test_memory_search_requires_query(client):
    resp = client.get("/api/v1/agents/%s/memory/search" % COMM,
                      headers=as_(COMM), params={"q": ""})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_memory_search_scores_hits(client):
    _write(client, COMM, COMM, content_ref="BER 门限 0.01 收敛")
    resp = client.get("/api/v1/agents/%s/memory/search" % COMM,
                      headers=as_(COMM), params={"q": "BER 门限"})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert items
    assert items[0]["score"] > 0


def test_memory_detail_lists_sources(client):
    resp = _write(client, COMM, COMM)
    entry_id = resp.json()["entry_id"]
    d = client.get("/api/v1/memory/%s" % entry_id, headers=as_(COMM))
    assert d.status_code == 200, d.text
    assert d.json()["source_refs"]
    assert d.json()["source_refs"][0]["ref"] == "run_abc"


def test_memory_correct_creates_supersede_chain(client):
    """人工纠正：原条目转 superseded，新条目 supersedes 指向原条目。"""
    entry_id = _write(client, COMM, COMM).json()["entry_id"]
    resp = client.post("/api/v1/memory/%s/correct" % entry_id, headers=as_(COMM),
                       json={"content_ref": "链路仿真收敛门限 0.005",
                             "source_refs": [{"ref": "run_xyz", "type": "human"}],
                             "reason": "复算后修正"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["superseded_entry_id"] == entry_id
    assert data["revision"] == 2

    old = client.get("/api/v1/memory/%s" % entry_id, headers=as_(COMM)).json()
    assert old["status"] == "superseded"
    assert old["superseded_by"] == data["entry_id"]


def test_memory_correct_requires_source(client):
    entry_id = _write(client, COMM, COMM).json()["entry_id"]
    resp = client.post("/api/v1/memory/%s/correct" % entry_id, headers=as_(COMM),
                       json={"content_ref": "x", "source_refs": [], "reason": "r"})
    assert resp.status_code == 422
    assert code_of(resp) == "MEMORY_SOURCE_REQUIRED"


def test_memory_correct_requires_reason(client):
    entry_id = _write(client, COMM, COMM).json()["entry_id"]
    resp = client.post("/api/v1/memory/%s/correct" % entry_id, headers=as_(COMM),
                       json={"content_ref": "x",
                             "source_refs": [{"ref": "run_x", "type": "human"}],
                             "reason": ""})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_memory_retract_marks_inactive(client):
    entry_id = _write(client, COMM, COMM).json()["entry_id"]
    resp = client.post("/api/v1/memory/%s/retract" % entry_id, headers=as_(COMM),
                       json={"reason": "结论被推翻"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "retracted"

    # 撤回后不再出现在默认召回里
    s = client.get("/api/v1/agents/%s/memory/search" % COMM, headers=as_(COMM),
                   params={"q": "门限"})
    assert all(i["entry_id"] != entry_id for i in s.json()["items"])


def test_memory_retract_requires_reason(client):
    entry_id = _write(client, COMM, COMM).json()["entry_id"]
    resp = client.post("/api/v1/memory/%s/retract" % entry_id, headers=as_(COMM),
                       json={"reason": ""})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_memory_cross_agent_access_denied(client):
    """跨主体访问他人记忆须为本人或上级，否则拒绝。"""
    _write(client, COMM, COMM)
    resp = client.get("/api/v1/agents/%s/memory" % COMM, headers=as_(REVIEWER))
    assert resp.status_code == 403
    assert code_of(resp) == "PERMISSION_DENIED"


def test_memory_supervisor_can_read(client):
    """上级可读下级记忆。agent:comm 的上级是 agent:pm。"""
    _write(client, COMM, COMM)
    resp = client.get("/api/v1/agents/%s/memory" % COMM, headers=as_(PM))
    assert resp.status_code == 200, resp.text
    assert resp.json()["total"] >= 1


def test_memory_list_only_active(client):
    entry_id = _write(client, COMM, COMM).json()["entry_id"]
    client.post("/api/v1/memory/%s/retract" % entry_id, headers=as_(COMM),
                json={"reason": "撤回"})
    resp = client.get("/api/v1/agents/%s/memory" % COMM, headers=as_(COMM))
    assert resp.status_code == 200
    assert all(i["entry_id"] != entry_id for i in resp.json()["items"])


def test_knowledge_sources_requires_query(client):
    resp = client.get("/api/v1/knowledge/sources", headers=as_(PM),
                      params={"q": ""})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"


def test_knowledge_sources_rejects_bad_mode(client):
    resp = client.get("/api/v1/knowledge/sources", headers=as_(PM),
                      params={"q": "x", "mode": "magic"})
    assert resp.status_code == 422
    assert code_of(resp) == "VALIDATION_FAILED"
