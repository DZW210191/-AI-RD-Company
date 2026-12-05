# -*- coding: utf-8 -*-
"""阶段9：自动交付闭环 + 工具成本入账 + 观测接线。

覆盖 A7（交付出口）、A8（成功率可见）、A9（预算含工具成本）：

- 交付闭环：复核通过 → 自动组包 → 清洁环境复验 → 项目待签收，
  CEO 只再点一次签收
- 闭环失败不推翻已成立的复核结论
- 同一需求版本不重复组包
- 工具成本折算入 project.budget_used，失败运行也计费
- 项目级指标出现在已有端点上（不新增端点）
- 契约门禁仍然成立：端点数与响应字段不减
"""
from __future__ import annotations

import os

import pytest

from tests.conftest import (AUDITOR, CEO, COMM, PM, REVIEWER, SERVICE, as_,
                            code_of, make_project, make_requirement)

# 契约里 POST /v1/releases 与 /verify 的权限位是 qa —— 质量验证岗。
QA = REVIEWER


# ---------- 测试装置 ----------

def _seed_artifact(session, project_id: str, rv_id: str, *,
                   title: str = "误码率数据 CSV",
                   media_type: str = "text/csv", filename: str = "ber.csv",
                   content: bytes = b"snr_db,ber\n0,0.1\n",
                   producer: str = COMM,
                   task_status: str = "submitted") -> tuple[str, str]:
    """落一个真实文件并登记产物版本，同时补一条真实运行记录。

    返回 (artifact_version_id, task_id)。任务状态默认 submitted ——
    复核登记要求任务在 submitted 上被结论为 accepted。
    """
    from packages.db.models import Artifact, ArtifactVersion, Run, Task
    from packages.shared.core import new_id, now, settings

    rel = os.path.join("runs", "stage9", filename)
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
                key="STAGE9-" + filename.replace(".", "-"),
                title="阶段9 产出样本 " + filename,
                status=task_status, priority=100, inputs={}, outputs={},
                required_capabilities=[], allowed_tools=["tool_comm_sim"],
                allowed_data_levels=[], review_only=False,
                owner_agent_id=producer, producer_agent_id=producer,
                created_at=now(), updated_at=now())
    session.add(task)
    session.flush()

    run = Run(run_id=new_id("run_"), task_id=task.task_id, job_id=None,
              attempt=1, tool_id="tool_comm_sim", tool_version="1.0.0",
              tool_version_id="tv_comm_sim", runtime_digest="sha256:stage9",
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
    # 版本行先落库，再设当前版本指针 —— artifact 与 artifact_version
    # 之间有外键环，同一次 flush 排不出插入顺序，指针先于版本行写入
    # 就是 FOREIGN KEY constraint failed。
    session.flush()
    # 产物的当前版本指针：交付组包按当前版本取产物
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


def _seed_producer(session, project_id: str, rv_id: str, *,
                   key: str, title: str, filename: str, content: bytes,
                   status: str = "accepted", review_only: bool = False,
                   producer: str = COMM) -> tuple[str, str]:
    """落一个产出任务及其同名同类型的产物版本。

    返回 (task_id, artifact_version_id)。产物按「标题 + 类型」归并成
    同一个 Artifact 的多个版本 —— 这正是基线轮与去耦轮共用一份产物
    登记、导致交付包装错版本的现场。
    """
    from packages.db.models import Artifact, ArtifactVersion, Run, Task
    from packages.shared.core import new_id, now, settings
    from sqlalchemy import select

    rel = os.path.join("runs", "stage9", filename)
    path = os.path.join(settings.storage_root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)

    av_id = new_id("av_")
    # 产物按「标题 + 类型」归并 —— 与 _register_artifacts 的口径一致，
    # 否则造不出「同一产物多个产出方」的现场。
    artifact = session.execute(
        select(Artifact).where(Artifact.project_id == project_id,
                               Artifact.title == title,
                               Artifact.type == "data")
    ).scalars().first()
    if artifact is None:
        artifact = Artifact(artifact_id=new_id("art_"), project_id=project_id,
                            type="data", title=title, created_by=producer,
                            created_at=now())
        session.add(artifact)
        session.flush()
    aid = artifact.artifact_id

    task = Task(task_id=new_id("task_"), project_id=project_id,
                requirement_version_id=rv_id, key=key,
                title=key, status=status, priority=100, inputs={}, outputs={},
                required_capabilities=[], allowed_tools=["tool_comm_sim"],
                allowed_data_levels=[], review_only=review_only,
                owner_agent_id=producer, producer_agent_id=producer,
                created_at=now(), updated_at=now())
    session.add(task)
    session.flush()

    run = Run(run_id=new_id("run_"), task_id=task.task_id, job_id=None,
              attempt=1, tool_id="tool_comm_sim", tool_version="1.0.0",
              tool_version_id="tv_comm_sim", runtime_digest="sha256:stage9",
              rng_algorithm="PCG64", seed=20260101, input_digests=[],
              exit_code=0, output_refs=[], validation_results=[],
              started_at=now(), finished_at=now(), created_at=now())
    session.add(run)
    session.flush()

    version_no = len(session.execute(
        select(ArtifactVersion).where(ArtifactVersion.artifact_id == aid)
    ).scalars().all()) + 1
    session.add(ArtifactVersion(artifact_version_id=av_id, artifact_id=aid,
                                version_no=version_no,
                                object_key=rel.replace("\\", "/"),
                                media_type="text/csv", role="primary",
                                sha256="", size_bytes=len(content),
                                data_level="internal",
                                produced_by_run_id=run.run_id,
                                created_at=now()))
    session.flush()
    artifact = session.get(Artifact, aid)
    artifact.current_version_id = av_id
    session.flush()
    return task.task_id, av_id


def _depend(session, successor_id: str, predecessor_id: str) -> None:
    """登记一条 finish_to_start 依赖：后者依赖前者。"""
    from packages.db.models import TaskDependency
    from packages.shared.core import new_id, now

    session.add(TaskDependency(dependency_id=new_id("dep_"),
                               task_id=successor_id,
                               depends_on_task_id=predecessor_id,
                               kind="finish_to_start", created_at=now()))
    session.flush()


def _accepted(cids) -> list[dict]:
    return [{"criterion_id": c, "expected": "1.0", "actual": "1.0",
             "status": "passed", "evidence_ids": []} for c in cids]


# ---------- 自动交付闭环 ----------

def test_review_accepted_triggers_delivery_automatically(client, session):
    """复核通过即自动组包 + 复验，CEO 不需要点任何交付动作。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    av_id, task_id = _seed_artifact(session, pid, rv["requirement_version_id"])
    cids = _criteria(session, rv["requirement_version_id"])

    resp = client.post("/api/v1/tasks/%s/reviews" % task_id, headers=as_(QA),
                       json={"decision": "accepted", "results": _accepted(cids)})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["decision"] == "accepted"

    delivery = data["delivery"]
    assert delivery["ok"] is True, "自动交付未成功: %s" % delivery
    assert delivery["verified"] is True
    release_id = delivery["release_id"]

    # 发布已冻结并复验通过，进入待签收
    detail = client.get("/api/v1/releases/%s" % release_id,
                        headers=as_(PM)).json()
    assert detail["status"] == "release.ready"
    assert detail["zip_sha256"]

    # 复验记录记名服务身份，不冒充人签字
    verification = detail["verification"]
    assert verification["verified"] is True
    assert verification["recorded_by"] == "service:delivery"
    assert verification["target_environment"] == "platform-local-clean-room"


def test_delivery_advances_project_to_pending_signoff(client, session):
    """交付就绪后项目自动推进到待签收（状态机逐级补齐中间态）。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    _seed_artifact(session, pid, rv["requirement_version_id"])
    cids = _criteria(session, rv["requirement_version_id"])

    task_id = client.get("/api/v1/projects/%s/tasks" % pid,
                         headers=as_(PM)).json()
    # 找到刚落的那个任务
    from packages.db.models import Task
    from sqlalchemy import select

    tid = session.execute(
        select(Task.task_id).where(Task.project_id == pid)
        .order_by(Task.created_at.desc()).limit(1)).scalar_one()

    resp = client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                       json={"decision": "accepted", "results": _accepted(cids)})
    assert resp.status_code == 200, resp.text

    project = client.get("/api/v1/projects/%s" % pid, headers=as_(PM)).json()
    assert project["status"] == "pending_signoff", \
        "项目未推进到待签收: %s" % project["status"]


def test_ceo_signs_off_after_automatic_delivery(client, session):
    """全链路：复核通过 → 自动交付 → CEO 只需再签收一次。"""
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

    sign = client.post("/api/v1/releases/%s/signoff" % release_id,
                       headers=as_(CEO),
                       json={"decision": "accepted", "reason": "验收通过"})
    assert sign.status_code == 200, sign.text
    assert sign.json()["status"] == "signed"

    # 签收后项目自动收尾到已签收（阶段10）。
    # 归档仍是另一个动作 —— 归档的触发条件是保留期，不是签收。
    project = client.get("/api/v1/projects/%s" % pid, headers=as_(PM)).json()
    assert project["status"] == "signed"


def test_delivery_does_not_repeat_packaging_for_same_requirement(client, session):
    """同一需求版本重复复核不得重复组包 —— CEO 不会面对两个待签收包。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    _seed_artifact(session, pid, rv["requirement_version_id"])
    cids = _criteria(session, rv["requirement_version_id"])

    from packages.db.models import Task
    from sqlalchemy import select

    tid = session.execute(
        select(Task.task_id).where(Task.project_id == pid)
        .order_by(Task.created_at.desc()).limit(1)).scalar_one()

    first = client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                        json={"decision": "accepted",
                              "results": _accepted(cids)}).json()
    assert first["delivery"]["ok"] is True
    first_release = first["delivery"]["release_id"]

    # 第二个任务同一需求版本再次复核通过
    av2, tid2 = _seed_artifact(session, pid, rv["requirement_version_id"],
                               title="误码率数据 CSV v2", filename="ber_v2.csv",
                               content=b"snr_db,ber\n0,0.1\n2,0.02\n")
    second = client.post("/api/v1/tasks/%s/reviews" % tid2, headers=as_(QA),
                         json={"decision": "accepted",
                               "results": _accepted(cids)}).json()
    assert second["delivery"]["release_id"] == first_release, "重复组包了"
    assert second["delivery"]["reused"] is True

    from packages.db.models import Release
    from sqlalchemy import func

    count = session.execute(
        select(func.count()).select_from(Release)
        .where(Release.project_id == pid)).scalar()
    assert int(count) == 1, "同一需求版本出现多个发布: %s" % count


def test_delivery_failure_does_not_invalidate_review(client, session):
    """组包失败不推翻已成立的复核结论。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    cids = _criteria(session, rv["requirement_version_id"])

    from packages.db.models import Task
    from packages.shared.core import new_id, now

    tid = new_id("task_")
    session.add(Task(task_id=tid, project_id=pid,
                     requirement_version_id=rv["requirement_version_id"],
                     key="STAGE9-EMPTY", title="无产出的任务",
                     status="submitted", priority=100, inputs={}, outputs={},
                     required_capabilities=[], allowed_tools=[],
                     allowed_data_levels=[], review_only=False,
                     owner_agent_id=COMM, producer_agent_id=COMM,
                     created_at=now(), updated_at=now()))
    session.commit()

    resp = client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                       json={"decision": "accepted", "results": _accepted(cids)})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    # 复核结论成立
    assert data["decision"] == "accepted"
    assert data["task_status"] == "accepted"
    # 交付未跟上，但原因写清楚了
    assert data["delivery"]["ok"] is False
    assert data["delivery"].get("reason")


def test_review_only_task_does_not_produce_delivery_package(client, session):
    """复核任务不产生交付包 —— 它的产出是复算结论。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    cids = _criteria(session, rv["requirement_version_id"])

    from packages.db.models import Task
    from packages.shared.core import new_id, now

    tid = new_id("task_")
    session.add(Task(task_id=tid, project_id=pid,
                     requirement_version_id=rv["requirement_version_id"],
                     key="STAGE9-REVIEW", title="独立复核任务",
                     status="submitted", priority=100, inputs={}, outputs={},
                     required_capabilities=[], allowed_tools=[],
                     allowed_data_levels=[], review_only=True,
                     owner_agent_id=COMM, producer_agent_id=COMM,
                     created_at=now(), updated_at=now()))
    session.commit()

    resp = client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                       json={"decision": "accepted", "results": _accepted(cids)})
    assert resp.status_code == 200, resp.text
    # 复核任务本身不会被二次复核到待签收的项目上
    assert "delivery" not in resp.json() or resp.json()["delivery"]["ok"] is False


def test_delivery_rejects_when_no_artifact_accepted(client, session):
    """空包不是交付物：没有已验收产物时组包必须被拒。"""
    from packages.shared.delivery import assemble_delivery
    from packages.shared.errors import ApiError

    pid = make_project(client)
    rv = make_requirement(client, pid)

    with pytest.raises(ApiError) as exc:
        assemble_delivery(session, pid, rv["requirement_version_id"])
    assert exc.value.code == "VALIDATION_FAILED"


def test_auto_review_path_also_triggers_delivery(client, session):
    """阶段7 的自动复核链路结束后，交付闭环同样自动触发。

    自动复核与人工复核共用 record_review，因此交付闭环对两条路都成立 ——
    否则 worker 自动复核产出的包就永远出不来。
    """
    from tests.test_stage7_independent_review import _produce_and_review

    result = _produce_and_review(session, client, key="REV-DELIVER")
    assert result is not None
    assert result["decision"] == "accepted"

    delivery = result.get("delivery") or {}
    assert delivery, "自动复核未触发交付闭环"
    assert delivery["ok"] is True, "自动交付未成功: %s" % delivery
    assert delivery["release_id"]

    from packages.db.models import Release
    from sqlalchemy import select

    release = session.execute(
        select(Release).where(Release.release_id == delivery["release_id"])
    ).scalar_one()
    assert release.status == "release.ready"


# ---------- 交付包装哪一份产物 ----------

def test_delivery_picks_terminal_task_artifact_not_last_written(client, session):
    """交付包装终点任务的产物，不是最后写入的版本。

    真实缺陷：同一需求版本下有基线扫描与去耦扫描两个产出方，产出
    **同名同类型**的产物（报告、曲线 CSV、曲线 PNG）。产物按「标题 +
    类型」归并成一个 Artifact 的多个版本，而 `current_version_id` 指向
    最后写入的那一个 —— 装进交付包的是基线轮的产物，报告里写的是
    「去耦未带来改善」。包本身复验全过，结论却是错的。

    这里造出同一现场：基线任务先写、去耦任务后写（因此
    current_version_id 指向去耦），但交付分析的终点任务依赖两者 ——
    交付包必须装「终点任务」那一轮的产物。
    """
    from packages.db.models import ArtifactVersion, ReleaseItem
    from packages.shared.delivery import assemble_delivery
    from sqlalchemy import select

    pid = make_project(client)
    rv = make_requirement(client, pid)
    rv_id = rv["requirement_version_id"]

    baseline_id, baseline_av = _seed_producer(
        session, pid, rv_id, key="RV1-baseline_scan", title="PDN分析报告",
        filename="baseline.csv", content=b"stage,baseline\n1,1601\n")
    decoupled_id, decoupled_av = _seed_producer(
        session, pid, rv_id, key="RV1-decoupled_scan", title="PDN分析报告",
        filename="decoupled.csv", content=b"stage,decoupled\n1,16.35\n")
    # 交付分析：链条最后一环，依赖前面两个产出方
    deliver_id, deliver_av = _seed_producer(
        session, pid, rv_id, key="RV1-deliver_analysis", title="PDN分析报告",
        filename="deliver.csv", content=b"stage,final\n1,16.35\n")
    _depend(session, deliver_id, baseline_id)
    _depend(session, deliver_id, decoupled_id)
    # 复核轮会在交付分析之后又写一版 —— 于是 current_version_id 指向
    # 的是上游复核轮，不是终点任务。真实缺陷正是装了这一个：包复验全过，
    # 报告结论却是基线轮的。
    _seed_producer(session, pid, rv_id, key="RV1-baseline_scan-REV-1",
                   title="PDN分析报告", filename="baseline_rev.csv",
                   content=b"stage,baseline\n1,1601\n", review_only=True)

    release = assemble_delivery(session, pid, rv_id)
    item = session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release.release_id)
        .order_by(ReleaseItem.entry_no).limit(1)).scalar_one()
    picked = session.get(ArtifactVersion, item.artifact_version_id)

    assert picked.artifact_version_id == deliver_av, \
        "交付包装的不是终点任务的产物: %s" % picked.artifact_version_id


def test_delivery_ignores_review_only_producer(client, session):
    """复核轮产出的版本不进交付包 —— 复算结论是判定依据，不是交付物。"""
    from packages.db.models import ArtifactVersion, ReleaseItem
    from packages.shared.delivery import assemble_delivery
    from sqlalchemy import select

    pid = make_project(client)
    rv = make_requirement(client, pid)
    rv_id = rv["requirement_version_id"]

    produce_id, produce_av = _seed_producer(
        session, pid, rv_id, key="RV1-produce", title="PDN分析报告",
        filename="produce.csv", content=b"stage,produce\n1,16.35\n")
    # 复核任务：同产物再写一版，但它是 review_only
    review_id, review_av = _seed_producer(
        session, pid, rv_id, key="RV1-produce-REV-1", title="PDN分析报告",
        filename="review.csv", content=b"stage,review\n1,16.35\n",
        review_only=True)

    release = assemble_delivery(session, pid, rv_id)
    item = session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release.release_id)
        .order_by(ReleaseItem.entry_no).limit(1)).scalar_one()
    picked = session.get(ArtifactVersion, item.artifact_version_id)

    assert picked.artifact_version_id == produce_av, \
        "交付包装了复核轮产物: %s" % picked.artifact_version_id


def test_delivery_rejected_when_chain_not_finished(client, session):
    """链条没走完就不组包 —— 交付给 CEO 的不能是半成品。

    终点任务还没通过复核时组包必须被拒：装进去的是中间环节的产物，
    结论未定。
    """
    from packages.shared.delivery import assemble_delivery
    from packages.shared.errors import ApiError

    pid = make_project(client)
    rv = make_requirement(client, pid)
    rv_id = rv["requirement_version_id"]

    upstream_id, _ = _seed_producer(
        session, pid, rv_id, key="RV1-upstream", title="PDN分析报告",
        filename="upstream.csv", content=b"stage,upstream\n1,1601\n")
    # 终点任务尚未验收
    deliver_id, _ = _seed_producer(
        session, pid, rv_id, key="RV1-deliver", title="PDN分析报告",
        filename="deliver.csv", content=b"stage,final\n1,16.35\n",
        status="submitted")
    _depend(session, deliver_id, upstream_id)

    with pytest.raises(ApiError) as exc:
        assemble_delivery(session, pid, rv_id)
    assert exc.value.code == "VALIDATION_FAILED"


def test_delivery_falls_back_to_accepted_producer_for_missing_artifact(
        client, session):
    """终点任务没产某件产物时，回落到其它已验收产出方的版本。

    交付包不该因为某个中间产物不是终点任务产的就缺一块。
    """
    from packages.db.models import ArtifactVersion, ReleaseItem
    from packages.shared.delivery import assemble_delivery
    from sqlalchemy import select

    pid = make_project(client)
    rv = make_requirement(client, pid)
    rv_id = rv["requirement_version_id"]

    upstream_id, upstream_av = _seed_producer(
        session, pid, rv_id, key="RV1-upstream", title="附属数据",
        filename="extra.csv", content=b"k,v\n1,2\n")
    deliver_id, _ = _seed_producer(
        session, pid, rv_id, key="RV1-deliver", title="PDN分析报告",
        filename="deliver.csv", content=b"stage,final\n1,16.35\n")
    _depend(session, deliver_id, upstream_id)

    release = assemble_delivery(session, pid, rv_id)
    items = session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release.release_id)
        .order_by(ReleaseItem.entry_no)).scalars().all()
    picked = {session.get(ArtifactVersion, i.artifact_version_id).artifact_version_id
              for i in items}
    assert upstream_av in picked, "终点任务未产出的产物被漏掉了"


# ---------- 工具成本入账 ----------

def test_tool_cost_charged_to_project_budget(client, session):
    """工具运行按资源×时长折算成本，计入 project.budget_used。"""
    from packages.db.models import Project
    from packages.shared.costing import estimate_tool_cost

    pid = make_project(client)
    rv = make_requirement(client, pid)
    _seed_artifact(session, pid, rv["requirement_version_id"])

    # 成本按工具登记的资源上限折算 —— 期望值从登记册取，不写死
    from packages.shared.costing import tool_resource_limits

    cpu, memory = tool_resource_limits(session, "tool_comm_sim")
    assert cpu > 0 and memory > 0, "工具未登记资源上限"
    expected = estimate_tool_cost(2000, cpu, memory)
    assert expected > 0, "工具成本折算为 0"

    from packages.shared.costing import charge_tool_run

    session.expire_all()
    before = float(session.get(Project, pid).budget_used or 0)
    charged = charge_tool_run(session, project_id=pid, tool_id="tool_comm_sim",
                              duration_ms=2000)
    assert charged == pytest.approx(expected)
    session.expire_all()
    after = float(session.get(Project, pid).budget_used or 0)
    assert after == pytest.approx(before + expected)


def test_tool_cost_zero_when_duration_missing(client, session):
    """运行没跑完（无 duration_ms）时不折算 —— 不把崩掉的运行算成免费。"""
    from packages.shared.costing import estimate_tool_cost

    assert estimate_tool_cost(None, 2, 2048) == 0.0
    assert estimate_tool_cost(0, 2, 2048) == 0.0


def test_tool_cost_scales_with_duration(client, session):
    """成本随占用时长线性增长。"""
    from packages.shared.costing import estimate_tool_cost

    short = estimate_tool_cost(1000, 1, 1024)
    long = estimate_tool_cost(2000, 1, 1024)
    assert long == pytest.approx(short * 2)


def test_tool_cost_charged_on_failed_run(client, session):
    """失败运行同样计费 —— 返工占用的 CPU 与内存是真花掉的。"""
    from packages.shared.costing import charge_tool_run
    from packages.db.models import Project

    pid = make_project(client)
    charged = charge_tool_run(session, project_id=pid,
                              tool_id="tool_comm_sim", duration_ms=3000)
    assert charged > 0
    session.expire_all()
    assert float(session.get(Project, pid).budget_used or 0) == pytest.approx(
        charged)


def test_budget_exceeded_suspends_jobs(client, session):
    """超限即发 project.budget_exceeded 并暂停在途作业。"""
    from packages.db.models import Job, Project, Task
    from packages.shared.core import new_id, now
    from packages.shared.ops import enforce_budget

    pid = make_project(client)
    rv = make_requirement(client, pid)
    project = session.get(Project, pid)
    project.budget_amount = 1.0
    project.budget_used = 0.9
    session.flush()

    tid = new_id("task_")
    session.add(Task(task_id=tid, project_id=pid,
                     requirement_version_id=rv["requirement_version_id"],
                     key="STAGE9-BUDGET", title="预算测试任务",
                     status="draft", priority=100, inputs={}, outputs={},
                     required_capabilities=[], allowed_tools=[],
                     allowed_data_levels=[], review_only=False,
                     owner_agent_id=COMM, producer_agent_id=COMM,
                     created_at=now(), updated_at=now()))
    session.flush()

    job = Job(job_id="job_stage9_budget", task_id=tid, state="pending",
              priority=100, attempt=0, max_attempts=3,
              not_before=now(), created_at=now(), updated_at=now())
    session.add(job)
    session.flush()

    result = enforce_budget(session, pid, projected=0.5)
    assert result["status"] == "exceeded"
    assert "job_stage9_budget" in result["suspended_jobs"]


# ---------- 观测接线 ----------

def test_project_detail_exposes_metrics(client, session):
    """项目详情带上项目级健康指标。"""
    pid = make_project(client)
    body = client.get("/api/v1/projects/%s" % pid, headers=as_(PM)).json()
    metrics = body["metrics"]
    for key in ("task_success_rate", "run_success_rate", "review_accept_rate",
                "release_ready_rate", "retry_rate", "avg_duration_ms"):
        assert key in metrics, "指标缺 %s" % key
    assert 0.0 <= metrics["task_success_rate"] <= 1.0


def test_scheduler_queue_exposes_observability(client, session):
    """调度队列端点带六项观测指标。"""
    pid = make_project(client)
    body = client.post("/api/v1/scheduler/queue", headers=as_(PM),
                       json={"project_id": pid}).json()
    obs = body["observability"]
    for key in ("queue", "load", "rejection_reasons", "wait_distribution",
                "preempt_timeout_count", "independence_rejection_count",
                "manual_override_count", "total_waiting", "total_blocked"):
        assert key in obs, "观测缺 %s" % key
    assert "metrics" in body
    assert "task_success_rate" in body["metrics"]


def test_observability_has_no_agent_level_success_rate(client, session):
    """观测不得成为对智能体的评价依据：不含 agent 维度的成功率。"""
    pid = make_project(client)
    body = client.post("/api/v1/scheduler/queue", headers=as_(PM),
                       json={"project_id": pid}).json()
    for entry in body["observability"]["load"]:
        assert "success_rate" not in entry, "人员维度出现成功率"


def test_project_metrics_reflect_actual_outcomes(client, session):
    """项目指标反映真实结果，不是恒零。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    _seed_artifact(session, pid, rv["requirement_version_id"])
    cids = _criteria(session, rv["requirement_version_id"])

    from packages.db.models import Task
    from sqlalchemy import select

    tid = session.execute(
        select(Task.task_id).where(Task.project_id == pid)
        .order_by(Task.created_at.desc()).limit(1)).scalar_one()
    client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                json={"decision": "accepted", "results": _accepted(cids)})

    metrics = client.get("/api/v1/projects/%s" % pid,
                          headers=as_(PM)).json()["metrics"]
    assert metrics["task_total"] >= 1
    assert metrics["task_accepted"] >= 1
    assert metrics["task_success_rate"] > 0.0
    assert metrics["release_total"] >= 1
    assert metrics["release_ready_rate"] > 0.0


# ---------- 契约门禁未被破坏 ----------

def test_no_new_endpoints_added(client):
    """本阶段不得新增端点：实现与 06 冻结契约仍逐项相等。"""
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
    assert len(ops) == 84, "端点数变了: %s" % len(ops)


def test_review_response_still_covers_contract_fields(client, session):
    """复核端点仍覆盖契约要求的全部响应字段。"""
    import json

    pid = make_project(client)
    rv = make_requirement(client, pid)
    _seed_artifact(session, pid, rv["requirement_version_id"])
    cids = _criteria(session, rv["requirement_version_id"])

    from packages.db.models import Task
    from sqlalchemy import select

    tid = session.execute(
        select(Task.task_id).where(Task.project_id == pid)
        .order_by(Task.created_at.desc()).limit(1)).scalar_one()

    body = client.post("/api/v1/tasks/%s/reviews" % tid, headers=as_(QA),
                       json={"decision": "accepted",
                             "results": _accepted(cids)}).json()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "packages", "contracts", "contract_data.json"),
              encoding="utf-8") as fh:
        data = json.load(fh)
    required = []
    for group in data["groups"]:
        for ep in group["endpoints"]:
            if ep["method"] == "POST" and ep["path"] == "/v1/tasks/{id}/reviews":
                required = [f["name"] for f in ep.get("response_fields") or []]
    assert required
    missing = [f for f in required if f not in body]
    assert not missing, "复核响应缺契约字段: %s" % missing


def test_delivery_repackages_when_artifacts_changed(client, session):
    """产物版本被顶替就得重新组包 —— 复用旧包会把过期结论交给 CEO。

    实测踩到的坑：第一次复核通过时终点任务还没跑完，包里装的是中间
    环节的产物；后来终点任务通过复核，它产出的报告才是该装的那一份。
    旧逻辑直接复用旧包，CEO 签收的是半成品的结论。
    """
    pid = make_project(client)
    rv = make_requirement(client, pid)
    rv_id = rv["requirement_version_id"]
    cids = _criteria(session, rv_id)

    # 中间环节与终点任务产同名同类型的产物 —— 归并成同一个 Artifact
    # 的多个版本，与真实现场一致。
    mid_id, _ = _seed_producer(
        session, pid, rv_id, key="RV1-mid", title="PDN 报告",
        filename="mid.csv", content=b"a,b\n1,2\n", status="submitted")
    deliver_id, _ = _seed_producer(
        session, pid, rv_id, key="RV1-deliver", title="PDN 报告",
        filename="final.csv", content=b"x,y\n1,1\n", status="submitted")
    _depend(session, deliver_id, mid_id)

    body = client.post("/api/v1/tasks/%s/reviews" % deliver_id, headers=as_(QA),
                       json={"decision": "accepted",
                             "results": _accepted(cids)}).json()
    assert body["delivery"]["ok"] is True
    first_release = body["delivery"]["release_id"]

    from packages.db.models import ReleaseItem
    from sqlalchemy import select

    def packed(release_id):
        return set(session.execute(
            select(ReleaseItem.artifact_version_id).where(
                ReleaseItem.release_id == release_id)).scalars())

    # 终点任务之后又产了一版：成为新的终点，包里那份已被顶替。
    newer_id, new_av = _seed_producer(
        session, pid, rv_id, key="RV1-deliver-v2", title="PDN 报告",
        filename="final_v2.csv", content=b"x,y\n2,2\n", status="submitted")
    _depend(session, newer_id, deliver_id)

    body2 = client.post("/api/v1/tasks/%s/reviews" % newer_id, headers=as_(QA),
                        json={"decision": "accepted",
                              "results": _accepted(cids)}).json()
    assert body2["delivery"]["ok"] is True
    second_release = body2["delivery"]["release_id"]
    assert second_release != first_release, "产物被顶替后不得复用旧包"
    assert new_av in packed(second_release), "新包必须装新版本"
