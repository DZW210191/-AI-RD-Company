# -*- coding: utf-8 -*-
"""阶段2 模型调用层测试。

覆盖 05 文档 P03 的验收点：
- 配置解析：岗位继承、显式覆盖、降级链
- 发送前资料分级校验
- 限流退避与超时重试次数
- schema 校验与有限修复
- 降级路由重新做等级检查
- 调用记录脱敏（只存摘要不存正文）与计量
- 凭据只从环境变量取
"""
from __future__ import annotations

import os

import pytest
from sqlalchemy.orm import Session

from packages.adapters.model_client import (
    ModelRequest,
    invoke_model,
    probe_profile,
    resolve_profile_chain,
)
from packages.db.models import Event, ModelInvocation, ModelProfile
from packages.shared.errors import ApiError
from packages.shared.core import now


@pytest.fixture()
def cred(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    return "test-key-not-real"


@pytest.fixture(autouse=True)
def project(session: Session):
    """事件表的项目外键必须指向真实项目，因此每例先建一个项目与成员关系。"""
    from packages.db.models import Membership, Project

    p = Project(project_id="p_test_model", name="模型层测试项目",
                domain="通信工程", target_os="linux-x86_64",
                status="planning", budget_amount=100000, budget_used=0,
                owner_org_id="org_1", revision=1, created_by="user:ceo",
                created_at=now(), updated_at=now())
    session.add(p)
    session.add(Membership(membership_id="mem_test_model",
                            project_id="p_test_model", agent_id="agent:pm",
                            role_id="role_pm", joined_at=now()))
    session.flush()
    return p


def _profile(session: Session, profile_id: str) -> ModelProfile:
    p = session.get(ModelProfile, profile_id)
    assert p is not None
    return p


def _events(session: Session, type_: str) -> list[Event]:
    from sqlalchemy import select
    return list(session.execute(
        select(Event).where(Event.type == type_)).scalars())


# ---------- 配置解析 ----------

def test_profile_chain_uses_agent_default(session: Session):
    chain = resolve_profile_chain(session, "agent:pm")
    assert [p.model_profile_id for p in chain] == ["model_default"]


def test_profile_chain_override_wins(session: Session):
    chain = resolve_profile_chain(session, "agent:pm", "model_restricted")
    assert chain[0].model_profile_id == "model_restricted"


def test_profile_chain_expands_fallback(session: Session):
    primary = _profile(session, "model_default")
    primary.fallback_model_profile_id = "model_restricted"
    session.flush()
    chain = resolve_profile_chain(session, "agent:pm")
    assert [p.model_profile_id for p in chain] == ["model_default", "model_restricted"]


def test_no_profile_raises_model_not_configured(session: Session):
    from packages.db.models import Agent, AgentProfile
    agent = session.get(Agent, "agent:comm")
    agent.model_profile_id = None
    session.flush()
    prof = session.get(AgentProfile, "agent:comm")
    prof.model_profile_ids = []
    session.flush()
    with pytest.raises(ApiError) as exc:
        resolve_profile_chain(session, "agent:comm")
    assert exc.value.code == "MODEL_NOT_CONFIGURED"


# ---------- 等级校验 ----------

def test_confidential_denied_by_default_profile(session: Session, cred):
    """model_default 只接 public/internal，confidential 必须被拒。"""
    req = ModelRequest(agent_id="agent:pm", prompt="x", data_level="confidential")
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, transport=lambda *a, **k: ("{}", 1, 1))
    assert exc.value.code == "MODEL_POLICY_DENIED"


def test_restricted_profile_accepts_confidential(session: Session, cred):
    """model_restricted 覆盖四级，confidential 可过。"""
    req = ModelRequest(agent_id="agent:pm", prompt="x",
                       data_level="confidential",
                       model_profile_id="model_restricted")
    result = invoke_model(session, req,
                           transport=lambda *a, **k: ("ok", 3, 4))
    assert result.model_profile_id == "model_restricted"
    assert result.output == "ok"


def test_restricted_denied_by_agent_level(session: Session, cred):
    """岗位等级上限先于端点判定：agent:pm 最高 confidential，restricted 被拒。"""
    req = ModelRequest(agent_id="agent:pm", prompt="x",
                       data_level="restricted",
                       model_profile_id="model_restricted")
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, transport=lambda *a, **k: ("ok", 1, 1))
    assert exc.value.code == "MODEL_POLICY_DENIED"


def test_agent_level_denied(session: Session, cred):
    """岗位数据等级上限低于请求等级时拒绝。"""
    from packages.db.models import AgentProfile
    prof = session.get(AgentProfile, "agent:pm")
    prof.data_levels = ["public"]
    session.flush()
    req = ModelRequest(agent_id="agent:pm", prompt="x", data_level="internal")
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, transport=lambda *a, **k: ("{}", 1, 1))
    assert exc.value.code == "MODEL_POLICY_DENIED"


# ---------- 凭据 ----------

def test_missing_credential_is_model_not_configured(session: Session, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                 "MODEL_CRED_MODEL_DEFAULT"):
        monkeypatch.delenv(name, raising=False)
    req = ModelRequest(agent_id="agent:pm", prompt="x")
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, transport=lambda *a, **k: ("{}", 1, 1))
    assert exc.value.code == "MODEL_NOT_CONFIGURED"


def test_credential_not_stored_in_invocation(session: Session, cred):
    req = ModelRequest(agent_id="agent:pm", prompt="secret-body-text")
    invoke_model(session, req, transport=lambda *a, **k: ("ok", 1, 1))
    inv = session.execute(
        __import__("sqlalchemy").select(ModelInvocation)).scalars().one()
    assert "secret-body-text" not in inv.prompt_digest
    assert inv.prompt_digest.startswith("sha256:")
    # 库里不得出现凭据明文
    from sqlalchemy import select
    from packages.db.models import ModelProfile
    rows = session.execute(select(ModelProfile)).scalars().all()
    for row in rows:
        assert cred not in str(row.__dict__)


# ---------- 限流与超时 ----------

def test_rate_limit_backoff_sequence(session: Session, cred):
    calls = {"n": 0}
    delays: list[float] = []

    def transport(*a, **k):
        calls["n"] += 1
        if calls["n"] <= 3:
            from packages.adapters.model_client import _ProviderError
            raise _ProviderError("rate_limit", "429")
        return ("ok", 1, 1)

    req = ModelRequest(agent_id="agent:pm", prompt="x")
    result = invoke_model(session, req, sleep=delays.append, transport=transport)
    assert result.output == "ok"
    assert delays == [2.0, 4.0, 8.0]


def test_rate_limit_exhausted_raises(session: Session, cred):
    from packages.adapters.model_client import _ProviderError

    def transport(*a, **k):
        raise _ProviderError("rate_limit", "429")

    req = ModelRequest(agent_id="agent:pm", prompt="x")
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, sleep=lambda s: None, transport=transport)
    assert exc.value.code == "MODEL_RATE_LIMITED"


def test_timeout_exhausted_raises(session: Session, cred):
    from packages.adapters.model_client import _ProviderError

    def transport(*a, **k):
        raise _ProviderError("timeout", "timeout")

    req = ModelRequest(agent_id="agent:pm", prompt="x")
    delays: list[float] = []
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, sleep=delays.append, transport=transport)
    assert exc.value.code == "MODEL_TIMEOUT"
    assert delays == [30.0, 30.0, 30.0]


# ---------- schema 校验 ----------

def test_schema_valid_output_accepted(session: Session, cred):
    schema = {"type": "object",
              "properties": {"a": {"type": "integer"}},
              "required": ["a"]}
    req = ModelRequest(agent_id="agent:pm", prompt="x", output_schema=schema)
    result = invoke_model(session, req,
                           transport=lambda *a, **k: ('{"a": 1}', 1, 1))
    assert result.output == {"a": 1}
    assert result.schema_valid is True


def test_schema_invalid_then_repaired(session: Session, cred):
    schema = {"type": "object",
              "properties": {"a": {"type": "integer"}},
              "required": ["a"]}
    calls = {"n": 0}

    def transport(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return ("not json", 1, 1)
        return ('{"a": 2}', 1, 1)

    req = ModelRequest(agent_id="agent:pm", prompt="x", output_schema=schema)
    result = invoke_model(session, req, sleep=lambda s: None, transport=transport)
    assert result.output == {"a": 2}
    assert calls["n"] == 2


def test_schema_invalid_exhausted_raises(session: Session, cred):
    schema = {"type": "object",
              "properties": {"a": {"type": "integer"}},
              "required": ["a"]}
    req = ModelRequest(agent_id="agent:pm", prompt="x", output_schema=schema)
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, sleep=lambda s: None,
                     transport=lambda *a, **k: ("garbage", 1, 1))
    assert exc.value.code == "MODEL_SCHEMA_INVALID"


# ---------- 降级 ----------

def test_degrade_to_fallback_records_event(session: Session, cred):
    primary = _profile(session, "model_default")
    primary.fallback_model_profile_id = "model_restricted"
    session.flush()

    def transport(profile, *a, **k):
        if profile.model_profile_id == "model_default":
            from packages.adapters.model_client import _ProviderError
            raise _ProviderError("other", "端点返回 500")
        return ("ok", 2, 3)

    req = ModelRequest(agent_id="agent:pm", prompt="x")
    result = invoke_model(session, req, sleep=lambda s: None, transport=transport)
    assert result.degraded is True
    assert result.model_profile_id == "model_restricted"
    degraded = _events(session, "agent.model_degraded")
    assert len(degraded) == 1
    assert degraded[0].payload["data_policy_check"] == "passed"


def test_fallback_redoes_level_check(session: Session, cred):
    """降级目标不接收该等级时不得降级，降级不等于放宽。"""
    primary = _profile(session, "model_default")
    primary.fallback_model_profile_id = "model_restricted"
    session.flush()
    restricted = _profile(session, "model_restricted")
    restricted.allowed_levels = ["public"]
    restricted.max_data_level = "public"
    session.flush()

    def transport(profile, *a, **k):
        # 首选配置端点失败，转入降级判定
        from packages.adapters.model_client import _ProviderError
        raise _ProviderError("other", "端点返回 500")

    req = ModelRequest(agent_id="agent:pm", prompt="x", data_level="internal")
    with pytest.raises(ApiError) as exc:
        invoke_model(session, req, sleep=lambda s: None, transport=transport)
    assert exc.value.code == "MODEL_POLICY_DENIED"


def test_fallback_used_when_primary_endpoint_fails(session: Session, cred):
    """首选配置端点失败且降级目标满足等级时才降级。"""
    primary = _profile(session, "model_default")
    primary.fallback_model_profile_id = "model_restricted"
    session.flush()

    def transport(profile, *a, **k):
        if profile.model_profile_id == "model_default":
            from packages.adapters.model_client import _ProviderError
            raise _ProviderError("other", "端点返回 500")
        return ("ok", 1, 1)

    req = ModelRequest(agent_id="agent:pm", prompt="x", data_level="internal")
    result = invoke_model(session, req, sleep=lambda s: None, transport=transport)
    assert result.degraded is True
    assert result.model_profile_id == "model_restricted"


# ---------- 记账与事件 ----------

def test_invocation_record_and_event(session: Session, cred):
    req = ModelRequest(agent_id="agent:pm", prompt="x")
    result = invoke_model(session, req, transport=lambda *a, **k: ("ok", 7, 9))
    assert result.input_tokens == 7
    assert result.output_tokens == 9
    inv = session.execute(
        __import__("sqlalchemy").select(ModelInvocation)).scalars().one()
    assert inv.input_tokens == 7
    assert inv.output_tokens == 9
    assert inv.schema_valid is True
    assert inv.degraded is False
    events = _events(session, "agent.model_invoked")
    assert len(events) == 1
    assert events[0].payload["tokens"] == 16
    assert events[0].payload["schema_valid"] is True


def test_event_project_uses_explicit_project(session: Session, cred):
    """带 project_id 时事件挂到该项目。"""
    from packages.db.models import Project

    req = ModelRequest(agent_id="agent:pm", prompt="x", project_id="p_test_model")
    invoke_model(session, req, transport=lambda *a, **k: ("ok", 1, 1))
    ev = _events(session, "agent.model_invoked")[0]
    assert ev.project_id == "p_test_model"
    assert session.get(Project, ev.project_id) is not None


def test_event_project_falls_back_to_platform_anchor(session: Session, cred):
    """无 project_id 时挂到平台保留项目，不使用占位标识。"""
    from packages.db.models import Project

    req = ModelRequest(agent_id="agent:pm", prompt="x")
    invoke_model(session, req, transport=lambda *a, **k: ("ok", 1, 1))
    ev = _events(session, "agent.model_invoked")[0]
    assert ev.project_id == "p_platform"
    assert session.get(Project, ev.project_id) is not None


# ---------- 健康检查 ----------

def test_probe_profile_reports_missing_credential(session: Session, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                 "MODEL_CRED_MODEL_DEFAULT"):
        monkeypatch.delenv(name, raising=False)
    profile = _profile(session, "model_default")
    report = probe_profile(profile)
    assert report.reachable is False
    assert report.credential_present is False


def test_probe_profile_reports_ok(session: Session, cred):
    profile = _profile(session, "model_default")
    report = probe_profile(profile, transport=lambda *a, **k: ("ok", 1, 1))
    assert report.reachable is True
    assert report.credential_present is True


# ---------- 输出提取 ----------

def test_extract_json_tolerates_narrative_prefix():
    """模型在 JSON 前带自然语言叙述时仍能提取出对象。

    开思考模式的端点会把思考内容作为普通文本块回传，那段叙述混在正文
    前面 —— 提取不能只靠「首个 { 到末个 }」的贪婪切法。
    """
    from packages.adapters.model_client import _extract_json

    text = ('我先核对两件事：一是理论基准值，二是样本量要求。'
            '{"intent_summary": "做一条 QPSK 链路", "deliverables": []}')
    assert _extract_json(text)["intent_summary"] == "做一条 QPSK 链路"


def test_extract_json_ignores_braces_inside_narrative():
    """叙述里的花括号不得把 JSON 切坏。"""
    from packages.adapters.model_client import _extract_json

    text = ('我先看 {备注} 这一段，然后给出结果。'
            '{"a": 1, "b": {"c": 2}}')
    assert _extract_json(text) == {"a": 1, "b": {"c": 2}}


def test_extract_json_handles_braces_inside_strings():
    """字符串字面量里的括号不参与配对。"""
    from packages.adapters.model_client import _extract_json

    text = '{"note": "取 {x} 与 {y}", "v": 1}'
    assert _extract_json(text) == {"note": "取 {x} 与 {y}", "v": 1}


def test_extract_json_parses_fenced_block():
    """```json 围栏照常解析。"""
    from packages.adapters.model_client import _extract_json

    text = '```json\n{"a": 1}\n```'
    assert _extract_json(text) == {"a": 1}
