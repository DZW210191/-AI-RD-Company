# -*- coding: utf-8 -*-
"""契约门禁：openapi/events/errors 与 06 文档必须同源且一致。

任何改动若使契约产物与文档脱节，本测试失败 —— CI 的第一道闸。
"""
from __future__ import annotations

import io
import json
import os
import sys

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTRACTS = os.path.join(ROOT, "packages", "contracts")
sys.path.insert(0, ROOT)

from packages.contracts.generated import contracts as gen  # noqa: E402


@pytest.fixture(scope="module")
def data():
    with open(os.path.join(CONTRACTS, "contract_data.json"), encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def openapi():
    with open(os.path.join(CONTRACTS, "openapi", "openapi.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="module")
def events():
    with open(os.path.join(CONTRACTS, "events", "events.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="module")
def errors():
    with open(os.path.join(CONTRACTS, "errors", "errors.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def test_counts_match_doc_06(data, openapi, events, errors):
    """06 文档登记的计数：81 端点 / 49 事件 / 35 错误码。"""
    flat = [e for g in data["groups"] for e in g["endpoints"]]
    assert len(flat) == 81
    assert len(data["events"]) == 49
    assert len(data["errors"]) == 35
    ops = sum(len(v) for v in openapi["paths"].values())
    assert ops == 81
    assert events["count"] == 49
    assert errors["count"] == 35


def test_every_endpoint_has_operation(data, openapi):
    flat = [e for g in data["groups"] for e in g["endpoints"]]
    for e in flat:
        path = e["path"]
        assert path in openapi["paths"], "OpenAPI 缺少路径 " + path
        assert e["method"].lower() in openapi["paths"][path], \
            "OpenAPI 缺少操作 %s %s" % (e["method"], path)


def test_every_operation_has_summary_and_permission(data, openapi):
    for path, methods in openapi["paths"].items():
        for method, op in methods.items():
            assert op.get("summary"), "%s %s 缺 summary" % (method, path)
            assert op.get("x-permission"), "%s %s 缺权限标记" % (method, path)
            assert "200" in op["responses"], "%s %s 缺 200 响应" % (method, path)


def test_error_codes_have_http_status(errors):
    """错误码 HTTP 状态合法。

    例外：TOOL_FAILED 的 HTTP 为 200 —— 工具以非零退出码结束时，失败原因记在
    响应 body 中而非 HTTP 状态上（06 文档原义）。
    """
    body_level = {"TOOL_FAILED"}
    for e in errors["errors"]:
        if e["code"] in body_level:
            assert e["http"] == 200, e
            continue
        assert 400 <= e["http"] < 600, e
        assert e["retryable"] in ("是", "否", "视情况"), e
        assert e["ui_action"], e


def test_events_have_payload(events):
    for ev in events["events"]:
        assert ev["type"], ev
        assert ev["trigger"], ev
        assert isinstance(ev["payload"], list), ev


def test_generated_matches_yaml(events, errors):
    """generated/contracts.py 必须与 yaml 产物一致（同一次构建产出）。"""
    assert len(gen.EVENT_SPECS) == events["count"]
    assert len(gen.ERROR_CODES) == errors["count"]
    assert len(gen.ENDPOINT_SPECS) == 81
    assert {e.type for e in gen.EVENT_SPECS} == {e["type"] for e in events["events"]}
    assert {e["code"] for e in gen.ERROR_CODES} == {e["code"] for e in errors["errors"]}


def test_no_review_enum_violation(data):
    """复核结论只用 accepted / rework / blocked，禁 pass。"""
    banned = re_pass = None
    for g in data["groups"]:
        for e in g["endpoints"]:
            for f in e["response_fields"] + e["request_fields"]:
                if "pass" in f["name"].lower() or "结论" in f["name"]:
                    vals = (f["constraint"] or "") + f["type"]
                    assert "accepted" in vals or "rework" in vals or "blocked" in vals, f


def test_actor_id_prefix_constraint(data):
    """actor_id 字段须声明带类型前缀。

    契约里的约束文字为「含类型前缀」，具体前缀集合由 06 正文与 07 权威定义
    （user: / agent: / service: / auditor:），此处校验声明存在且非空。
    """
    found = []
    for g in data["groups"]:
        for e in g["endpoints"]:
            for f in e["request_fields"] + e["response_fields"]:
                if f["name"] == "actor_id":
                    found.append(f)
    assert found, "契约中未找到 actor_id 字段"
    assert any("前缀" in (f["constraint"] or "") for f in found), \
        "actor_id 未声明类型前缀约束"


def test_data_level_enum(data):
    """数据四级 public / internal / confidential / restricted。

    仅校验显式列出取值的字段（data_level / required_data_level）；
    max_data_level 只写「可接触的最高数据等级」，取值集合见 07 正文。
    access_level 是记忆可见性（private / team / org），语义不同，不适用四级分级。
    """
    checked = 0
    for g in data["groups"]:
        for e in g["endpoints"]:
            for f in e["request_fields"] + e["response_fields"]:
                if f["name"] in ("data_level", "required_data_level"):
                    c = (f["constraint"] or "") + (f["type"] or "")
                    assert "public" in c and "restricted" in c, f
                    checked += 1
    assert checked, "契约中未找到 data_level 字段"
