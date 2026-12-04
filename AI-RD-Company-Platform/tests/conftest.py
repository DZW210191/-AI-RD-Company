# -*- coding: utf-8 -*-
"""阶段1 集成测试的公共装置。

每例用例一套独立的内存 SQLite 库 + 种子数据，
通过 TestClient 走真实路由，请求头带 X-Actor-Id 标识主体。
"""
from __future__ import annotations

import os
import sys
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from packages.db.models import Base  # noqa: E402
from packages.db.seed import seed  # noqa: E402

# 主体标识（与种子数据一致）
CEO = "user:ceo"
PM = "agent:pm"
COMM = "agent:comm"
REVIEWER = "agent:reviewer"
AUDITOR = "auditor:trace"
SERVICE = "service:scheduler"


@pytest.fixture()
def engine():
    """内存库。StaticPool 保证同一连接，TestClient 线程与主线程共享。

    开启外键约束 —— 生产库（`packages/db/session.py`）对 SQLite 开了
    `PRAGMA foreign_keys=ON`，测试库不开就等于把「写了不存在的主体
    id」这类 bug 放过。答复澄清时的 `answered_by` 外键就是这么漏出去的：
    一次越权请求变成 500，而测试库一路绿灯。
    """
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(eng, "connect")
    def _fk_on(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(bind=eng)
    yield eng
    # 拆表要关外键：模型里有 FK 环（agent ↔ artifact ↔ department），
    # SQLite 不支持 ALTER，drop_all 排不出顺序时会漏拆残留表。
    with eng.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        Base.metadata.drop_all(bind=conn)
        conn.commit()


@pytest.fixture()
def session(engine) -> Iterator[Session]:
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    s = factory()
    seed(s)
    s.commit()
    yield s
    s.close()


@pytest.fixture()
def client(engine, session, monkeypatch) -> Iterator[TestClient]:
    """把应用绑到测试库。

    路由用 Depends(get_db) 绑定的是导入时刻的函数对象，
    因此改写模块属性无效，须用 FastAPI 的 dependency_overrides。
    """
    import packages.db.session as dbsession
    from apps.api.main import app

    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)

    def _get_db() -> Iterator[Session]:
        s = factory()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    monkeypatch.setattr(dbsession, "get_session_factory", lambda: factory)
    app.dependency_overrides[dbsession.get_db] = _get_db
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


def as_(actor_id: str) -> dict[str, str]:
    return {"X-Actor-Id": actor_id}


def body(resp) -> dict[str, Any]:
    return resp.json()


def code_of(resp) -> str:
    """错误响应的业务码。"""
    return resp.json().get("code", "")


def make_project(client: TestClient, actor: str = CEO) -> str:
    resp = client.post("/api/v1/projects", headers=as_(actor), json={
        "name": "集成测试项目",
        "domain": "通信工程",
        "target_os": "linux-x86_64",
        "budget": {"amount": 100000, "currency": "CNY"},
    })
    assert resp.status_code == 200, resp.text
    return resp.json()["project_id"]


def make_requirement(client: TestClient, project_id: str, actor: str = PM,
                     marker: str = "R1") -> dict[str, Any]:
    """冻结需求版本。13 文档规定 task.requirement_version_id 非空，
    因此任务必须挂在一个已冻结的需求版本上。

    一个项目只能有一个基线版本；后续版本须以 base_version 递推。
    """
    resp = client.post("/api/v1/projects/%s/requirements" % project_id,
                       headers=as_(actor), json={
                           "deliverables": [{"kind": "report", "name": "交付物"}],
                           "acceptance_criteria": [
                               {"criterion_key": marker + "-A", "expected": "1.0",
                                "procedure": "复算"},
                           ],
                           "intent_summary": marker,
                       })
    if resp.status_code == 409:
        # 已有基线版本，取回其标识
        detail = resp.json().get("details", {})
        base = detail.get("current")
        if base:
            return {"requirement_version_id": base, "version_no": 1}
    assert resp.status_code == 200, resp.text
    return resp.json()


def latest_requirement(client: TestClient, project_id: str,
                       actor: str = PM) -> dict[str, Any]:
    """取项目当前的需求版本标识（直查数据库，避开响应字段的取舍）。"""
    from packages.db.models import RequirementVersion
    from packages.db.session import get_session_factory
    from sqlalchemy import select

    with get_session_factory()() as s:
        rv = s.execute(
            select(RequirementVersion)
            .where(RequirementVersion.project_id == project_id)
            .order_by(RequirementVersion.version_no.desc()).limit(1)
        ).scalar_one_or_none()
        if rv is not None:
            return {"requirement_version_id": rv.requirement_version_id,
                    "version_no": rv.version_no}
    return make_requirement(client, project_id, actor)


def make_task(client: TestClient, project_id: str, actor: str = PM,
              key: str = "T-1", **overrides: Any) -> dict[str, Any]:
    rv = overrides.pop("requirement_version_id", None)
    if rv is None:
        rv = latest_requirement(client, project_id, actor)["requirement_version_id"]
    payload: dict[str, Any] = {
        "key": key,
        "title": "测试任务 " + key,
        "requirement_version_id": rv,
        "required_capabilities": [],
        "required_tools": [],
    }
    payload.update(overrides)
    resp = client.post("/api/v1/projects/%s/tasks" % project_id,
                       headers=as_(actor), json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    data["requirement_version_id"] = rv
    return data


def make_job(client: TestClient, task_id: str) -> str:
    """为任务建作业。走数据库直写，因为作业由派发落位产生。"""
    from packages.db.models import Job
    from packages.shared.core import new_id, now
    from packages.db.session import get_session_factory

    with get_session_factory()() as s:
        job = Job(job_id=new_id("job_"), task_id=task_id, state="pending",
                  priority=100, attempt=0, max_attempts=3,
                  not_before=now(), created_at=now(), updated_at=now())
        s.add(job)
        s.commit()
        return job.job_id


def seed_artifact_with_version(session: Session, project_id: str,
                               title: str = "误码率数据 CSV",
                               atype: str = "data",
                               created_by: str = PM,
                               role: str = "primary",
                               produced_by_run_id: str | None = None,
                               set_current: bool = True) -> tuple[str, str]:
    """建一个产物及其首个版本，返回 (artifact_id, artifact_version_id)。

    **插入顺序必须显式 flush**：artifact 与 artifact_version 之间存在外键环
    （artifact.current_version_id → artifact_version.artifact_version_id，
    artifact_version.artifact_id → artifact.artifact_id）。ORM 排不出这个环的
    插入顺序 —— 产物行与版本行在同一次 flush 里落库时，指针会先于被指的行，
    就是 FOREIGN KEY constraint failed。

    先 flush 产物行、再插版本行、最后设指针，三步分开才成立。
    """
    from packages.db.models import Artifact, ArtifactVersion
    from packages.shared.core import new_id, now

    aid = new_id("art_")
    av_id = new_id("av_")
    session.add(Artifact(artifact_id=aid, project_id=project_id, type=atype,
                          title=title, created_by=created_by,
                          current_version_id=None, created_at=now()))
    session.flush()
    session.add(ArtifactVersion(artifact_version_id=av_id, artifact_id=aid,
                                version_no=1, object_key="runs/x/ber.csv",
                                media_type="text/csv", role=role,
                                sha256="0" * 64, size_bytes=12,
                                data_level="internal",
                                produced_by_run_id=produced_by_run_id,
                                created_at=now()))
    session.flush()
    if set_current:
        artifact = session.get(Artifact, aid)
        artifact.current_version_id = av_id
        session.flush()
    return aid, av_id


def seed_task_and_job(session: Session, project_id: str | None = None,
                      key: str = "T-SEED") -> tuple[str, str]:
    """建一条真实任务与作业，返回 (task_id, job_id)。

    `run` 表的 task_id / job_id 有外键。写占位标识（如 "t_none"）
    在开了外键约束的测试库里就是违约 —— 而生产库本来就开着，
    测试库不开就等于把这类 bug 放过。

    任务必须挂在已冻结的需求版本上（13 文档：task.requirement_version_id
    非空），因此这里复用库里已有的需求版本，没有就现建一个项目并冻结。
    """
    from packages.db.models import Job, RequirementVersion, Task
    from packages.shared.core import new_id, now
    from sqlalchemy import select

    if project_id is None:
        rv = session.execute(
            select(RequirementVersion)
            .order_by(RequirementVersion.created_at.desc()).limit(1)
        ).scalars().first()
        if rv is None:
            pid = make_project_by_session(session)
            rv = freeze_requirement_by_session(session, pid)
        project_id = rv.project_id
    else:
        rv = session.execute(
            select(RequirementVersion)
            .where(RequirementVersion.project_id == project_id)
            .order_by(RequirementVersion.version_no.desc()).limit(1)
        ).scalars().first()
        if rv is None:
            rv = freeze_requirement_by_session(session, project_id)

    task_id = new_id("t_")
    session.add(Task(task_id=task_id, project_id=project_id,
                     requirement_version_id=rv.requirement_version_id,
                     key=key, title="夹具任务 " + key, status="ready",
                     priority=100, inputs=[], outputs=[], required_capabilities=[],
                     allowed_tools=[], allowed_data_levels=["public"],
                     review_only=False, block_reason=None, revision=1,
                     created_at=now(), updated_at=now()))
    session.flush()
    job_id = new_id("job_")
    session.add(Job(job_id=job_id, task_id=task_id, state="pending", priority=100,
                     attempt=0, max_attempts=3, not_before=now(),
                     created_at=now(), updated_at=now()))
    session.flush()
    return task_id, job_id


def make_project_by_session(session: Session) -> str:
    """不经 API 建一个项目（夹具用）。"""
    from packages.db.models import Project
    from packages.shared.core import new_id, now

    pid = new_id("p_")
    session.add(Project(project_id=pid, name="夹具项目", domain="通信工程",
                        target_os="linux-x86_64", status="planning",
                        budget_amount=0, budget_used=0, owner_org_id="org_1",
                        revision=1, created_by=CEO, created_at=now(), updated_at=now()))
    session.flush()
    return pid


def freeze_requirement_by_session(session: Session, project_id: str) -> Any:
    """不经 API 冻结一个需求版本（夹具用）。"""
    from packages.db.models import RequirementVersion
    from packages.shared.core import new_id, now

    rv = RequirementVersion(
        requirement_version_id=new_id("rv_"), project_id=project_id,
        version_no=1, base_version_id=None, intent_summary="夹具需求",
        deliverables=[], constraints={}, confidence_by_dimension={},
        assumptions={}, status="frozen", frozen_at=now(), created_at=now())
    session.add(rv)
    session.flush()
    return rv
