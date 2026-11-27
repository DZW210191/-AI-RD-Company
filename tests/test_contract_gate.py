# -*- coding: utf-8 -*-
"""契约一致性门禁。

06 文档 → contract_data.json → openapi.yaml 是契约链路，
apps/api 的路由实现是它的落地。两者必须严格相等：
多一个端点是未登记的扩展，少一个端点是未实现的契约。
"""
from __future__ import annotations

import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTRACT_JSON = os.path.join(ROOT, "packages", "contracts", "contract_data.json")
ERRORS_YAML = os.path.join(ROOT, "packages", "contracts", "errors", "errors.yaml")
EVENTS_YAML = os.path.join(ROOT, "packages", "contracts", "events", "events.yaml")


@pytest.fixture(scope="module")
def contract():
    with open(CONTRACT_JSON, encoding="utf-8") as fh:
        return json.load(fh)


def _contract_ops(contract) -> set[tuple[str, str]]:
    ops = set()
    for g in contract["groups"]:
        for e in g["endpoints"]:
            ops.add((e["method"], e["path"]))
    return ops


def _app_ops() -> set[tuple[str, str]]:
    from apps.api.main import app

    ops = set()
    for r in app.routes:
        path = getattr(r, "path", "")
        methods = getattr(r, "methods", None)
        if not methods or not path.startswith("/api/v1"):
            continue
        for m in methods:
            if m in ("HEAD", "OPTIONS"):
                continue
            ops.add((m, path[len("/api"):]))
    return ops


def test_endpoint_count_is_81(contract):
    assert len(_contract_ops(contract)) == 81


def test_app_routes_equal_contract(contract):
    """实现与契约的 (method, path) 集合必须完全相等。"""
    app_ops = _app_ops()
    contract_ops = _contract_ops(contract)
    assert app_ops == contract_ops, (
        "仅实现有 %s / 仅契约有 %s" % (
            sorted(app_ops - contract_ops), sorted(contract_ops - app_ops)))


def test_no_duplicate_contract_endpoints(contract):
    seen = []
    for g in contract["groups"]:
        for e in g["endpoints"]:
            seen.append((e["method"], e["path"]))
    assert len(seen) == len(set(seen))


def test_all_endpoints_have_permission(contract):
    for g in contract["groups"]:
        for e in g["endpoints"]:
            assert e.get("permission"), "缺少权限标注: %s %s" % (
                e["method"], e["path"])


def test_event_count_is_49(contract):
    assert len(contract["events"]) == 49


def test_error_count_is_35(contract):
    assert len(contract["errors"]) == 35


def test_error_codes_are_unique(contract):
    codes = [e["code"] for e in contract["errors"]]
    assert len(codes) == len(set(codes))


def test_generated_yaml_matches_contract(contract):
    """生成的 openapi.yaml 与 contract_data.json 的操作集合一致。"""
    import yaml

    with open(os.path.join(ROOT, "packages", "contracts", "openapi",
                           "openapi.yaml"), encoding="utf-8") as fh:
        spec = yaml.safe_load(fh)
    ops = set()
    for path, item in spec.get("paths", {}).items():
        for m in item:
            if m.upper() in ("GET", "POST", "PATCH", "PUT", "DELETE"):
                ops.add((m.upper(), path))
    expected = set()
    for g in contract["groups"]:
        for e in g["endpoints"]:
            expected.add((e["method"], e["path"]))
    assert ops == expected, (
        "仅 openapi 有 %s / 仅契约有 %s" % (
            sorted(ops - expected), sorted(expected - ops)))


def test_api_error_codes_are_registered(contract):
    """ApiError 使用的错误码必须全部登记在 06 错误码表中。"""
    import re

    from packages.shared import errors

    registered = {e["code"] for e in contract["errors"]}
    src = open(errors.__file__, encoding="utf-8").read()
    used = set(re.findall(r'ApiError\(\s*"([A-Z_]+)"', src))
    unknown = used - registered
    assert not unknown, "未登记的错误码: %s" % sorted(unknown)


def test_shared_modules_use_registered_error_codes(contract):
    """共享层的 ApiError 调用不得使用未登记的错误码。"""
    import re

    registered = {e["code"] for e in contract["errors"]}
    shared = os.path.join(ROOT, "packages", "shared")
    unknown = {}
    for fn in sorted(os.listdir(shared)):
        if not fn.endswith(".py"):
            continue
        src = open(os.path.join(shared, fn), encoding="utf-8").read()
        for code in set(re.findall(r'ApiError\(\s*"([A-Z_]+)"', src)):
            if code not in registered:
                unknown.setdefault(code, []).append(fn)
    assert not unknown, "未登记的错误码: %s" % unknown
