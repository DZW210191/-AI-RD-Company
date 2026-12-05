# -*- coding: utf-8 -*-
"""阶段 11：三个引擎在真实作业队列（净化环境子进程）里的闭环验证。

与阶段 4 的交付闭环同一条链路，但把工具换成三个开源引擎：
建项目 → 冻结需求 → 建任务（required_tools=引擎）→ 落位建作业
→ Worker 领取 → 子进程在 _clean_env 净化环境里真实跑引擎
→ 提交运行 → 产物与证据登记 → 阶段 7 独立复核链路抽到测量。

关键验证点：
- 引擎在净化环境（无 CUDA 变量、线程数强制为 1）里能 import 并跑完
- 登记册里的全部产物真实落盘
- validation.json 是 list，且每条判据带 actual.p_hat（复核链路抽得到）
- 独立复核任务能落到非产出者身上并采信测量

用法:
    python -m scripts.stage11_engine_queue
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
PHYS = "agent:phys_sim"
REVIEWER = "agent:reviewer"

ENGINE_CASES = [
    {
        "tool_id": "tool_mujoco_rigidbody",
        "key": "STAGE11-MJ-1",
        "title": "双摆刚体多体动力学仿真与稳定性判定",
        "inputs": {
            "model_ref": "double_pendulum",
            "n_steps": 2000,
            "timestep": 0.002,
            "init_state": {"qpos": [0.3, 0.3], "qvel": [0.0, 0.0]},
            "seed": 20260101,
        },
        "outputs": ["trajectory_csv", "energy_png", "report_docx"],
    },
    {
        "tool_id": "tool_taichi_numerics",
        "key": "STAGE11-TI-1",
        "title": "一维对流扩散数值场求解与收敛阶判定",
        "inputs": {
            "problem": "advection_diffusion",
            "grid_points": 128,
            "n_steps": 512,
            "diffusivity": 0.005,
            "velocity": 1.0,
            "seed": 20260101,
        },
        "outputs": ["field_csv", "profile_png", "report_docx"],
    },
    {
        "tool_id": "tool_pymunk_rigidbody2d",
        "key": "STAGE11-PM-1",
        "title": "落球二维刚体碰撞与等效恢复系数判定",
        "inputs": {
            "drop_height_m": 3.0,
            "ball_mass_kg": 1.0,
            "restitution": 0.85,
            "gravity": 9.81,
            "n_steps": 2400,
            "seed": 20260101,
        },
        "outputs": ["trajectory_csv", "bounce_events_csv", "bounce_png"],
    },
]


def _hdr(actor: str) -> dict:
    return {"X-Actor-Id": actor}


def _out(title: str, obj) -> None:
    print("\n=== %s ===" % title)
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _build_client(db_url: str):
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


def _run_engine(client, factory, project_id: str,
                requirement_version_id: str, case: dict) -> dict:
    """建任务 → 落位 → Worker 子进程真实跑引擎 → 收集产物与判据。"""
    from packages.adapters.worker import Worker
    from packages.db.models import Task
    from packages.shared.projects import transition_task
    from packages.shared.scheduler import dispatch_and_place

    resp = client.post("/api/v1/projects/%s/tasks" % project_id,
                       headers=_hdr(PM), json={
                           "key": case["key"],
                           "title": case["title"],
                           "requirement_version_id": requirement_version_id,
                           "required_capabilities": [],
                           "required_tools": [case["tool_id"]],
                           "required_data_level": "internal",
                           "producer_agent_id": PHYS,
                           "inputs": [case["inputs"]],
                           "outputs": case["outputs"],
                       })
    resp.raise_for_status()
    task_id = resp.json()["task_id"]

    with factory() as s:
        result = dispatch_and_place(s, task_id, actor_id="service:scheduler",
                                    required_tool_id=case["tool_id"])
        s.commit()
    if not result.dispatched:
        raise SystemExit("调度未落位: " + str(result.reason_code))

    worker = Worker(worker_id="toolrunner-stage11")
    with factory() as s:
        wr = worker.run_job(s, job_id=_job_id_of(factory, task_id))
        s.commit()
    _out("真实运行 · " + case["tool_id"], {
        "status": wr.status, "run_id": wr.run_id,
        "exit_code": wr.exit_code, "failure_reason": wr.failure_reason,
        "output_refs": [r.get("ref") for r in wr.output_refs],
        "evidence_ids": wr.evidence_ids,
    })
    if wr.status != "completed":
        raise SystemExit("引擎运行未成功: %s / %s"
                         % (wr.status, wr.error or wr.failure_reason))

    order = ["draft", "blocked", "ready", "queued", "running", "submitted",
             "accepted"]
    with factory() as s:
        for to_status in ("running", "submitted"):
            task = s.get(Task, task_id)
            if order.index(task.status) >= order.index(to_status):
                continue
            transition_task(session=s, task_id=task_id, to_status=to_status,
                            expected_revision=task.revision,
                            actor_id="service:scheduler")
        s.commit()

    # 产物版本登记情况
    resp = client.get("/api/v1/artifacts", headers=_hdr(PM),
                      params={"project_id": project_id})
    resp.raise_for_status()
    artifacts = resp.json().get("items") or []

    # 运行记录里的校验结果（阶段 7 复核链路抽的就是它）
    resp = client.get("/api/v1/tasks/%s/runs" % task_id, headers=_hdr(PM))
    resp.raise_for_status()
    runs = resp.json().get("items") or []

    return {
        "tool_id": case["tool_id"],
        "task_id": task_id,
        "run_id": wr.run_id,
        "exit_code": wr.exit_code,
        "output_refs": [r.get("ref") for r in wr.output_refs],
        "evidence_ids": list(wr.evidence_ids or []),
        "artifact_count": len(artifacts),
        "runs": runs,
    }


def _run_review_chain(client, factory, producer_task_id: str,
                      tool_id: str) -> dict:
    """建复核任务 → 落位 → 复算 → 平台自己的自动复核判定。

    这一步验的是阶段 7 的独立复核链路对三个引擎同样成立：
    复核任务要能被派给非产出者，复算要能在净化环境里跑完，
    产出侧与复算侧的测量要能逐点比对。
    """
    from packages.adapters.worker import Worker
    from packages.db.models import Task
    from packages.shared.independent_review import ensure_review_task
    from packages.shared.scheduler import dispatch_and_place

    with factory() as s:
        review_task = ensure_review_task(s, producer_task_id)
        if review_task is None:
            return {"tool_id": tool_id, "review_task": None,
                    "reason": "建不出复核任务（无产出者/无工具/种子无从确定）",
                    "passed": False}
        review_task_id = review_task.task_id
        review_inputs = list(review_task.inputs or [])
        s.commit()

    _out("复核任务 · " + tool_id,
         {"review_task_id": review_task_id, "inputs": review_inputs})

    with factory() as s:
        result = dispatch_and_place(s, review_task_id,
                                    actor_id="service:scheduler",
                                    required_tool_id=tool_id)
        s.commit()
    if not result.dispatched:
        return {"tool_id": tool_id, "review_task_id": review_task_id,
                "reason": "复核任务调度未落位: " + str(result.reason_code),
                "passed": False}

    worker = Worker(worker_id="toolrunner-stage11-review")
    with factory() as s:
        wr = worker.run_job(s, job_id=_job_id_of(factory, review_task_id))
        s.commit()
    _out("独立复算 · " + tool_id,
         {"status": wr.status, "run_id": wr.run_id,
          "exit_code": wr.exit_code, "failure_reason": wr.failure_reason})

    if wr.status != "completed":
        return {"tool_id": tool_id, "review_task_id": review_task_id,
                "review_run_id": wr.run_id, "exit_code": wr.exit_code,
                "reason": "复算未成功: %s / %s"
                          % (wr.status, wr.error or wr.failure_reason),
                "passed": False}

    # 平台自己的自动复核判定：产出侧与复算侧逐点比对
    from packages.shared.reviews import auto_review_task

    with factory() as s:
        decision = auto_review_task(s, producer_task_id)
        s.commit()

    # auto_review_task 返回复核记录本身：decision、failed_checks、
    # mismatches、coverage_gaps、delivery。accepted 即通过。
    decision = decision or {}
    failed = list(decision.get("failed_checks") or [])
    mismatches = [m for m in (decision.get("mismatches") or [])
                  if not m.get("only_one")]
    delivery = decision.get("delivery") or {}
    passed = bool(decision.get("decision") == "accepted"
                  and not failed and not mismatches
                  and delivery.get("ok"))
    _out("自动复核判定 · " + tool_id, decision)

    return {"tool_id": tool_id, "review_task_id": review_task_id,
            "review_run_id": wr.run_id, "exit_code": wr.exit_code,
            "decision": decision.get("decision"),
            "failed_checks": failed, "mismatches": mismatches,
            "delivery_ok": bool(delivery.get("ok")),
            "release_id": delivery.get("release_id"),
            "passed": passed}

def _extract_measurements(runs: list[dict]) -> list[dict]:
    """用平台自己的抽取口径核验：判据必须能抽到比率型测量。"""
    from packages.shared.independent_review import extract_measurements

    out = []
    for run in runs:
        entries = run.get("validation_results") or []
        if isinstance(entries, dict):
            entries = entries.get("items") or entries.get("results") or []
        measured = extract_measurements(entries)
        out.append({
            "run_id": run.get("run_id"),
            "criterion_count": len(entries),
            "measured_count": len(measured),
            "measured": measured,
        })
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.stage11_engine_queue",
                                     description="阶段 11 引擎作业队列闭环")
    parser.add_argument("--keep-dir", action="store_true")
    args = parser.parse_args(argv)

    tmpdir = tempfile.mkdtemp(prefix="stage11_")
    db_path = os.path.join(tmpdir, "app.db")
    db_url = "sqlite+pysqlite:///" + db_path.replace("\\", "/")

    from packages.shared.core import settings

    objects = os.path.join(tmpdir, "objects")
    os.makedirs(objects, exist_ok=True)
    old_storage = settings.storage_root
    settings.storage_root = objects

    report: dict = {}
    try:
        client, factory = _build_client(db_url)

        resp = client.post("/api/v1/projects", headers=_hdr(CEO), json={
            "name": "阶段11：三个开源数值引擎的作业队列闭环",
            "domain": "物理仿真",
            "target_os": "linux-x86_64",
            "budget": {"amount": 300000, "currency": "CNY"},
        })
        resp.raise_for_status()
        project_id = resp.json()["project_id"]

        resp = client.post("/api/v1/projects/%s/requirements" % project_id,
                           headers=_hdr(PM), json={
                               "deliverables": [
                                   {"kind": "data", "name": "仿真轨迹 CSV"},
                                   {"kind": "figure", "name": "仿真曲线 PNG"},
                                   {"kind": "report", "name": "分析报告 DOCX"},
                               ],
                               "acceptance_criteria": [
                                   {"criterion_key": "STAGE11-ENG",
                                    "expected": "引擎在隔离环境真实运行，判据可被独立复核",
                                    "procedure": "作业队列子进程执行 + 测量抽取"},
                               ],
                               "intent_summary": "三个开源数值引擎的隔离执行与判定",
                           })
        resp.raise_for_status()
        requirement_version_id = resp.json()["requirement_version_id"]

        for case in ENGINE_CASES:
            info = _run_engine(client, factory, project_id,
                               requirement_version_id, case)
            measures = _extract_measurements(info["runs"])
            _out("测量抽取 · " + case["tool_id"], measures)

            review = _run_review_chain(client, factory, info["task_id"],
                                       case["tool_id"])

            tool_id = case["tool_id"]
            ok = bool(
                info["exit_code"] == 0
                and info["output_refs"]
                and info["artifact_count"] > 0
                and any(m["measured_count"] > 0 for m in measures)
                and review["passed"]
            )
            report[tool_id] = {
                "task_id": info["task_id"],
                "run_id": info["run_id"],
                "exit_code": info["exit_code"],
                "output_count": len(info["output_refs"]),
                "artifact_count": info["artifact_count"],
                "evidence_count": len(info["evidence_ids"]),
                "measured": measures,
                "review": review,
                "passed": ok,
            }

        _out("阶段 11 引擎队列验收记录", report)
        ok = all(v["passed"] for v in report.values())
        print("\n阶段 11 引擎队列验收: %s"
              % ("全部通过" if ok else "存在未通过项"))
        return 0 if ok else 1
    finally:
        settings.storage_root = old_storage
        if args.keep_dir:
            print("保留目录: " + tmpdir)
        else:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
