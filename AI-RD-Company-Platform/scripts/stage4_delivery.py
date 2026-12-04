# -*- coding: utf-8 -*-
"""阶段 4 端到端：像素总部追溯 → 交付包冻结 → 清洁环境复验 → CEO 签收。

走真实链路，不打桩：
  建项目 → 冻结需求 → 建任务（required_tools=tool_comm_sim）→ 落位建作业
  → Worker 领取 → 子进程真实跑 BPSK/AWGN → 提交运行 → 产物与证据登记
  → 独立复核人提交结论 → 组装真实交付包 ZIP → 独立复验人按 ZIP 哈希复验
  → CEO 签收 → 改动产出新版本并重新组包（历史保留）。

同时输出阶段 4 三项验收编号的实测判定：
  A07 2D 状态一致：页面能从状态跳到原始任务；断线重连后与快照一致
  A08 交付包可用：目标环境中能解压、打开、运行或导入，并能按照说明复验
  A09 签收可追踪：CEO 签收精确版本；改动产生新版本且保留历史

用法:
  python -m scripts.stage4_delivery        跑完整交付闭环
  python -m scripts.stage4_delivery --keep-dir   保留本次生成的目录
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
import tempfile

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CEO = "user:ceo"
PM = "agent:pm"
COMM = "agent:comm"
REVIEWER = "agent:reviewer"
AUDITOR = "auditor:trace"

# 与阶段 3 首单同一份仿真参数，保证交付包里的数据可复现。
SIM_PARAMS = {
    "modulations": ["BPSK"],
    "snr_db": [0, 2, 4, 6, 8],
    "n_samples": 200000,
    "seed": 20260101,
    "noise_model": "awgn",
    "rng_algorithm": "PCG64",
    "ebn0_convention": "Es = 1（每比特1符号），噪声方差按每复符号归一 = 1/(2*Eb/N0)",
    "q_function_convention": "Q(x) = 0.5*erfc(x/sqrt(2))，BPSK 理论误码率 = 0.5*erfc(sqrt(Eb/N0))",
    "output_formats": ["csv", "png", "json"],
}


def _hdr(actor: str) -> dict:
    return {"X-Actor-Id": actor}


def _out(title: str, obj) -> None:
    print("\n=== %s ===" % title)
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _build_client(db_url: str):
    """把应用绑到指定数据库。"""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from apps.api.main import app
    import packages.db.session as dbsession
    from packages.db.models import Base
    from packages.db.seed import seed

    eng = create_engine(db_url,
                        connect_args={"check_same_thread": False},
                        poolclass=StaticPool, future=True)
    Base.metadata.create_all(bind=eng)
    factory = sessionmaker(bind=eng, expire_on_commit=False, future=True)
    with factory() as s:
        seed(s)
        s.commit()

    def _get_db():
        s = factory()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    app.dependency_overrides[dbsession.get_db] = _get_db
    return TestClient(app), factory


def _job_id_of(factory, task_id: str) -> str:
    from packages.db.models import Job
    from sqlalchemy import select

    with factory() as s:
        job = s.execute(
            select(Job).where(Job.task_id == task_id)
            .order_by(Job.created_at.desc()).limit(1)).scalar_one_or_none()
        if job is None:
            raise SystemExit("任务无对应作业: " + task_id)
        return job.job_id


def _run_real_simulation(client, factory, project_id: str,
                         requirement_version_id: str, key: str,
                         title: str) -> dict:
    """建任务 → 落位 → 真实执行 → 推进到 submitted → 复核结论。

    返回运行记录、产物版本与复核结论，供组装交付包使用。
    """
    from packages.adapters.worker import Worker
    from packages.db.models import Task
    from packages.shared.projects import transition_task
    from packages.shared.scheduler import dispatch_and_place

    resp = client.post("/api/v1/projects/%s/tasks" % project_id,
                       headers=_hdr(PM), json={
                           "key": key,
                           "title": title,
                           "requirement_version_id": requirement_version_id,
                           "required_capabilities": [],
                           "required_tools": ["tool_comm_sim"],
                           "required_data_level": "internal",
                           "producer_agent_id": COMM,
                           "inputs": [SIM_PARAMS],
                           "outputs": ["miscode_data_csv", "ber_curve_png"],
                       })
    resp.raise_for_status()
    task_id = resp.json()["task_id"]

    with factory() as s:
        result = dispatch_and_place(s, task_id, actor_id="service:scheduler",
                                    required_tool_id="tool_comm_sim")
        s.commit()
    if not result.dispatched:
        raise SystemExit("调度未落位: " + str(result.reason_code))

    worker = Worker(worker_id="toolrunner-stage4")
    with factory() as s:
        wr = worker.run_job(s, job_id=_job_id_of(factory, task_id))
        s.commit()
    _out("真实运行", {"status": wr.status, "run_id": wr.run_id,
                       "exit_code": wr.exit_code,
                       "failure_reason": wr.failure_reason,
                       "output_refs": [r.get("ref") for r in wr.output_refs],
                       "evidence_ids": wr.evidence_ids})
    if wr.status != "completed":
        raise SystemExit("真实运行未成功: %s / %s" % (wr.status, wr.error))

    # 任务状态由作业侧自动推进（领作业 → running，运行结束 → submitted）。
    # 这里只做兜底：worker 若未推进到位才手工补一步。已到目标态或已越过
    # 目标态就跳过 —— 重复迁移 submitted → running 会被状态机判为非法。
    order = ["draft", "blocked", "ready", "queued", "running", "submitted",
             "accepted"]
    with factory() as s:
        for to_status in ("running", "submitted"):
            task = s.get(Task, task_id)
            if order.index(task.status) >= order.index(to_status):
                continue
            task = transition_task(session=s, task_id=task_id,
                                   to_status=to_status,
                                   expected_revision=task.revision,
                                   actor_id="service:scheduler")
        s.commit()

    # 产物版本：交付包的每一项都指向一个真实产物版本。
    resp = client.get("/api/v1/artifacts", headers=_hdr(PM),
                      params={"project_id": project_id})
    resp.raise_for_status()
    artifact_versions = []
    for art in resp.json().get("items") or []:
        detail = client.get("/api/v1/artifacts/%s" % art["artifact_id"],
                            headers=_hdr(PM))
        detail.raise_for_status()
        versions = detail.json().get("versions") or []
        if not versions:
            continue
        av = versions[0]
        artifact_versions.append({
            "artifact_version_id": av["version_id"],
            "role": "data" if av.get("media_type") == "text/csv" else "report",
            "media_type": av.get("media_type") or "application/octet-stream",
            "title": art.get("name") or "",
        })

    # 独立复核人提交结论。
    resp = client.get("/api/v1/requirements/%s" % requirement_version_id,
                      headers=_hdr(PM))
    resp.raise_for_status()
    criteria = resp.json()["acceptance_criteria"]
    resp = client.post("/api/v1/tasks/%s/reviews" % task_id,
                       headers=_hdr(REVIEWER), json={
                           "decision": "accepted",
                           "requirement_version": requirement_version_id,
                           "results": [{"criterion_id": c["criterion_id"],
                                        "status": "passed",
                                        "expected": c.get("expected") or "",
                                        "actual": "accepted"}
                                       for c in criteria],
                           "artifact_versions": [r.get("ref")
                                                 for r in wr.output_refs],
                       })
    resp.raise_for_status()
    _out("任务复核结论", resp.json())

    return {"task_id": task_id, "run_id": wr.run_id,
            "output_refs": wr.output_refs,
            "evidence_ids": wr.evidence_ids,
            "artifact_versions": artifact_versions,
            "criteria": criteria}


def _download_bundle(client, release_id: str, target_dir: str) -> tuple[str, dict]:
    """按下载凭据取回交付包 —— 复验方拿到的是「下载后的同一个包」。"""
    resp = client.get("/api/v1/releases/%s/bundle" % release_id,
                      headers=_hdr(AUDITOR))
    resp.raise_for_status()
    bundle = resp.json()

    resp = client.get(bundle["download_url"], headers=_hdr(AUDITOR))
    resp.raise_for_status()
    zip_path = os.path.join(target_dir, "delivery.zip")
    with open(zip_path, "wb") as fh:
        fh.write(resp.content)
    return zip_path, bundle


def _clean_room_verify(zip_path: str, expected_zip_sha256: str,
                       manifest: dict) -> dict:
    """在独立目录里复验下载到的包：解压、逐条核对哈希、核对锁文件。"""
    from packages.shared.bundler import verify_bundle_zip

    return verify_bundle_zip(zip_path, expected_zip_sha256, manifest)


def _open_bundle_entries(zip_path: str) -> dict:
    """模拟复验方「打开」包内文件：README 可解析、CSV 可读、manifest 可解析。"""
    import csv
    import io
    import zipfile

    import docx

    out: dict = {"readme_opened": False, "csv_rows": 0,
                 "manifest_parsed": False, "lock_present": False,
                 "package_dirs": []}
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        out["package_dirs"] = sorted(
            n[:-1] for n in names if n.endswith("/"))
        man = json.loads(zf.read("manifest.json").decode("utf-8"))
        out["manifest_parsed"] = isinstance(man, dict) and "entries" in man
        # README.docx 能被 Word 解析器打开
        doc = docx.Document(io.BytesIO(zf.read("README.docx")))
        out["readme_opened"] = len(doc.paragraphs) > 0
        # 产物 CSV 能被表格工具导入
        for name in names:
            if name.startswith("data/") and name.endswith(".csv"):
                rows = list(csv.reader(
                    io.StringIO(zf.read(name).decode("utf-8"))))
                out["csv_rows"] = len(rows)
                break
        # 依赖锁文件存在
        out["lock_present"] = any(n.endswith("toolchain.lock")
                                  for n in names)
    return out


def run_stage4(client, factory, work_dir: str) -> dict:
    """跑完整交付闭环，返回验收记录。"""
    from sqlalchemy import select

    from packages.db.models import AcceptanceCriterion, Release, Signoff

    report: dict = {"A07": {}, "A08": {}, "A09": {}}

    # ---- 1. 建项目、冻结需求 ----
    resp = client.post("/api/v1/projects", headers=_hdr(CEO), json={
        "name": "阶段4：交付包冻结与独立复核签收",
        "domain": "通信工程",
        "target_os": "linux-x86_64",
        "budget": {"amount": 200000, "currency": "CNY"},
    })
    resp.raise_for_status()
    project_id = resp.json()["project_id"]

    resp = client.post("/api/v1/projects/%s/requirements" % project_id,
                       headers=_hdr(PM), json={
                           "deliverables": [
                               {"kind": "data", "name": "误码率数据 CSV"},
                               {"kind": "figure", "name": "误码率曲线 PNG"},
                           ],
                           "acceptance_criteria": [
                               {"criterion_key": "STAGE4-A",
                                "expected": "实测误码率落在理论值登记容差内",
                                "procedure": "Wilson 区间 99% 双向判定"},
                               {"criterion_key": "STAGE4-B",
                                "expected": "交付包可在清洁环境解压并按说明复验",
                                "procedure": "解压后逐条核对条目哈希"},
                           ],
                           "intent_summary": "数字基带链路误码性能评估与交付",
                       })
    resp.raise_for_status()
    requirement_version_id = resp.json()["requirement_version_id"]

    resp = client.get("/api/v1/requirements/%s" % requirement_version_id,
                      headers=_hdr(PM))
    resp.raise_for_status()
    criteria = resp.json()["acceptance_criteria"]
    _out("需求冻结", {"project_id": project_id,
                       "requirement_version_id": requirement_version_id,
                       "criteria": [c["criterion_id"] for c in criteria]})

    # ---- 2. 真实运行并产出 ----
    sim = _run_real_simulation(client, factory, project_id,
                               requirement_version_id,
                               "STAGE4-SIM-1",
                               "BPSK 基带链路误码率仿真与判定")
    if not sim["artifact_versions"]:
        raise SystemExit("真实运行未登记任何产物版本")

    # ---- 3. A07：状态可追溯 + 重连一致 ----
    report["A07"] = _check_a07(client, project_id, sim)

    # ---- 4. 组装交付包并冻结 ----
    resp = client.post("/api/v1/releases", headers=_hdr(REVIEWER), json={
        "project_id": project_id,
        "requirement_version": requirement_version_id,
        "items": sim["artifact_versions"],
        "target_os": "linux-x86_64",
        "delivery_format": ["zip"],
    })
    resp.raise_for_status()
    release = resp.json()
    _out("交付包冻结", release)

    # ---- 5. 清洁环境下载并复验（A08）----
    clean_dir = os.path.join(work_dir, "clean-room")
    os.makedirs(clean_dir, exist_ok=True)
    zip_path, bundle = _download_bundle(client, release["release_id"],
                                        clean_dir)
    _out("清洁环境下载", {"zip_path": zip_path,
                          "zip_sha256": bundle["zip_sha256"],
                          "manifest_entries": len(
                              bundle["manifest"].get("entries") or [])})

    verify = _clean_room_verify(zip_path, bundle["zip_sha256"],
                                bundle["manifest"])
    opened = _open_bundle_entries(zip_path)
    _out("清洁环境复验", {"verify": verify, "opened": opened})

    a08_ok = bool(
        verify.get("zip_sha256") == bundle["zip_sha256"]
        and verify.get("entry_count", 0) > 0
        and opened["readme_opened"]
        and opened["manifest_parsed"]
        and opened["csv_rows"] > 0
        and opened["lock_present"]
        and set(opened["package_dirs"]) == {"report", "design", "src",
                                            "data", "tests"})

    # ---- 6. 独立复验人登记复验（绑定下载到的同一个包的哈希）----
    resp = client.post("/api/v1/releases/%s/verify" % release["release_id"],
                       headers=_hdr(REVIEWER), json={
                           "zip_sha256": bundle["zip_sha256"],
                           "target_environment": "clean-room-01",
                           "results": [{"criterion_id": c["criterion_id"],
                                        "expected": c.get("expected") or "",
                                        "actual": "复验通过",
                                        "status": "accepted"}
                                       for c in criteria],
                       })
    resp.raise_for_status()
    verified = resp.json()
    _out("复验登记", verified)
    if not verified["verified"]:
        raise SystemExit("复验未通过: " + str(verified["failed_criterion_ids"]))

    # ---- 7. CEO 签收精确版本 ----
    resp = client.post("/api/v1/releases/%s/signoff" % release["release_id"],
                       headers=_hdr(CEO), json={
                           "decision": "accepted",
                           "reason": "交付包已在清洁环境复验通过，签收该冻结版本",
                       })
    resp.raise_for_status()
    signoff = resp.json()
    _out("CEO 签收", signoff)

    resp = client.get("/api/v1/releases/%s" % release["release_id"],
                      headers=_hdr(AUDITOR))
    resp.raise_for_status()
    detail = resp.json()
    signed_zip_sha256 = detail["zip_sha256"]
    signed_status = detail["status"]

    # ---- 8. A09：改动产生新版本且保留历史 ----
    resp = client.get("/api/v1/artifacts", headers=_hdr(PM),
                      params={"project_id": project_id})
    resp.raise_for_status()
    first_artifact = resp.json()["items"][0]
    detail = client.get("/api/v1/artifacts/%s" % first_artifact["artifact_id"],
                        headers=_hdr(PM)).json()
    base_av = detail["versions"][0]

    # 改动产出：同一产物的第二个版本
    new_av_id = _append_artifact_version(client, factory, project_id,
                                         requirement_version_id, sim,
                                         first_artifact, base_av)
    resp = client.post("/api/v1/releases", headers=_hdr(REVIEWER), json={
        "project_id": project_id,
        "requirement_version": requirement_version_id,
        "items": [{"artifact_version_id": new_av_id, "role": "data",
                   "media_type": "text/csv"}],
        "target_os": "linux-x86_64",
        "delivery_format": ["zip"],
    })
    resp.raise_for_status()
    second = resp.json()
    _out("改动后新版本", second)

    with factory() as s:
        old = s.get(Release, release["release_id"])
        old_status = old.status
        old_zip = old.zip_sha256
        so = s.execute(
            select(Signoff).where(Signoff.release_id == release["release_id"])
            .order_by(Signoff.signed_at.desc()).limit(1)).scalar_one_or_none()
        so_decision = so.decision if so is not None else None

    a09_ok = bool(
        second["release_id"] != release["release_id"]
        and second["zip_sha256"] != release["zip_sha256"]
        and old_status == "signed"
        and old_zip == signed_zip_sha256
        and so_decision == "accepted")

    report["A08"] = {
        "criterion": "交付包可用：目标环境中能解压、打开、运行或导入，并按说明复验",
        "release_id": release["release_id"],
        "zip_sha256": bundle["zip_sha256"],
        "zip_hash_matches": verify.get("zip_sha256") == bundle["zip_sha256"],
        "entry_count": verify.get("entry_count", 0),
        "package_dirs": opened["package_dirs"],
        "readme_opened": opened["readme_opened"],
        "manifest_parsed": opened["manifest_parsed"],
        "csv_rows": opened["csv_rows"],
        "lock_present": opened["lock_present"],
        "verified": verified["verified"],
        "passed": a08_ok,
    }
    report["A09"] = {
        "criterion": "签收可追踪：CEO 签收精确版本；改动产生新版本且保留历史",
        "signed_release_id": release["release_id"],
        "signed_zip_sha256": signed_zip_sha256,
        "signed_status": signed_status,
        "signoff_decision": so_decision,
        "new_release_id": second["release_id"],
        "new_zip_sha256": second["zip_sha256"],
        "history_kept": old_status == "signed" and old_zip == signed_zip_sha256,
        "passed": a09_ok,
    }
    return report


def _check_a07(client, project_id: str, sim: dict) -> dict:
    """A07：页面能从状态跳到原始任务；断线重连后与快照一致。

    「重连后一致」在服务端侧核对：事件流从头重放（since_seq=0）得到的
    事件集合与快照游标一致，且快照里的任务集合与真实库内任务一致。
    前端侧的等价视图由 apps/web 的投影测试覆盖。
    """
    resp = client.get("/api/v1/projects/%s/snapshot" % project_id,
                      headers=_hdr(PM))
    resp.raise_for_status()
    snapshot = resp.json()

    # 状态 → 原始任务：快照里的任务能查到任务详情与运行记录
    task_ids = [t["task_id"] for t in snapshot["tasks"]]
    task_detail = client.get("/api/v1/tasks/%s" % sim["task_id"],
                             headers=_hdr(PM)).json()
    runs = client.get("/api/v1/tasks/%s/runs" % sim["task_id"],
                      headers=_hdr(PM)).json()

    # 断线重连：SSE 带 since_seq=0 全量重放，读到的事件与快照游标对齐。
    # 事件流是长连接，回放完存量事件后仍保持打开，必须临时压短存活时间，
    # 否则读取会一直挂住。
    import apps.api.routers.projects as projects_router

    saved = (projects_router.SSE_MAX_DURATION_SECONDS,
             projects_router.SSE_POLL_SECONDS,
             projects_router.SSE_KEEPALIVE_SECONDS)
    projects_router.SSE_MAX_DURATION_SECONDS = 0.4
    projects_router.SSE_POLL_SECONDS = 0.02
    projects_router.SSE_KEEPALIVE_SECONDS = 0.05
    try:
        with client.stream("GET", "/api/v1/projects/%s/events" % project_id,
                           headers=_hdr(PM),
                           params={"since_seq": 0}) as resp:
            raw = "".join(chunk for chunk in resp.iter_text())
    finally:
        (projects_router.SSE_MAX_DURATION_SECONDS,
         projects_router.SSE_POLL_SECONDS,
         projects_router.SSE_KEEPALIVE_SECONDS) = saved
    replay_seqs = [int(line.split(":", 1)[1]) for line in raw.splitlines()
                   if line.startswith("id:")]
    cursor = int(snapshot["event_cursor"])

    ok = bool(
        sim["task_id"] in task_ids
        and task_detail.get("task_id") == sim["task_id"]
        and any(r.get("run_id") == sim["run_id"]
                for r in (runs.get("items") or []))
        and replay_seqs
        and max(replay_seqs) == cursor)

    return {
        "criterion": "2D 状态一致：能从状态跳到原始任务；重连后与快照一致",
        "snapshot_tasks": len(task_ids),
        "snapshot_event_cursor": cursor,
        "replay_max_seq": max(replay_seqs) if replay_seqs else None,
        "replay_event_count": len(replay_seqs),
        "task_id": sim["task_id"],
        "run_id": sim["run_id"],
        "task_detail_found": task_detail.get("task_id") == sim["task_id"],
        "run_traceable": any(r.get("run_id") == sim["run_id"]
                             for r in (runs.get("items") or [])),
        "passed": ok,
    }


def _append_artifact_version(client, factory, project_id: str,
                             requirement_version_id: str, sim: dict,
                             artifact: dict, base_av: dict) -> str:
    """给同一产物追加一个版本（模拟改动产出）。"""
    from packages.db.models import Artifact, ArtifactVersion
    from packages.shared.core import new_id, now, settings

    content = b"snr_db,ber,changed\n0,0.1005,1\n2,0.0242,1\n4,0.0061,1\n"
    rel = os.path.join("runs", "stage4", "ber_changed.csv")
    path = os.path.join(settings.storage_root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)

    av_id = new_id("av_")
    with factory() as s:
        s.add(ArtifactVersion(
            artifact_version_id=av_id,
            artifact_id=artifact["artifact_id"],
            version_no=int(base_av.get("version_no") or 1) + 1,
            object_key=rel.replace("\\", "/"),
            media_type="text/csv", role="output",
            sha256="", size_bytes=len(content), data_level="internal",
            produced_by_run_id=sim["run_id"], created_at=now()))
        # 版本行必须先落库，再设当前版本指针：artifact 与 artifact_version
        # 之间存在外键环（artifact.current_version_id → artifact_version，
        # artifact_version.artifact_id → artifact），ORM 排不出插入顺序，
        # 指针先于版本行写入就是 FOREIGN KEY constraint failed。
        s.flush()
        art = s.get(Artifact, artifact["artifact_id"])
        art.current_version_id = av_id
        s.commit()
    return av_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.stage4_delivery",
                                     description="阶段 4 交付闭环端到端")
    parser.add_argument("--keep-dir", action="store_true",
                        help="保留本次使用的目录")
    args = parser.parse_args(argv)

    tmpdir = tempfile.mkdtemp(prefix="stage4_")
    db_path = os.path.join(tmpdir, "app.db")
    db_url = "sqlite+pysqlite:///" + db_path.replace("\\", "/")

    from packages.shared.core import settings

    objects = os.path.join(tmpdir, "objects")
    os.makedirs(objects, exist_ok=True)
    old_storage = settings.storage_root
    settings.storage_root = objects

    try:
        client, factory = _build_client(db_url)
        report = run_stage4(client, factory, tmpdir)
        _out("阶段 4 验收记录", report)
        ok = all(v.get("passed") for v in report.values())
        print("\n阶段 4 验收: %s" % ("全部通过" if ok else "存在未通过项"))
        return 0 if ok else 1
    finally:
        settings.storage_root = old_storage
        if args.keep_dir:
            print("保留目录: " + tmpdir)
        else:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
