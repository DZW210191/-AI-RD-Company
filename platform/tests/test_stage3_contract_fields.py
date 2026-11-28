# -*- coding: utf-8 -*-
"""阶段3 字段对账：实际响应键 vs 06 契约 response_fields。

对账范围只限本阶段改动的五个端点：产物、产物详情、运行详情、运行证据、
工具规格。逐项核对契约要求的字段名是否出现在实际响应里。
"""
from __future__ import annotations

import json
import os

from tests.conftest import AUDITOR, PM, as_, make_project

CONTRACT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "packages", "contracts", "contract_data.json")


def _contract_fields(method: str, path: str) -> list[str]:
    with open(CONTRACT, encoding="utf-8") as fh:
        data = json.load(fh)
    for group in data["groups"]:
        for ep in group["endpoints"]:
            if ep["method"] == method and ep["path"] == path:
                return [f["name"] for f in ep.get("response_fields") or []]
    raise AssertionError("契约里没有端点 %s %s" % (method, path))


def _assert_covers(actual: dict, required: list[str], label: str) -> None:
    missing = [f for f in required if f not in actual]
    assert not missing, "%s 缺契约字段: %s" % (label, missing)


def _seed_artifact(session, project_id: str) -> str:
    from packages.db.models import Artifact, ArtifactVersion
    from packages.shared.core import new_id, now

    aid = new_id("art_")
    av_id = new_id("av_")
    session.add(Artifact(artifact_id=aid, project_id=project_id, type="data",
                          title="误码率数据 CSV", created_by=PM,
                          created_at=now()))
    session.add(ArtifactVersion(artifact_version_id=av_id, artifact_id=aid,
                                version_no=1, object_key="runs/x/ber.csv",
                                media_type="text/csv", role="primary",
                                sha256="0" * 64, size_bytes=12,
                                data_level="internal",
                                produced_by_run_id=None,
                                created_at=now()))
    session.commit()
    return aid


def _seed_run(session, tool_version_row=None) -> str:
    from packages.db.models import Run
    from packages.shared.core import new_id, now

    run_id = new_id("run_")
    session.add(Run(run_id=run_id, task_id="t_none", job_id="j_none",
                    attempt=1, tool_id="tool_comm_sim",
                    tool_version=tool_version_row.version if tool_version_row else "1.0.0",
                    tool_version_id=tool_version_row.tool_version_id if tool_version_row else _any_tv(session),
                    runtime_digest=tool_version_row.image_digest if tool_version_row else "sha256:x",
                    rng_algorithm="PCG64", seed=20260101,
                    input_digests=[], exit_code=0, output_refs=[],
                    validation_results=[], started_at=now(),
                    finished_at=now(), created_at=now()))
    session.commit()
    return run_id


def _any_tv(session) -> str:
    from packages.db.models import ToolVersion
    from sqlalchemy import select

    tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == "tool_comm_sim")
        .order_by(ToolVersion.created_at.desc()).limit(1)).scalars().one()
    return tv.tool_version_id


def test_artifacts_list_fields(client, session):
    pid = make_project(client)
    _seed_artifact(session, pid)
    body = client.get("/api/v1/artifacts", headers=as_(PM)).json()
    _assert_covers(body, _contract_fields("GET", "/v1/artifacts"),
                   "GET /v1/artifacts")
    assert body["items"], "产物列表为空，无法对账元素字段"
    _assert_covers(body["items"][0],
                   ["artifact_id", "type", "name", "latest_version", "created_at"],
                   "GET /v1/artifacts items[]")


def test_artifact_detail_fields(client, session):
    pid = make_project(client)
    aid = _seed_artifact(session, pid)
    body = client.get("/api/v1/artifacts/%s" % aid, headers=as_(PM)).json()
    _assert_covers(body, _contract_fields("GET", "/v1/artifacts/{id}"),
                   "GET /v1/artifacts/{id}")
    _assert_covers(body["versions"][0],
                   ["version_id", "sha256", "media_type", "role",
                    "created_at", "created_by"],
                   "GET /v1/artifacts/{id} versions[]")


def test_run_detail_fields(client, session):
    run_id = _seed_run(session)
    body = client.get("/api/v1/runs/%s" % run_id, headers=as_(AUDITOR)).json()
    _assert_covers(body, _contract_fields("GET", "/v1/runs/{id}"),
                   "GET /v1/runs/{id}")


def test_run_evidence_fields(client, session):
    from packages.db.models import Evidence
    from packages.shared.core import new_id, now

    run_id = _seed_run(session)
    session.add(Evidence(evidence_id=new_id("ev_"), project_id="p_platform",
                         run_id=run_id, kind="measured", digest="0" * 64,
                         source_ref="runs/x/ber_by_snr.csv",
                         artifact_version_id=None, created_at=now()))
    session.commit()

    body = client.get("/api/v1/runs/%s/evidence" % run_id,
                      headers=as_(AUDITOR)).json()
    _assert_covers(body, _contract_fields("GET", "/v1/runs/{id}/evidence"),
                   "GET /v1/runs/{id}/evidence")
    _assert_covers(body["items"][0],
                   ["evidence_id", "kind", "digest", "source_ref",
                    "registered_at"], "evidence items[]")


def test_tool_spec_fields(client):
    body = client.get("/api/v1/tools/tool_comm_sim/spec",
                      headers=as_(PM)).json()
    _assert_covers(body, _contract_fields("GET", "/v1/tools/{id}/spec"),
                   "GET /v1/tools/{id}/spec")
    _assert_covers(body["reproducibility_binding"],
                   ["rng_algorithm", "seed", "image_digest",
                    "toolchain_lock_sha256", "thread_count", "float_mode"],
                   "reproducibility_binding")


def test_run_detail_repro_binding_has_six_elements(client, session):
    """运行详情的复现绑定须是六要素齐备的 object。"""
    from packages.db.models import ToolVersion
    from sqlalchemy import select

    tv = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == "tool_comm_sim")
        .order_by(ToolVersion.created_at.desc()).limit(1)).scalars().one()
    run_id = _seed_run(session, tv)

    body = client.get("/api/v1/runs/%s" % run_id, headers=as_(AUDITOR)).json()
    binding = body["repro_binding"]
    for key in ("rng_algorithm", "seed", "image_digest",
                "toolchain_lock_sha256", "thread_count", "float_mode"):
        assert binding.get(key) not in (None, ""), "复现绑定缺 %s" % key
