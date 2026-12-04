# -*- coding: utf-8 -*-
"""阶段 4：像素总部的服务端数据面 —— 快照、事件流与追溯。

覆盖 03「实时方案与性能」与 A07「2D 状态一致」在服务端侧的约束：
- 快照字段齐备，前端据此建立投影基线
- 事件流按 seq 增量推送，支持 Last-Event-ID 与 since_seq 断线续传
- 重连后重放的事件序列与快照游标一致
- 从任务能追溯到运行与证据

事件流端点是异步的；契约路由改写签名时必须保留异步性，
否则 FastAPI 会把它丢进线程池并拿到未 await 的协程。本文件即该回归的守门人。
"""
from __future__ import annotations

import json
import threading
import time

import pytest

from tests.conftest import CEO, PM, as_, make_project, make_requirement, make_task

ROOT = __import__("os").path.dirname(
    __import__("os").path.dirname(__import__("os").path.abspath(__file__)))


@pytest.fixture()
def sse_fast(monkeypatch):
    """把事件流的时间参数压到毫秒级，让流自然结束。

    事件流现在是一条长连接（回放存量事件后保持打开，直到最长存活时间到期），
    而 TestClient 会把响应体读完才返回，因此测试必须把存活时间压到极短，
    否则读取会一直挂住。
    """
    import apps.api.routers.projects as projects_router

    monkeypatch.setattr(projects_router, "SSE_MAX_DURATION_SECONDS", 0.4)
    monkeypatch.setattr(projects_router, "SSE_POLL_SECONDS", 0.02)
    monkeypatch.setattr(projects_router, "SSE_KEEPALIVE_SECONDS", 0.05)
    return projects_router


def _read_sse(client, project_id: str, **params) -> list[dict]:
    """读取事件流并解析出帧。"""
    with client.stream("GET", "/api/v1/projects/%s/events" % project_id,
                       headers=as_(PM), params=params) as resp:
        assert resp.status_code == 200, resp.status_code
        raw = "".join(chunk for chunk in resp.iter_text())
    return _parse_frames(raw)


def _parse_frames(raw: str) -> list[dict]:
    frames = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        frame = {"id": None, "event": None, "data": None}
        for line in block.splitlines():
            if line.startswith("id: "):
                frame["id"] = int(line[4:])
            elif line.startswith("event: "):
                frame["event"] = line[7:]
            elif line.startswith("data: "):
                frame["data"] = json.loads(line[6:])
        if frame["data"] is not None:
            frames.append(frame)
    return frames


def test_snapshot_has_projection_baseline_fields(client):
    """快照字段与前端投影基线一致：任务、阻塞、预算、游标。"""
    pid = make_project(client)
    make_requirement(client, pid)
    resp = client.get("/api/v1/projects/%s/snapshot" % pid, headers=as_(PM))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    for field in ("project_id", "status", "revision", "tasks", "blockers",
                  "budget", "event_cursor", "server_time"):
        assert field in body, "快照缺字段: " + field
    assert isinstance(body["tasks"], list)
    assert isinstance(body["budget"], dict)
    assert "amount" in body["budget"] and "used" in body["budget"]
    # 游标可解析为整数，前端据此做断线续传
    assert int(body["event_cursor"]) >= 0


def test_snapshot_task_items_carry_owner_and_revision(client):
    """任务项带 owner_id 与 revision —— 投影层据此派生状态与并行数。"""
    pid = make_project(client)
    rv = make_requirement(client, pid)
    make_task(client, pid, key="T-SNAP", requirement_version_id=rv["requirement_version_id"])
    body = client.get("/api/v1/projects/%s/snapshot" % pid,
                      headers=as_(PM)).json()
    items = [t for t in body["tasks"] if t["key"] == "T-SNAP"]
    assert len(items) == 1
    item = items[0]
    for field in ("task_id", "key", "title", "status", "owner_id", "revision"):
        assert field in item, "快照任务项缺字段: " + field


def test_event_stream_streams_instead_of_buffering(client, sse_fast):
    """事件流必须真的流式返回 —— 异步端点被改成同步会退化成空响应。"""
    pid = make_project(client)
    make_requirement(client, pid)
    make_task(client, pid, key="T-SSE")
    frames = _read_sse(client, pid, since_seq=0)
    assert frames, "事件流未返回任何事件帧"
    # 帧格式：id 为 seq，event 为事件类型，data 为事件体
    first = frames[0]
    assert isinstance(first["id"], int)
    assert first["event"]
    assert first["data"]["seq"] == first["id"]
    assert first["data"]["type"] == first["event"]
    assert "actor_id" in first["data"] and "payload" in first["data"]


def test_event_stream_stays_open_and_keeps_alive(client, sse_fast):
    """流回放完存量事件后必须保持打开，并周期发心跳。

    一次性返回的流会让 EventSource 立刻收到 EOF 并进入重连循环，
    顶栏永远显示「连接异常」。本例断言流没有提前结束，且有 keepalive 帧。
    """
    pid = make_project(client)
    make_requirement(client, pid)
    make_task(client, pid, key="T-KEEPALIVE")

    started = time.time()
    with client.stream("GET", "/api/v1/projects/%s/events" % pid,
                       headers=as_(PM), params={"since_seq": 0}) as resp:
        assert resp.status_code == 200
        raw = "".join(chunk for chunk in resp.iter_text())
    elapsed = time.time() - started

    # 流在最长存活时间后才结束 —— 说明它在此之前一直保持着，
    # 而不是回放完存量事件就立刻 EOF。
    assert raw.count(": keepalive") >= 2, "长连接没有持续发心跳帧"
    assert elapsed >= 0.3, "流提前结束，未保持长连接（耗时 %.3fs）" % elapsed


def test_event_stream_pushes_new_events_while_open(client, sse_fast):
    """流打开期间产生的新事件必须被推送，而不是只回放存量。"""
    pid = make_project(client)
    make_requirement(client, pid)

    frames: list[dict] = []

    def _reader():
        with client.stream("GET", "/api/v1/projects/%s/events" % pid,
                           headers=as_(PM), params={"since_seq": 0}) as resp:
            raw = "".join(chunk for chunk in resp.iter_text())
        frames.extend(_parse_frames(raw))

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    # 等流建好并完成存量回放
    time.sleep(0.15)
    make_task(client, pid, key="T-LIVE")
    t.join(timeout=10)
    assert not t.is_alive(), "事件流没有结束"

    keys = {f["event"] for f in frames}
    assert "task.created" in keys, "开流期间的新事件没有被推送"
    assert max(f["id"] for f in frames) >= len(frames)


def test_event_stream_resumes_from_cursor(client, sse_fast):
    """断线重连：since_seq 之后的事件才推送，前面的不重复。"""
    pid = make_project(client)
    make_requirement(client, pid)
    make_task(client, pid, key="T-RESUME")

    all_frames = _read_sse(client, pid, since_seq=0)
    assert len(all_frames) >= 2
    cut = all_frames[0]["id"]
    resumed = _read_sse(client, pid, since_seq=cut)
    assert resumed
    assert min(f["id"] for f in resumed) > cut, "since_seq 未生效，重复推送了旧事件"


def test_event_stream_accepts_last_event_id_header(client, sse_fast):
    """Last-Event-ID 与 since_seq 等价 —— 前端两种断线方式都支持。"""
    pid = make_project(client)
    make_requirement(client, pid)
    make_task(client, pid, key="T-LEI")

    all_frames = _read_sse(client, pid, since_seq=0)
    cut = all_frames[0]["id"]
    with client.stream("GET", "/api/v1/projects/%s/events" % pid,
                       headers={**as_(PM), "Last-Event-ID": str(cut)}) as resp:
        assert resp.status_code == 200
        raw = "".join(chunk for chunk in resp.iter_text())
    ids = [int(line[4:]) for line in raw.splitlines() if line.startswith("id: ")]
    assert ids and min(ids) > cut


def test_replay_ends_at_snapshot_cursor(client, sse_fast):
    """A07：重连后重放的事件序列与快照游标一致。"""
    pid = make_project(client)
    make_requirement(client, pid)
    make_task(client, pid, key="T-CURSOR")

    frames = _read_sse(client, pid, since_seq=0)
    cursor = int(client.get("/api/v1/projects/%s/snapshot" % pid,
                            headers=as_(PM)).json()["event_cursor"])
    assert max(f["id"] for f in frames) == cursor


def test_task_traces_to_run_and_evidence(client, session):
    """状态 → 原始任务 → 运行 → 证据的追溯链在服务端成立。"""
    from packages.db.models import Artifact, ArtifactVersion, Evidence, Run
    from packages.shared.core import new_id, now
    from sqlalchemy import select

    pid = make_project(client)
    rv = make_requirement(client, pid)
    task = make_task(client, pid, key="T-TRACE",
                     requirement_version_id=rv["requirement_version_id"])

    task_id = task["task_id"]
    run_id = new_id("run_")
    with session:
        session.add(Run(run_id=run_id, task_id=task_id, job_id=None, attempt=1,
                         tool_id="tool_comm_sim", tool_version="1.0.0",
                         tool_version_id="tv_comm_sim", runtime_digest="sha256:x",
                         rng_algorithm="PCG64", seed=20260101, input_digests=[],
                         exit_code=0, output_refs=[], validation_results=[],
                         started_at=now(), finished_at=now(), created_at=now()))
        art = Artifact(artifact_id=new_id("art_"), project_id=pid, type="data",
                       title="误码率数据", created_by="agent:comm", created_at=now())
        session.add(art)
        session.flush()
        av_id = new_id("av_")
        session.add(ArtifactVersion(artifact_version_id=av_id,
                                    artifact_id=art.artifact_id, version_no=1,
                                    object_key="runs/x/ber.csv", media_type="text/csv",
                                    role="output", sha256="sha256:abc", size_bytes=10,
                                    data_level="internal", produced_by_run_id=run_id,
                                    created_at=now()))
        session.add(Evidence(evidence_id=new_id("ev_"), project_id=pid,
                             run_id=run_id, criterion_id=None, kind="artifact",
                             digest="sha256:abc", source_ref="runs/x/ber.csv",
                             artifact_version_id=av_id, created_at=now()))
        session.commit()

    detail = client.get("/api/v1/tasks/%s" % task_id, headers=as_(PM)).json()
    assert detail["task_id"] == task_id

    runs = client.get("/api/v1/tasks/%s/runs" % task_id, headers=as_(PM)).json()
    assert any(r["run_id"] == run_id for r in (runs.get("items") or []))

    run = client.get("/api/v1/runs/%s" % run_id, headers=as_(PM)).json()
    assert run["run_id"] == run_id
    binding = run["repro_binding"]
    for field in ("rng_algorithm", "seed", "image_digest",
                  "toolchain_lock_sha256", "thread_count", "float_mode"):
        assert field in binding, "复现绑定缺要素: " + field

    evidence = client.get("/api/v1/runs/%s/evidence" % run_id,
                           headers=as_(PM)).json()
    items = evidence.get("items") or []
    assert items, "运行无证据登记"
    for field in ("evidence_id", "kind", "digest", "source_ref", "registered_at"):
        assert field in items[0], "证据缺字段: " + field


def test_artifact_versions_expose_version_and_creator(client, session):
    """产物版本带 version_id 与 created_by —— 前端列表视图据此呈现。"""
    from packages.db.models import Artifact, ArtifactVersion
    from packages.shared.core import new_id, now

    pid = make_project(client)
    with session:
        art = Artifact(artifact_id=new_id("art_"), project_id=pid, type="data",
                       title="误码率数据", created_by="agent:comm", created_at=now())
        session.add(art)
        session.flush()
        av_id = new_id("av_")
        session.add(ArtifactVersion(artifact_version_id=av_id,
                                    artifact_id=art.artifact_id, version_no=1,
                                    object_key="runs/x/ber.csv", media_type="text/csv",
                                    role="output", sha256="sha256:abc", size_bytes=10,
                                    data_level="internal", produced_by_run_id=None,
                                    created_at=now()))
        # 版本行必须先落库，再设当前版本指针：artifact 与 artifact_version
        # 之间存在外键环（artifact.current_version_id → artifact_version，
        # artifact_version.artifact_id → artifact）。同一次 flush 里排不出
        # 插入顺序，指针先于版本行写入就是 FOREIGN KEY constraint failed。
        session.flush()
        art.current_version_id = av_id
        session.commit()
        artifact_id = art.artifact_id

    listing = client.get("/api/v1/artifacts", headers=as_(CEO),
                         params={"project_id": pid}).json()
    assert listing["items"], "产物列表为空"
    assert "name" in listing["items"][0], "产物列表缺 name"

    detail = client.get("/api/v1/artifacts/%s" % artifact_id,
                        headers=as_(CEO)).json()
    versions = detail["versions"]
    assert versions
    for field in ("version_id", "version_no", "created_by", "sha256",
                  "size_bytes", "data_level"):
        assert field in versions[0], "产物版本缺字段: " + field
    assert detail["latest_version_id"] == versions[0]["version_id"]
