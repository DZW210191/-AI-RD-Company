# -*- coding: utf-8 -*-
"""阶段10：项目签收收尾与留存归档。

覆盖 A10：

- CEO 签收通过 → 项目 pending_signoff → signed
- CEO 退回 → 项目退回 integration 继续联调
- 总部按项目保留期归档：signed → archived
- 运行日志按 archive_policy 处置：retain 不动 / archive 登记清单 /
  purge 删文件
- 清理不得波及产物与交付包
- 清理留审计记录（可解释）
- 越界的对象键一律拒绝删除
"""
from __future__ import annotations

import datetime
import os

from tests.conftest import CEO, PM, REVIEWER, as_, make_project, make_requirement

QA = REVIEWER


# ---------- 测试装置 ----------

def _seed_artifact(session, project_id: str, rv_id: str, *,
                   filename: str = "ber.csv",
                   content: bytes = b"snr_db,ber\n0,0.1\n") -> tuple[str, str]:
    """落一个真实产物文件并登记产物版本，同时补一条真实运行记录。

    返回 (artifact_version_id, task_id)。
    """
    from packages.db.models import Artifact, ArtifactVersion, Run, Task
    from packages.shared.core import new_id, now, settings

    rel = os.path.join("runs", "stage10", filename)
    path = os.path.join(settings.storage_root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)

    aid = new_id("art_")
    av_id = new_id("av_")
    session.add(Artifact(artifact_id=aid, project_id=project_id, type="data",
                          title="阶段10 样本 " + filename, created_by="agent:comm",
                          created_at=now()))

    task = Task(task_id=new_id("task_"), project_id=project_id,
                requirement_version_id=rv_id,
                key="STAGE10-" + filename.replace(".", "-"),
                title="阶段10 产出样本 " + filename,
                status="submitted", priority=100, inputs={}, outputs={},
                required_capabilities=[], allowed_tools=["tool_comm_sim"],
                allowed_data_levels=[], review_only=False,
                owner_agent_id="agent:comm", producer_agent_id="agent:comm",
                created_at=now(), updated_at=now())
    session.add(task)
    session.flush()

    run = Run(run_id=new_id("run_"), task_id=task.task_id, job_id=None,
              attempt=1, tool_id="tool_comm_sim", tool_version="1.0.0",
              tool_version_id="tv_comm_sim", runtime_digest="sha256:stage10",
              rng_algorithm="PCG64", seed=20260101, input_digests=[],
              exit_code=0, output_refs=[], validation_results=[],
              started_at=now(), finished_at=now(), created_at=now())
    session.add(run)
    session.flush()

    session.add(ArtifactVersion(artifact_version_id=av_id, artifact_id=aid,
                                version_no=1, object_key=rel.replace("\\", "/"),
                                media_type="text/csv", role="primary",
                                sha256="", size_bytes=len(content),
                                data_level="internal",
                                produced_by_run_id=run.run_id,
                                created_at=now()))
    # 版本行先落库，再设当前版本指针 —— artifact 与 artifact_version
    # 之间有外键环，同一次 flush 排不出插入顺序。
    session.flush()
    artifact = session.get(Artifact, aid)
    artifact.current_version_id = av_id
    session.commit()
    return av_id, task.task_id


def _criteria(session, rv_id: str) -> list[str]:
    from packages.db.models import AcceptanceCriterion
    from sqlalchemy import select

    return list(session.execute(
        select(AcceptanceCriterion.criterion_id).where(
            AcceptanceCriterion.requirement_version_id == rv_id)
    ).scalars())


def _accepted(cids) -> list[dict]:
    return [{"criterion_id": c, "expected": "1.0", "actual": "1.0",
             "status": "passed", "evidence_ids": []} for c in cids]


def _deliver_to_ready(client, session, pid: str, rv_id: str) -> str:
    """复核通过 → 自动交付 → 得到待签收的发布 ID。"""
    _seed_artifact(session, pid, rv_id)
    cids = _criteria(session, rv_id)

    from packages.db.models import Task
    from sqlalchemy import select

    tid = session.execute(
        select(Task.task_id).where(Task.project_id == pid)
        .order_by(Task.created_at.desc()).limit(1)).scalar_one()

    review = client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                         json={"decision": "accepted",
                               "results": _accepted(cids)}).json()
    assert review["delivery"]["ok"] is True, review["delivery"]
    return review["delivery"]["release_id"]


def _project_status(client, pid: str) -> str:
    return client.get("/api/v1/projects/%s" % pid, headers=as_(PM)).json()["status"]


def _audits(session, action: str) -> list:
    from packages.db.models import AuditEntry
    from sqlalchemy import select

    return list(session.execute(
        select(AuditEntry).where(AuditEntry.action == action)).scalars())


def _set_settings(client, pid: str, **settings) -> None:
    body = client.get("/api/v1/projects/%s" % pid, headers=as_(CEO)).json()
    resp = client.patch("/api/v1/projects/%s" % pid, headers=as_(CEO),
                        json={"expected_revision": body["revision"],
                              "settings": settings})
    assert resp.status_code == 200, resp.text


# ---------- 签收收尾 ----------

def test_signoff_accepted_advances_project_to_signed(client, session):
    """CEO 签收通过 → 项目收尾到已签收。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    release_id = _deliver_to_ready(client, session, pid, rv["requirement_version_id"])
    assert _project_status(client, pid) == "pending_signoff"

    sign = client.post("/api/v1/releases/%s/signoff" % release_id, headers=as_(CEO),
                       json={"decision": "accepted", "reason": "验收通过"})
    assert sign.status_code == 200, sign.text
    assert sign.json()["status"] == "signed"

    assert _project_status(client, pid) == "signed", \
        "签收后项目未收尾: %s" % _project_status(client, pid)


def test_signoff_rejected_returns_project_to_integration(client, session):
    """CEO 退回 → 项目退回联调，而不是停在待签收。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    release_id = _deliver_to_ready(client, session, pid, rv["requirement_version_id"])

    sign = client.post("/api/v1/releases/%s/signoff" % release_id, headers=as_(CEO),
                       json={"decision": "rejected", "reason": "L3 区间判定缺失",
                             "required_changes": ["补 L3 区间包含判定"]})
    assert sign.status_code == 200, sign.text
    assert sign.json()["status"] == "rejected"
    assert _project_status(client, pid) == "integration"


def test_signoff_closes_project_even_without_delivery_advance(client, session):
    """发布是手工组包复验的（项目还在早期状态）时，签收同样把项目收尾。

    项目状态是粗粒度生命周期标记，中间态由平台补齐 —— 与交付闭环推进
    项目到待签收的做法一致。
    """
    from packages.db.models import Release
    from packages.shared.core import new_id, now

    pid = make_project(client)
    rv = make_requirement(client, pid)
    _seed_artifact(session, pid, rv["requirement_version_id"])

    release = Release(release_id=new_id("rel_"), project_id=pid,
                      requirement_version_id=rv["requirement_version_id"],
                      status="release.ready", target_os="linux-x86_64",
                      zip_sha256="0" * 64, created_by="agent:comm",
                      created_at=now())
    session.add(release)
    session.commit()

    sign = client.post("/api/v1/releases/%s/signoff" % release.release_id,
                       headers=as_(CEO),
                       json={"decision": "accepted", "reason": "验收通过"})
    assert sign.status_code == 200, sign.text
    assert _project_status(client, pid) == "signed"


def test_signoff_closeout_is_audited(client, session):
    """签收收尾留审计记录。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    release_id = _deliver_to_ready(client, session, pid, rv["requirement_version_id"])
    client.post("/api/v1/releases/%s/signoff" % release_id, headers=as_(CEO),
                json={"decision": "accepted", "reason": "验收通过"})

    session.expire_all()
    entries = _audits(session, "project.signoff_closeout")
    assert entries, "签收收尾没有审计记录"
    detail = entries[0].detail
    assert detail["decision"] == "accepted"
    assert detail["from"] == "pending_signoff"
    assert detail["to"] == "signed"


# ---------- 归档 ----------

def _signed_project(client, session) -> tuple[str, str, str]:
    """造一个已签收项目，返回 (project_id, requirement_version_id, task_id)。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    _seed_artifact(session, pid, rv["requirement_version_id"])
    cids = _criteria(session, rv["requirement_version_id"])

    from packages.db.models import Task
    from sqlalchemy import select

    tid = session.execute(
        select(Task.task_id).where(Task.project_id == pid)
        .order_by(Task.created_at.desc()).limit(1)).scalar_one()

    review = client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                         json={"decision": "accepted",
                               "results": _accepted(cids)}).json()
    release_id = review["delivery"]["release_id"]
    client.post("/api/v1/releases/%s/signoff" % release_id, headers=as_(CEO),
                json={"decision": "accepted", "reason": "验收通过"})
    return pid, rv["requirement_version_id"], tid


def test_archive_moves_signed_project_to_archived(client, session):
    """已签收项目可归档：signed → archived。"""
    from packages.shared.retention import archive_project

    pid, _, _ = _signed_project(client, session)
    assert _project_status(client, pid) == "signed"

    outcome = archive_project(session, pid)
    assert outcome["ok"] is True, outcome
    assert outcome["status"] == "archived"
    assert _project_status(client, pid) == "archived"


def test_archive_refuses_unsigned_project(client, session):
    """未签收的项目不归档 —— 归档不是绕过签收的路子。"""
    from packages.shared.retention import archive_project

    pid = make_project(client)
    outcome = archive_project(session, pid)
    assert outcome["ok"] is False
    assert "未签收" in outcome["reason"]
    assert _project_status(client, pid) != "archived"


def test_archive_is_audited(client, session):
    """归档留审计记录，含处置策略与保留期。"""
    from packages.shared.retention import archive_project

    pid, _, _ = _signed_project(client, session)
    archive_project(session, pid)
    session.expire_all()

    entries = _audits(session, "project.archive")
    assert entries, "归档没有审计记录"
    assert entries[0].detail["policy"] in ("retain", "archive", "purge")
    assert "retention_days" in entries[0].detail


def test_archive_due_projects_only_archives_expired(client, session):
    """保留期内的已签收项目不归档。"""
    from packages.shared.retention import archive_due_projects

    pid, _, _ = _signed_project(client, session)
    _set_settings(client, pid, retention_days=365)

    archived = archive_due_projects(session)
    assert pid not in archived
    assert _project_status(client, pid) == "signed"


# ---------- 运行日志处置 ----------

def _seed_log(session, task_id: str, *, days_ago: int = 400) -> tuple[str, str]:
    """给任务补一条带日志文件的过期运行记录。返回 (运行标识, 日志对象键)。"""
    from packages.db.models import Run
    from packages.shared.core import new_id, now, settings

    rel = "runs/stage10/expired-%s/logs.jsonl" % new_id("")
    path = os.path.join(settings.storage_root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b'{"event":"start"}\n')

    finished = now() - datetime.timedelta(days=days_ago)
    # (task_id, attempt) 唯一 —— 产出轮已占掉 attempt 1
    run = Run(run_id=new_id("run_"), task_id=task_id, job_id=None,
              attempt=2, tool_id="tool_comm_sim", tool_version="1.0.0",
              tool_version_id="tv_comm_sim", runtime_digest="sha256:stage10",
              rng_algorithm="PCG64", seed=20260101, input_digests=[],
              exit_code=0, output_refs=[], validation_results=[],
              started_at=finished, finished_at=finished, created_at=finished,
              logs_ref=rel)
    session.add(run)
    session.commit()
    return run.run_id, rel


def test_purge_policy_deletes_expired_logs_only(client, session):
    """purge：到期日志删除，库内运行记录保留。"""
    from packages.db.models import Run
    from packages.shared.core import settings
    from packages.shared.retention import dispose_run_logs
    from sqlalchemy import select

    pid, _, tid = _signed_project(client, session)
    run_id, rel = _seed_log(session, tid)

    result = dispose_run_logs(session, pid, policy="purge", retention_days=180)
    assert result["removed"] == 1, result
    assert result["removed_refs"] == [rel]
    assert not os.path.exists(os.path.join(settings.storage_root, rel))

    session.expire_all()
    run = session.get(Run, run_id)
    assert run is not None, "运行记录被删了 —— 只归档不删除"
    assert run.logs_ref is None


def test_purge_keeps_fresh_logs(client, session):
    """未到期的日志不清理。"""
    from packages.shared.core import settings
    from packages.shared.retention import dispose_run_logs

    pid, _, tid = _signed_project(client, session)
    _, rel = _seed_log(session, tid, days_ago=10)

    result = dispose_run_logs(session, pid, policy="purge", retention_days=180)
    assert result["removed"] == 0
    assert result["expired"] == 0
    assert os.path.exists(os.path.join(settings.storage_root, rel))


def test_retain_policy_keeps_everything(client, session):
    """retain：文件不删，也不登记归档清单。"""
    from packages.shared.core import settings
    from packages.shared.retention import dispose_run_logs

    pid, _, tid = _signed_project(client, session)
    _, rel = _seed_log(session, tid)

    result = dispose_run_logs(session, pid, policy="retain", retention_days=180)
    assert result["removed"] == 0
    assert result["archived"] == []
    assert os.path.exists(os.path.join(settings.storage_root, rel))


def test_archive_policy_freezes_and_registers_manifest(client, session):
    """archive：文件不删，但登记归档清单并留审计。"""
    from packages.shared.core import settings
    from packages.shared.retention import dispose_run_logs

    pid, _, tid = _signed_project(client, session)
    _, rel = _seed_log(session, tid)

    result = dispose_run_logs(session, pid, policy="archive", retention_days=180)
    assert result["archived"] == [rel]
    assert result["removed"] == 0
    assert os.path.exists(os.path.join(settings.storage_root, rel))

    session.expire_all()
    entries = _audits(session, "retention.logs_archived")
    assert entries, "归档登记没有审计记录"
    assert entries[0].detail["archived_logs"] == [rel]


def test_purge_audit_records_object_key_and_size(client, session):
    """清理留可解释记录：原对象键与字节数。"""
    from packages.shared.retention import dispose_run_logs

    pid, _, tid = _signed_project(client, session)
    _, rel = _seed_log(session, tid)

    dispose_run_logs(session, pid, policy="purge", retention_days=180)
    session.expire_all()

    entries = _audits(session, "retention.log_purged")
    assert entries, "清理没有审计记录"
    detail = entries[0].detail
    assert detail["logs_ref"] == rel
    assert detail["size_bytes"] > 0


def test_purge_does_not_touch_artifacts_or_release_bundles(client, session):
    """清理不得波及产物与交付包。"""
    from packages.shared.core import settings
    from packages.shared.retention import dispose_run_logs

    pid, _, tid = _signed_project(client, session)
    _, rel = _seed_log(session, tid)

    # 同目录下的产物文件
    artifact_rel = os.path.join(os.path.dirname(rel), "ber.csv").replace("\\", "/")
    artifact_path = os.path.join(settings.storage_root, artifact_rel)
    os.makedirs(os.path.dirname(artifact_path), exist_ok=True)
    with open(artifact_path, "wb") as fh:
        fh.write(b"snr_db,ber\n0,0.1\n")

    # 交付包目录（永久保留）
    bundle_rel = "releases/%s/package.zip" % pid
    bundle_path = os.path.join(settings.storage_root, bundle_rel)
    os.makedirs(os.path.dirname(bundle_path), exist_ok=True)
    with open(bundle_path, "wb") as fh:
        fh.write(b"PK\x03\x04bundle")

    dispose_run_logs(session, pid, policy="purge", retention_days=180)

    assert os.path.exists(artifact_path), "产物被清理波及"
    assert os.path.exists(bundle_path), "交付包被清理波及"


def test_purge_refuses_object_key_outside_storage_root(client, session):
    """越界的对象键一律拒绝删除。"""
    from packages.shared.retention import _remove_log_object

    removed, size = _remove_log_object("../../etc/passwd")
    assert removed is False
    assert size == 0

    removed, _ = _remove_log_object("/etc/passwd")
    assert removed is False


def test_dispose_expired_logs_covers_all_projects(client, session):
    """到期日志按各项目策略统一处置。"""
    from packages.shared.core import settings
    from packages.shared.retention import dispose_expired_logs

    pid, _, tid = _signed_project(client, session)
    _set_settings(client, pid, archive_policy="purge", retention_days=180)
    _, rel = _seed_log(session, tid)

    summary = dispose_expired_logs(session)
    assert summary["removed"] == 1, summary
    assert not os.path.exists(os.path.join(settings.storage_root, rel))


def test_retention_days_defaults(client, session):
    """未登记项目配置时取默认保留期。"""
    from packages.shared.retention import (DEFAULT_LOG_RETENTION_DAYS,
                                          DEFAULT_RETENTION_DAYS,
                                          log_retention_days_of,
                                          retention_days_of)

    pid = make_project(client)
    assert retention_days_of(session, pid) == DEFAULT_RETENTION_DAYS
    assert log_retention_days_of(session, pid) == DEFAULT_LOG_RETENTION_DAYS


def test_archive_policy_defaults_to_retain(client, session):
    """未登记或非法策略按 retain 处理 —— 不明时保留是安全的一侧。"""
    from packages.shared.retention import archive_policy_of

    pid = make_project(client)
    assert archive_policy_of(session, pid) == "retain"

    _set_settings(client, pid, archive_policy="unknown")
    session.expire_all()
    assert archive_policy_of(session, pid) == "retain"
