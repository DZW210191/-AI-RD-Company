# -*- coding: utf-8 -*-
"""阶段4：交付包打包、发布冻结、复验、签收与追溯。

覆盖 04 文档「文件格式与交付包结构」章与 02 文档发布状态机：
- 交付包真实可解压：README.docx、manifest.json 与五个目录齐备
- manifest 记录六要素与条目七字段；entries 不含 manifest.json 自身
- 禁止绝对路径与路径穿越
- 依赖锁文件条目哈希与 toolchain_lock_sha256 一致
- ZIP 冻结文件：复验哈希须与冻结值一致
- 复验绑定 ZIP 哈希；强制验收项不齐不得进入待签收
- 复验独立性：产出者不得自签、上下级回避
- CEO 签收绑定不可变发布 ID；退回不改写已冻结内容
- A09：改动产生新版本且保留历史

端点契约对账覆盖 06 契约「交付 签收与审计」组的五个端点。
"""
from __future__ import annotations

import json
import os
import zipfile

import pytest

from tests.conftest import (AUDITOR, CEO, COMM, PM, REVIEWER, as_, code_of,
                            make_project, make_requirement)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTRACT = os.path.join(ROOT, "packages", "contracts", "contract_data.json")

# 契约里 POST /v1/releases 与 /verify 的权限位是 qa —— 质量验证岗。
# 种子数据里 agent:reviewer 属 dept_qa，故它是唯一具备该权限位的执行方。
QA = REVIEWER


# ---------- 契约字段对账 ----------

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


# ---------- 测试装置 ----------

def _seed_artifact(session, project_id: str, rv_id: str, *,
                   title: str = "误码率数据 CSV",
                   media_type: str = "text/csv", filename: str = "ber.csv",
                   content: bytes = b"snr_db,ber\n0,0.1\n",
                   producer: str = COMM) -> str:
    """落一个真实文件并登记产物版本，同时补一条真实运行记录。

    运行记录让交付包能带上真实的复现绑定六要素与依赖锁文件 ——
    没有运行来源的产物没有可复现环境，manifest 的六要素会为空。
    """
    from packages.db.models import Artifact, ArtifactVersion, Run, Task
    from packages.shared.core import new_id, now, settings

    rel = os.path.join("runs", "stage4", filename)
    path = os.path.join(settings.storage_root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)

    aid = new_id("art_")
    av_id = new_id("av_")
    session.add(Artifact(artifact_id=aid, project_id=project_id, type="data",
                          title=title, created_by=producer, created_at=now()))

    task = Task(task_id=new_id("task_"), project_id=project_id,
                requirement_version_id=rv_id,
                key="STAGE4-" + filename.replace(".", "-"),
                title="阶段4 产出样本 " + filename,
                status="submitted", priority=100, inputs={}, outputs={},
                required_capabilities=[], allowed_tools=["tool_comm_sim"],
                allowed_data_levels=[], review_only=False,
                owner_agent_id=producer, producer_agent_id=producer,
                created_at=now(), updated_at=now())
    session.add(task)
    session.flush()

    run = Run(run_id=new_id("run_"), task_id=task.task_id, job_id=None,
              attempt=1, tool_id="tool_comm_sim", tool_version="1.0.0",
              tool_version_id="tv_comm_sim", runtime_digest="sha256:stage4",
              rng_algorithm="PCG64", seed=20260101, input_digests=[],
              exit_code=0, output_refs=[], validation_results=[],
              started_at=now(), finished_at=now(), created_at=now())
    session.add(run)
    session.flush()

    session.add(ArtifactVersion(artifact_version_id=av_id, artifact_id=aid,
                                version_no=1, object_key=rel.replace("\\", "/"),
                                media_type=media_type, role="primary",
                                sha256="", size_bytes=len(content),
                                data_level="internal",
                                produced_by_run_id=run.run_id,
                                created_at=now()))
    session.commit()
    return av_id


def _make_release(client, session, project_id: str, rv_id: str,
                  av_id: str) -> dict:
    resp = client.post("/api/v1/releases", headers=as_(QA), json={
        "project_id": project_id,
        "requirement_version": rv_id,
        "items": [{"artifact_version_id": av_id, "role": "data",
                   "media_type": "text/csv"}],
        "target_os": "linux-x86_64",
        "delivery_format": ["zip"],
    })
    assert resp.status_code == 200, resp.text
    return resp.json()


def _criteria(session, rv_id: str) -> list[str]:
    from packages.db.models import AcceptanceCriterion
    from sqlalchemy import select

    return list(session.execute(
        select(AcceptanceCriterion.criterion_id).where(
            AcceptanceCriterion.requirement_version_id == rv_id)
    ).scalars())


def _add_criterion(session, rv_id: str, *, mandatory: bool = True) -> str:
    """补一条验收条件。返回 criterion_id。"""
    from packages.db.models import AcceptanceCriterion
    from packages.shared.core import new_id, now

    cid = new_id("ac_")
    session.add(AcceptanceCriterion(
        criterion_id=cid, requirement_version_id=rv_id, criterion_no=99,
        description="阶段4 补充验收项", target_environment="clean-room",
        expected="1.0", procedure="复算", mandatory=mandatory,
        verification_level=None, tolerance_ref=None, owner_agent_id=None,
        status="active", revision=1, created_at=now()))
    session.commit()
    return cid


def _accepted(cids) -> list[dict]:
    return [{"criterion_id": c, "expected": "1.0", "actual": "1.0",
             "status": "accepted", "evidence_ids": []} for c in cids]


# ---------- 交付包结构 ----------

def test_release_freezes_real_zip_with_package_structure(client, session):
    """冻结时真实组装 ZIP：README.docx + manifest.json + 五个目录。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)

    assert body["status"] == "frozen"
    assert body["zip_sha256"]
    assert body["item_count"] == 1

    from packages.shared.releases import release_zip_path

    zip_path = release_zip_path(body["release_id"])
    assert os.path.exists(zip_path), "交付包未落盘"
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert "README.docx" in names
        assert "manifest.json" in names
        # 04 文档「压缩包示例」的五个目录
        for prefix in ("report/", "design/", "src/", "data/", "tests/"):
            assert any(n.startswith(prefix) for n in names), \
                "交付包缺目录 %s" % prefix
        # README.docx 须是真实 DOCX（PK 头 + word/document.xml）
        readme = zf.read("README.docx")
        assert readme[:2] == b"PK"
        assert b"word/document.xml" in readme

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["release_id"] == body["release_id"]
        # manifest 自身不参与自哈希
        assert "manifest.json" not in [e["path"] for e in manifest["entries"]]
        # manifest 不记自身 ZIP 哈希（避免循环引用）
        assert "zip_sha256" not in manifest
        assert manifest["zip_sha256_ref"] == "release:%s.zip_sha256" % body["release_id"]


def test_manifest_entries_have_seven_fields_and_six_binding_elements(client, session):
    """条目七字段 + manifest 六要素复现绑定。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)

    bundle = client.get("/api/v1/releases/%s/bundle" % body["release_id"],
                        headers=as_(PM)).json()
    manifest = bundle["manifest"]

    for key in ("rng_algorithm", "seed", "image_digest",
                "toolchain_lock_sha256", "thread_count", "float_mode"):
        assert key in manifest, "manifest 缺复现绑定要素 %s" % key
        assert manifest[key] not in (None, ""), "复现绑定要素 %s 为空" % key

    assert manifest["entries"], "manifest 无条目"
    for entry in manifest["entries"]:
        for key in ("path", "sha256", "size", "media_type", "role",
                    "open_with", "artifact_version"):
            assert key in entry, "条目缺字段 %s" % key
        assert not entry["path"].startswith("/"), "条目路径为绝对路径"
        assert ".." not in entry["path"].split("/"), "条目路径穿越"


def test_lock_entry_hash_matches_toolchain_lock_sha256(client, session):
    """依赖锁文件条目的哈希须与 toolchain_lock_sha256 一致。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)

    bundle = client.get("/api/v1/releases/%s/bundle" % body["release_id"],
                        headers=as_(PM)).json()
    manifest = bundle["manifest"]
    locks = [e for e in manifest["entries"] if e["role"] == "lock"]
    assert locks, "交付包无依赖锁文件条目"
    lock = locks[0]
    assert lock["sha256"] == manifest["toolchain_lock_sha256"]
    assert "lock" in lock["media_type"], "锁文件 media_type 须标明其为锁文件"
    assert lock["path"].startswith("src/"), "锁文件应在 src 目录"


def test_bundle_download_url_yields_the_zip(client, session):
    """下载凭据兑换到的是同一个 ZIP，哈希与冻结值一致。"""
    import hashlib

    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)

    bundle = client.get("/api/v1/releases/%s/bundle" % body["release_id"],
                        headers=as_(PM)).json()
    resp = client.get(bundle["download_url"], headers=as_(PM))
    assert resp.status_code == 200, resp.text
    assert hashlib.sha256(resp.content).hexdigest() == body["zip_sha256"]


def test_unresolved_clarifications_reach_the_bundle_as_known_issues(client, session):
    """需求冻结时未澄清的缺口，必须出现在交付包的「遗留限制」里。

    CEO 只在签收前看得到交付包 —— 缺口若止步于需求版本内部，
    CEO 签的是一个他不知道自己没答过的问题的包。
    """
    pid = make_project(client)
    rv = make_requirement(client, pid)
    rv_id = rv["requirement_version_id"]

    from packages.db.models import RequirementVersion

    row = session.get(RequirementVersion, rv_id)
    assumptions = dict(row.assumptions or {})
    assumptions["intake"] = {
        "direction_id": "d_probe",
        "instruction_digest": "sha256:probe",
        "assumptions": [],
        "at": "2026-01-01T00:00:00+00:00",
        "unresolved_clarifications": [
            {"dimension": "scope", "question": "步长怎么定？", "blocking": True},
            {"dimension": "deliverable", "question": "CSV 需要哪些列？",
             "blocking": False},
        ],
    }
    row.assumptions = assumptions
    session.commit()

    av_id = _seed_artifact(session, pid, rv_id)
    body = _make_release(client, session, pid, rv_id, av_id)

    bundle = client.get("/api/v1/releases/%s/bundle" % body["release_id"],
                        headers=as_(PM)).json()
    issues = bundle["manifest"]["known_issues"]
    assert len(issues) == 2, issues
    joined = " ".join(issues)
    assert "步长怎么定？" in joined
    assert "阻塞项" in joined
    assert "CSV 需要哪些列？" in joined


# ---------- 契约字段对账 ----------

def test_release_endpoints_match_contract_fields(client, session):
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    rid = body["release_id"]

    detail = client.get("/api/v1/releases/%s" % rid, headers=as_(PM)).json()
    _assert_covers(detail, _contract_fields("GET", "/v1/releases/{id}"),
                   "GET /v1/releases/{id}")

    bundle = client.get("/api/v1/releases/%s/bundle" % rid,
                        headers=as_(PM)).json()
    _assert_covers(bundle, _contract_fields("GET", "/v1/releases/{id}/bundle"),
                   "GET /v1/releases/{id}/bundle")

    verify = client.post("/api/v1/releases/%s/verify" % rid, headers=as_(QA),
                         json={"zip_sha256": body["zip_sha256"],
                               "target_environment": "clean-room-01",
                               "results": _accepted(
                                   _criteria(session,
                                             rv["requirement_version_id"]))})
    assert verify.status_code == 200, verify.text
    _assert_covers(verify.json(),
                   _contract_fields("POST", "/v1/releases/{id}/verify"),
                   "POST /v1/releases/{id}/verify")

    sign = client.post("/api/v1/releases/%s/signoff" % rid, headers=as_(CEO),
                       json={"decision": "accepted", "reason": "验收通过，同意签收"})
    assert sign.status_code == 200, sign.text
    _assert_covers(sign.json(),
                   _contract_fields("POST", "/v1/releases/{id}/signoff"),
                   "POST /v1/releases/{id}/signoff")
    assert sign.json()["signoff_id"].startswith("sign_")
    assert sign.json()["status"] == "signed"


# ---------- 复验 ----------

def test_verify_rejects_hash_mismatch(client, session):
    """复验绑定的是「下载后的同一个包」：哈希不符即拒绝。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])

    resp = client.post("/api/v1/releases/%s/verify" % body["release_id"],
                       headers=as_(QA), json={
                           "zip_sha256": "0" * 64,
                           "target_environment": "clean-room-01",
                           "results": _accepted(cids)})
    assert resp.status_code == 422, resp.text
    assert code_of(resp) == "ARTIFACT_HASH_MISMATCH"


def test_verify_failure_returns_release_to_draft(client, session):
    """强制验收项未通过 → 退回 draft，不得进入待签收。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])

    resp = client.post("/api/v1/releases/%s/verify" % body["release_id"],
                       headers=as_(QA), json={
                           "zip_sha256": body["zip_sha256"],
                           "target_environment": "clean-room-01",
                           "results": [{"criterion_id": cids[0],
                                        "expected": "1.0", "actual": "0.5",
                                        "status": "rework", "evidence_ids": []}]})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["verified"] is False
    assert data["status"] == "draft"
    assert cids[0] in data["failed_criterion_ids"]

    detail = client.get("/api/v1/releases/%s" % body["release_id"],
                        headers=as_(PM)).json()
    assert detail["status"] == "draft"
    assert detail["verification"]["verified"] is False
    assert detail["verification"]["zip_sha256"] == body["zip_sha256"]


def test_verify_requires_all_mandatory_criteria(client, session):
    """强制验收项不齐 → 不得通过。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    extra = _add_criterion(session, rv["requirement_version_id"])
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])
    assert extra in cids

    # 只覆盖部分验收项，遗漏的强制项必须计入失败
    resp = client.post("/api/v1/releases/%s/verify" % body["release_id"],
                       headers=as_(QA), json={
                           "zip_sha256": body["zip_sha256"],
                           "target_environment": "clean-room-01",
                           "results": _accepted(cids[:1])})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["verified"] is False
    assert extra in data["failed_criterion_ids"]


def test_verify_pass_moves_to_release_ready(client, session):
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])

    resp = client.post("/api/v1/releases/%s/verify" % body["release_id"],
                       headers=as_(QA), json={
                           "zip_sha256": body["zip_sha256"],
                           "target_environment": "clean-room-01",
                           "results": _accepted(cids)})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "release.ready"
    assert resp.json()["verified"] is True


# ---------- 签收 ----------

def test_signoff_requires_ceo(client, session):
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)

    resp = client.post("/api/v1/releases/%s/signoff" % body["release_id"],
                       headers=as_(PM), json={"decision": "accepted",
                                             "reason": "同意"})
    assert resp.status_code == 403, resp.text
    assert code_of(resp) == "PERMISSION_DENIED"


def test_signoff_rejected_value_invalid(client, session):
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)

    resp = client.post("/api/v1/releases/%s/signoff" % body["release_id"],
                       headers=as_(CEO), json={"decision": "signed",
                                              "reason": "同意"})
    assert resp.status_code == 422, resp.text
    assert code_of(resp) == "VALIDATION_FAILED"


def test_signoff_rejected_returns_to_draft_without_rewriting_frozen(client, session):
    """退回不得改写已冻结内容：ZIP 哈希不变。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])
    client.post("/api/v1/releases/%s/verify" % body["release_id"],
                headers=as_(QA), json={
                    "zip_sha256": body["zip_sha256"],
                    "target_environment": "clean-room-01",
                    "results": _accepted(cids)})

    resp = client.post("/api/v1/releases/%s/signoff" % body["release_id"],
                       headers=as_(CEO), json={
                           "decision": "rejected", "reason": "曲线缺 L3 区间包含说明",
                           "required_changes": ["补 L3 区间包含判定"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "rejected"

    detail = client.get("/api/v1/releases/%s" % body["release_id"],
                        headers=as_(PM)).json()
    assert detail["status"] == "draft"
    assert detail["zip_sha256"] == body["zip_sha256"], "退回改写了冻结内容"
    assert detail["signoff"]["decision"] == "rejected"
    assert detail["signoff"]["required_changes"] == ["补 L3 区间包含判定"]


def test_signed_release_is_terminal(client, session):
    """已签收为终态，不可再复验。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])
    client.post("/api/v1/releases/%s/verify" % body["release_id"],
                headers=as_(QA), json={
                    "zip_sha256": body["zip_sha256"],
                    "target_environment": "clean-room-01",
                    "results": _accepted(cids)})
    sign = client.post("/api/v1/releases/%s/signoff" % body["release_id"],
                       headers=as_(CEO), json={"decision": "accepted",
                                              "reason": "验收通过"})
    assert sign.status_code == 200, sign.text

    resp = client.post("/api/v1/releases/%s/verify" % body["release_id"],
                       headers=as_(QA), json={
                           "zip_sha256": body["zip_sha256"],
                           "target_environment": "clean-room-01",
                           "results": _accepted(cids)})
    assert resp.status_code == 409, resp.text
    assert code_of(resp) == "CONFLICT"


def test_new_release_keeps_history(client, session):
    """A09：改动产生新版本且保留历史 —— 旧发布与签收记录仍在。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    first = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])
    client.post("/api/v1/releases/%s/verify" % first["release_id"],
                headers=as_(QA), json={
                    "zip_sha256": first["zip_sha256"],
                    "target_environment": "clean-room-01",
                    "results": _accepted(cids)})
    client.post("/api/v1/releases/%s/signoff" % first["release_id"],
                headers=as_(CEO), json={"decision": "accepted",
                                        "reason": "验收通过"})

    # 改动产物后重新组包 —— 新的发布 ID
    av2 = _seed_artifact(session, pid, rv["requirement_version_id"],
                         title="误码率数据 CSV v2", filename="ber_v2.csv",
                         content=b"snr_db,ber\n0,0.1\n2,0.02\n")
    second = _make_release(client, session, pid, rv["requirement_version_id"], av2)
    assert second["release_id"] != first["release_id"]
    assert second["zip_sha256"] != first["zip_sha256"]

    # 历史保留
    old = client.get("/api/v1/releases/%s" % first["release_id"],
                     headers=as_(PM)).json()
    assert old["status"] == "signed"
    assert old["signoff"]["decision"] == "accepted"
    assert old["zip_sha256"] == first["zip_sha256"]


# ---------- 独立性与事件 ----------

def test_verification_independence_blocks_self_review(client, session):
    """产出者不得自签：产出者本人作为复验人被拒。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    # 产出者即质量验证岗本人 —— 自签在权限检查之后被独立性规则拦下
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"],
                           producer=REVIEWER)
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])

    resp = client.post("/api/v1/releases/%s/verify" % body["release_id"],
                       headers=as_(REVIEWER), json={
                           "zip_sha256": body["zip_sha256"],
                           "target_environment": "clean-room-01",
                           "results": _accepted(cids)})
    assert resp.status_code == 403, resp.text
    assert code_of(resp) == "REVIEW_SELF_CONFLICT"


def test_verification_independence_blocks_hierarchy(client, session):
    """上下级回避：产出者的直属上级不得复核。"""
    from packages.db.models import Release
    from packages.shared.releases import assert_verification_independence
    from packages.shared.errors import ApiError

    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"],
                           producer=COMM)
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)

    release = session.get(Release, body["release_id"])
    # agent:comm 的直属上级是 agent:pm
    with pytest.raises(ApiError) as exc:
        assert_verification_independence(session, release, PM)
    assert exc.value.code == "REVIEW_SELF_CONFLICT"


def test_release_events_follow_contract_payload(client, session):
    """事件载荷字段与 06 事件目录一致。"""
    from packages.db.models import Event
    from sqlalchemy import select

    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    body = _make_release(client, session, pid, rv["requirement_version_id"], av_id)
    cids = _criteria(session, rv["requirement_version_id"])
    client.post("/api/v1/releases/%s/verify" % body["release_id"],
                headers=as_(QA), json={
                    "zip_sha256": body["zip_sha256"],
                    "target_environment": "clean-room-01",
                    "results": _accepted(cids)})
    client.post("/api/v1/releases/%s/signoff" % body["release_id"],
                headers=as_(CEO), json={"decision": "accepted",
                                        "reason": "验收通过"})

    rows = list(session.execute(
        select(Event).where(Event.project_id == pid)
        .order_by(Event.seq)).scalars())
    by_type = {e.type: e.payload for e in rows}
    for t in ("release.candidate_created", "release.verification_recorded",
              "release.ready", "release.signed_off"):
        assert t in by_type, "缺事件 %s" % t

    with open(CONTRACT, encoding="utf-8") as fh:
        data = json.load(fh)
    catalog = {e["type"]: e["payload"] for e in data["events"]}
    for t, payload in by_type.items():
        if t not in catalog:
            continue
        for field in catalog[t]:
            assert field in payload, "事件 %s 缺载荷字段 %s" % (t, field)


# ---------- 打包器单元 ----------

def test_check_package_path_rejects_absolute_and_traversal():
    from packages.shared.bundler import check_package_path
    from packages.shared.errors import ApiError

    for bad in ("/etc/passwd", "C:/Windows/x", "~/x", "a/../../b", "..\\..\\x"):
        with pytest.raises(ApiError):
            check_package_path(bad)
    # manifest.json 自身不得作为条目
    with pytest.raises(ApiError):
        check_package_path("manifest.json")
    assert check_package_path("data/ber.csv") == "data/ber.csv"


def test_verify_bundle_zip_detects_tampering(tmp_path):
    """清洁环境复验：改一个字节即哈希不符。"""
    from packages.shared.bundler import BundleEntry, build_bundle, verify_bundle_zip
    from packages.shared.errors import ApiError

    zip_path = str(tmp_path / "delivery.zip")
    entries = [BundleEntry(path="data/ber.csv", data=b"a,b\n1,2\n",
                            media_type="text/csv", role="data")]
    result = build_bundle(
        zip_path=zip_path, release_id="rel_test",
        requirement_version="rv_test", target_os="linux-x86_64",
        entries=entries,
        toolchain={"rng_algorithm": "PCG64", "seed": 1, "image_digest": "d",
                   "toolchain_lock_sha256": "", "thread_count": 1,
                   "float_mode": "float64"},
        tests=[], known_issues=[], readme_bytes=b"PK\x03\x04readme")

    report = verify_bundle_zip(zip_path, result.zip_sha256)
    # README.docx 登记为条目，data/ber.csv 登记为条目
    assert report["entry_count"] == 2
    assert "data/ber.csv" in report["entries"]
    assert "README.docx" in report["entries"]

    with pytest.raises(ApiError) as exc:
        verify_bundle_zip(zip_path, "0" * 64)
    assert exc.value.code == "ARTIFACT_HASH_MISMATCH"
