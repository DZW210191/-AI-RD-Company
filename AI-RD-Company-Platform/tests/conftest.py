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
from sqlalchemy import create_engine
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
    """内存库。StaticPool 保证同一连接，TestClient 线程与主线程共享。"""
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=eng)
    yield eng
    Base.metadata.drop_all(bind=eng)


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
