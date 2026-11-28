# -*- coding: utf-8 -*-
"""阶段2 集成测试：会议轮次与取消、会话与消息、资料检索、知识库检索、时间线。

覆盖 06 契约新增与扩充的端点：
- POST /v1/threads
- POST /v1/meetings/{id}/rounds
- POST /v1/meetings/{id}/cancel
- GET  /v1/sources、GET /v1/sources/{id}
- GET  /v1/knowledge/sources
- GET  /v1/agents/{id}/timeline、GET /v1/projects/{id}/timeline
"""
from __future__ import annotations

import pytest

from tests.conftest import (
    CEO,
    COMM,
    PM,
    REVIEWER,
    as_,
    code_of,
    make_project,
    make_requirement,
    make_task,
)


def _seed_source(client, project_id, title="链路仿真手册",
                 kind="web", data_level="internal", confidence=0.9,
                 authors=None, uri="https://example.org/handbook"):
    """直写一条资料来源。资料由抓取适配器登记，测试里不经过网络。"""
    from packages.db.models import KnowledgeSource
    from packages.db.session import get_session_factory
    from packages.shared.core import now

    with get_session_factory()() as s:
        src = KnowledgeSource(
            source_id="ks_test_%s" % title[:8],
            project_id=project_id, title=title,
            authors=authors if authors is not None else ["张三"],
            uri=uri, storage_ref=None, version="v1",
            content_hash="sha256:deadbeef", fetched_at=now(),
            data_level=data_level, confidence=confidence,
            kind=kind, created_at=now())
        s.add(src)
        s.commit()
        return src.source_id


# ---------- 会话与消息 ----------

def test_post_thread_returns_participants(client):
    pid = make_project(client)
    resp = client.post("/api/v1/threads", headers=as_(PM), json={
        "project_id": pid, "title": "方案讨论",
        "participants": [PM, COMM],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["thread_id"].startswith("thr_")
    assert data["participants"] == [PM, COMM]
    assert data["title"] == "方案讨论"
    assert data["created_at"]


def test_post_thread_rejects_non_member_participant(client):
    pid = make_project(client)
    resp = client.post("/api/v1/threads", headers=as_(PM), json={
        "project_id": pid, "title": "越权会话",
        "participants": [PM, CEO],
    })
    assert resp.status_code == 422, resp.text
    assert code_of(resp) == "VALIDATION_FAILED"


def test_post_thread_rejects_empty_title(client):
    pid = make_project(client)
    resp = client.post("/api/v1/threads", headers=as_(PM), json={
        "project_id": pid, "title": "  ", "participants": [PM],
    })
    assert resp.status_code == 422, resp.text


def test_get_threads_filters_by_participant(client):
    pid = make_project(client)
    client.post("/api/v1/threads", headers=as_(PM), json={
        "project_id": pid, "title": "含通信工程师", "participants": [PM, COMM]})
    client.post("/api/v1/threads", headers=as_(PM), json={
        "project_id": pid, "title": "仅项目经理", "participants": [PM]})
    resp = client.get("/api/v1/threads", headers=as_(PM),
                      params={"project_id": pid, "participant": COMM})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["title"] == "含通信工程师"
    assert COMM in items[0]["participants"]


def test_post_message_updates_thread_activity(client):
    pid = make_project(client)
    th = client.post("/api/v1/threads", headers=as_(PM), json={
        "project_id": pid, "title": "消息会话",
        "participants": [PM, COMM]}).json()
    resp = client.post("/api/v1/threads/%s/messages" % th["thread_id"],
                       headers=as_(PM), json={
                           "body": "请复核第 2 轮结果",
                           "recipient_scope": [COMM]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["version"] == 1

    lst = client.get("/api/v1/threads", headers=as_(PM),
                     params={"project_id": pid}).json()
    assert lst["items"][0]["last_activity_at"] is not None


def test_post_message_rejects_bad_recipient(client):
    pid = make_project(client)
    th = client.post("/api/v1/threads", headers=as_(PM), json={
        "project_id": pid, "title": "消息会话",
        "participants": [PM, COMM]}).json()
    resp = client.post("/api/v1/threads/%s/messages" % th["thread_id"],
                       headers=as_(PM), json={
                           "body": "你好", "recipient_scope": ["comm"]})
    assert resp.status_code == 422, resp.text


# ---------- 会议轮次 ----------

def _make_meeting(client, pid, agenda=None):
    resp = client.post("/api/v1/meetings", headers=as_(PM), json={
        "project_id": pid, "title": "周会",
        "participants": [PM, COMM],
        "agenda": agenda if agenda is not None else [{"topic": "进度"}],
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["meeting_id"]


def test_post_meeting_rejects_string_agenda(client):
    pid = make_project(client)
    resp = client.post("/api/v1/meetings", headers=as_(PM), json={
        "project_id": pid, "title": "周会", "participants": [PM, COMM],
        "agenda": ["进度"]})
    assert resp.status_code == 422, resp.text
    assert code_of(resp) == "VALIDATION_FAILED"


def test_post_meeting_accepts_topic_agenda(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    detail = client.get("/api/v1/meetings/%s" % mid, headers=as_(PM)).json()
    assert detail["agenda"] == [{"topic": "进度"}]
    assert detail["status"] == "scheduled"


def test_post_meeting_round_writes_statements_decisions_actions(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    resp = client.post("/api/v1/meetings/%s/rounds" % mid, headers=as_(PM), json={
        "idempotency_key": "round-1",
        "statements": [{"speaker_agent_id": COMM, "content": "仿真跑通了"}],
        "decisions": [{"statement": "进入复算", "objections": []}],
        "action_items": [{"description": "补齐复算脚本",
                          "owner_agent_id": COMM}],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["round_index"] == 1
    assert data["statement_count"] == 1
    assert data["decision_count"] == 1
    assert data["action_item_count"] == 1
    assert data["status"] == "running"

    detail = client.get("/api/v1/meetings/%s" % mid, headers=as_(PM)).json()
    assert len(detail["rounds"]) == 1
    assert detail["rounds"][0]["statements"][0]["content"] == "仿真跑通了"
    assert detail["decisions"][0]["statement"] == "进入复算"
    ai = detail["action_items"][0]
    assert ai["owner_id"] == COMM
    assert ai["status"] == "open"
    assert "idempotency_key" in ai


def test_post_meeting_round_is_idempotent(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    payload = {
        "idempotency_key": "round-x",
        "statements": [{"speaker_agent_id": COMM, "content": "同一轮"}],
    }
    first = client.post("/api/v1/meetings/%s/rounds" % mid,
                        headers=as_(PM), json=payload)
    assert first.status_code == 200, first.text
    second = client.post("/api/v1/meetings/%s/rounds" % mid,
                         headers=as_(PM), json=payload)
    assert second.status_code == 200, second.text
    assert second.json()["round_index"] == 1
    assert second.json()["statement_count"] == 1

    detail = client.get("/api/v1/meetings/%s" % mid, headers=as_(PM)).json()
    assert len(detail["rounds"]) == 1


def test_post_meeting_round_rejects_key_reuse_with_other_payload(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    client.post("/api/v1/meetings/%s/rounds" % mid, headers=as_(PM), json={
        "idempotency_key": "round-y",
        "statements": [{"speaker_agent_id": COMM, "content": "甲"}]})
    resp = client.post("/api/v1/meetings/%s/rounds" % mid, headers=as_(PM), json={
        "idempotency_key": "round-y",
        "statements": [{"speaker_agent_id": COMM, "content": "乙"}]})
    assert resp.status_code == 422, resp.text
    assert code_of(resp) == "IDEMPOTENCY_KEY_REUSED"


def test_post_meeting_round_requires_idempotency_key(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    resp = client.post("/api/v1/meetings/%s/rounds" % mid, headers=as_(PM), json={
        "statements": [{"speaker_agent_id": COMM, "content": "缺键"}]})
    assert resp.status_code == 422, resp.text


def test_post_meeting_round_rejects_non_participant(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    resp = client.post("/api/v1/meetings/%s/rounds" % mid,
                        headers=as_(REVIEWER), json={
                            "idempotency_key": "round-z",
                            "statements": [{"speaker_agent_id": COMM,
                                            "content": "插话"}]})
    assert resp.status_code == 403, resp.text
    assert code_of(resp) == "PERMISSION_DENIED"


# ---------- 会议取消 ----------

def test_post_meeting_cancel(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    resp = client.post("/api/v1/meetings/%s/cancel" % mid, headers=as_(PM),
                       json={"reason": "需求变更"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "cancelled"
    assert data["cancelled_at"]

    detail = client.get("/api/v1/meetings/%s" % mid, headers=as_(PM)).json()
    assert detail["status"] == "cancelled"


def test_post_meeting_cancel_twice_conflicts(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    client.post("/api/v1/meetings/%s/cancel" % mid, headers=as_(PM),
                json={"reason": "需求变更"})
    resp = client.post("/api/v1/meetings/%s/cancel" % mid, headers=as_(PM),
                       json={"reason": "再取消"})
    assert resp.status_code == 409, resp.text


def test_post_meeting_cancel_requires_reason(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    resp = client.post("/api/v1/meetings/%s/cancel" % mid, headers=as_(PM),
                       json={"reason": ""})
    assert resp.status_code == 422, resp.text


def test_post_meeting_round_after_cancel_conflicts(client):
    pid = make_project(client)
    mid = _make_meeting(client, pid)
    client.post("/api/v1/meetings/%s/cancel" % mid, headers=as_(PM),
                json={"reason": "需求变更"})
    resp = client.post("/api/v1/meetings/%s/rounds" % mid, headers=as_(PM), json={
        "idempotency_key": "after-cancel",
        "statements": [{"speaker_agent_id": COMM, "content": "还来"}]})
    assert resp.status_code == 409, resp.text


# ---------- 资料检索 ----------

def test_get_sources_returns_contract_fields(client):
    pid = make_project(client)
    sid = _seed_source(client, pid, title="通信链路仿真手册")
    resp = client.get("/api/v1/sources", headers=as_(PM),
                      params={"q": "链路仿真", "project_id": pid})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    it = items[0]
    assert it["source_id"] == sid
    assert it["title"] == "通信链路仿真手册"
    assert it["authors"] == ["张三"]
    assert it["version"] == "v1"
    assert it["content_hash"] == "sha256:deadbeef"
    assert it["data_level"] == "internal"
    assert it["url"].startswith("https://")


def test_get_sources_filters_by_type_and_level(client):
    pid = make_project(client)
    _seed_source(client, pid, title="网页资料", kind="web",
                 data_level="public")
    _seed_source(client, pid, title="上传附件", kind="upload",
                 data_level="confidential", uri="https://example.org/up")
    resp = client.get("/api/v1/sources", headers=as_(PM), params=[
        ("q", "附件"), ("project_id", pid),
        ("filters[source_type]", "upload"),
        ("filters[data_level]", "confidential")])
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["title"] == "上传附件"


def test_get_sources_rejects_bad_mode(client):
    pid = make_project(client)
    resp = client.get("/api/v1/sources", headers=as_(PM),
                      params={"q": "x", "mode": "semantic"})
    assert resp.status_code == 422, resp.text


def test_get_source_claims_have_contract_fields(client):
    from packages.db.models import Citation
    from packages.db.session import get_session_factory
    from packages.shared.core import now

    pid = make_project(client)
    sid = _seed_source(client, pid, title="带主张的资料")
    with get_session_factory()() as s:
        s.add(Citation(citation_id="cit_1", source_id=sid,
                       claim_id="claim-1", statement="BER 上界为 3/N",
                       locator="第 3 章", quote="BER <= 3/N", created_at=now()))
        s.commit()

    resp = client.get("/api/v1/sources/%s" % sid, headers=as_(PM))
    assert resp.status_code == 200, resp.text
    claims = resp.json()["claims"]
    assert len(claims) == 1
    assert claims[0]["claim_id"] == "claim-1"
    assert claims[0]["statement"] == "BER 上界为 3/N"
    assert claims[0]["locator"] == "第 3 章"


# ---------- 共享知识库 ----------

def test_knowledge_sources_returns_real_confidence(client):
    pid = make_project(client)
    _seed_source(client, pid, title="高置信资料", confidence=0.85)
    resp = client.get("/api/v1/knowledge/sources", headers=as_(PM),
                      params={"q": "置信", "project_id": pid})
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["confidence"] == 0.85
    assert items[0]["data_level"] == "internal"
    assert items[0]["entry_id"]
    assert items[0]["source_refs"]


def test_knowledge_sources_confidence_filter(client):
    pid = make_project(client)
    _seed_source(client, pid, title="高置信甲", confidence=0.9)
    _seed_source(client, pid, title="低置信乙", confidence=0.2,
                 uri="https://example.org/low")
    resp = client.get("/api/v1/knowledge/sources", headers=as_(PM), params=[
        ("q", "置信"), ("project_id", pid), ("filters[confidence]", "0.5")])
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["claim"] == "高置信甲"


def test_knowledge_sources_rejects_bad_mode(client):
    pid = make_project(client)
    resp = client.get("/api/v1/knowledge/sources", headers=as_(PM),
                      params={"q": "x", "mode": "vector"})
    assert resp.status_code == 422, resp.text


def test_knowledge_sources_isolated_across_projects(client):
    pid = make_project(client)
    _seed_source(client, pid, title="项目内资料")
    resp = client.get("/api/v1/knowledge/sources", headers=as_(PM),
                      params={"q": "资料"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


# ---------- 时间线 ----------

def test_agent_timeline_has_contract_fields(client):
    pid = make_project(client)
    make_requirement(client, pid, PM)
    mid = _make_meeting(client, pid)
    client.post("/api/v1/meetings/%s/rounds" % mid, headers=as_(PM), json={
        "idempotency_key": "tl-1",
        "statements": [{"speaker_agent_id": COMM, "content": "发言"}]})

    resp = client.get("/api/v1/agents/%s/timeline" % COMM, headers=as_(CEO))
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert items
    for it in items:
        assert "occurred_at" in it
        assert "kind" in it
        assert "entity_id" in it
        assert "summary" in it
        assert "actor_id" in it
    kinds = {it["kind"] for it in items}
    assert "meeting" in kinds


def test_agent_timeline_kind_filter(client):
    pid = make_project(client)
    resp = client.get("/api/v1/agents/%s/timeline" % COMM, headers=as_(CEO),
                      params={"kind": "model"})
    assert resp.status_code == 200, resp.text
    assert all(it["kind"] == "model" for it in resp.json()["items"])


def test_project_timeline_has_contract_fields(client):
    pid = make_project(client)
    make_requirement(client, pid, PM)
    task = make_task(client, pid, PM, key="T-TL")
    resp = client.get("/api/v1/projects/%s/timeline" % pid, headers=as_(PM))
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert items
    for it in items:
        assert set(["occurred_at", "entity_type", "entity_id", "summary",
                    "actor_id", "ref"]).issubset(set(it))
    assert any(it["entity_id"] == task["task_id"] for it in items)


def test_project_timeline_entity_type_filter(client):
    pid = make_project(client)
    make_requirement(client, pid, PM)
    resp = client.get("/api/v1/projects/%s/timeline" % pid, headers=as_(PM),
                      params={"entity_type": "task"})
    assert resp.status_code == 200, resp.text
    assert all(it["entity_type"] == "task" for it in resp.json()["items"])
