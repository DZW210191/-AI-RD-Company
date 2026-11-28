# -*- coding: utf-8 -*-
"""阶段 3 首单端到端：真实通信链路仿真 → 产物证据 → 复核结论。

走真实链路，不打桩：
  建项目 → 冻结需求 → 建任务（required_tools=tool_comm_sim）→ 落位建作业
  → Worker 领取 → 子进程真实跑 BPSK/AWGN → 提交运行 → 产物登记与哈希
  → 证据登记 → 独立复核人提交结论。

同时输出阶段 3 三项验收编号的实测判定：
  A04 至少一项真实试验执行成功
  A05 失败退回并复测
  A06 强制验收项可由独立复核人判定

用法:
  python -m scripts.first_order             跑完整首单
  python -m scripts.first_order --keep-db   保留本次生成的库文件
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


def run_first_order(client, factory) -> dict:
    """跑完整首单，返回验收记录。"""
    from packages.adapters.worker import Worker
    from packages.db.models import Task
    from packages.shared.projects import transition_task
    from packages.shared.scheduler import dispatch_and_place, load_candidates
    from sqlalchemy import select

    report: dict = {"A04": {}, "A05": {}, "A06": {}}

    # ---- 1. 建项目、冻结需求 ----
    resp = client.post("/api/v1/projects", headers=_hdr(CEO), json={
        "name": "首单：数字基带链路误码性能评估",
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
                               {"criterion_key": "COMM-A",
                                "expected": "实测误码率落在理论值登记容差内",
                                "procedure": "Wilson 区间 99% 双向判定"},
                           ],
                           "intent_summary": "BPSK + AWGN 基带链路误码性能评估",
                       })
    resp.raise_for_status()
    requirement_version_id = resp.json()["requirement_version_id"]

    # 取真实验收项标识，复核登记须引用库内 criterion_id。
    resp = client.get("/api/v1/requirements/%s" % requirement_version_id,
                       headers=_hdr(PM))
    resp.raise_for_status()
    criteria = resp.json()["acceptance_criteria"]
    criterion_id = criteria[0]["criterion_id"]
    _out("需求冻结", {"project_id": project_id,
                       "requirement_version_id": requirement_version_id,
                       "criterion_id": criterion_id})

    # ---- 2. 建任务 ----
    resp = client.post("/api/v1/projects/%s/tasks" % project_id,
                       headers=_hdr(PM), json={
                           "key": "COMM-SIM-1",
                           "title": "BPSK 基带链路误码率仿真与判定",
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
    _out("任务创建", resp.json())

    # ---- 3. 落位建作业 ----
    with factory() as s:
        result = dispatch_and_place(s, task_id, actor_id="service:scheduler",
                                    required_tool_id="tool_comm_sim")
        s.commit()
    _out("调度落位", {"dispatched": result.dispatched,
                       "reason_code": result.reason_code,
                       "owner": result.selected.agent_id if result.selected else None})
    if not result.dispatched:
        raise SystemExit("调度未落位: " + str(result.reason_code))

    # ---- 4. Worker 领取并真实执行 ----
    worker = Worker(worker_id="toolrunner-first-order")
    with factory() as s:
        wr = worker.run_job(s, job_id=_job_id_of(factory, task_id))
        s.commit()
    _out("真实运行", {"status": wr.status, "run_id": wr.run_id,
                       "exit_code": wr.exit_code,
                       "failure_reason": wr.failure_reason,
                       "duration_ms": wr.duration_ms,
                       "output_refs": [r.get("ref") for r in wr.output_refs],
                       "evidence_ids": wr.evidence_ids})
    if wr.status != "completed":
        raise SystemExit("首单运行未成功: %s / %s" % (wr.status, wr.error))

    # ---- 4b. 任务状态推进到 submitted（复核的前置状态） ----
    with factory() as s:
        task = s.get(Task, task_id)
        for to_status in ("running", "submitted"):
            task = transition_task(session=s, task_id=task_id,
                                   to_status=to_status,
                                   expected_revision=task.revision,
                                   actor_id="service:scheduler")
        s.commit()
    _out("任务状态推进", {"status": "submitted"})

    # ---- 5. 证据与产物核对 ----
    resp = client.get("/api/v1/runs/%s/evidence" % wr.run_id, headers=_hdr(AUDITOR_HEAD))
    resp.raise_for_status()
    evidence = resp.json()
    _out("证据登记", evidence)

    resp = client.get("/api/v1/runs/%s" % wr.run_id, headers=_hdr(AUDITOR_HEAD))
    resp.raise_for_status()
    run_detail = resp.json()
    _out("运行记录", {"exit_code": run_detail.get("exit_code"),
                       "repro_binding": run_detail.get("repro_binding"),
                       "validation_results": run_detail.get("validation_results")})

    # 产物哈希与磁盘一致
    hash_ok = _verify_artifact_hashes(wr.output_refs)
    _out("产物哈希核对", {"checked": len(wr.output_refs), "all_match": hash_ok})

    # ---- 6. 独立复核人提交结论 ----
    resp = client.post("/api/v1/tasks/%s/reviews" % task_id,
                       headers=_hdr(REVIEWER), json={
                           "decision": "accepted",
                           "requirement_version": requirement_version_id,
                           "results": [{"criterion_id": criterion_id,
                                        "status": "passed",
                                        "expected": criteria[0].get("expected") or "",
                                        "actual": "accepted"}],
                           "artifact_versions": [
                               r.get("ref") for r in wr.output_refs],
                       })
    resp.raise_for_status()
    _out("复核结论", resp.json())

    # ---- 7. 失败退回并复测（A05） ----
    report["A05"] = _failure_rework_cycle(client, factory, project_id,
                                           requirement_version_id)

    # ---- 8. 验收判定 ----
    validations = run_detail.get("validation_results") or []
    levels = {v.get("level") for v in validations}
    report["A04"] = {
        "criterion": "至少一项真实试验执行成功",
        "tool_id": "tool_comm_sim",
        "run_id": wr.run_id,
        "exit_code": wr.exit_code,
        "artifacts": len(wr.output_refs),
        "evidence_count": len(evidence.get("items") or []),
        "hash_all_match": hash_ok,
        "passed": bool(wr.status == "completed" and wr.exit_code == 0
                       and wr.output_refs and hash_ok),
    }
    report["A06"] = {
        "criterion": "强制验收项可由独立复核人判定",
        "validation_count": len(validations),
        "levels_present": sorted(x for x in levels if x),
        "all_passed": all(v.get("status") == "passed" for v in validations),
        "reviewer": REVIEWER,
        "passed": bool(validations
                       and all(v.get("status") == "passed" for v in validations)
                       and {"L1", "L2", "L3"}.issubset(levels or set())),
    }
    return report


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


def _requeue_job(factory, task_id: str) -> str:
    """把任务已有的作业放回队列，返回 job_id。

    一个任务只对应一个作业，返工复测复用同一作业：状态回 pending、
    立即可领取。下一轮 attempt 递增，产物目录按 attempt 隔离。
    """
    from packages.db.models import Job
    from packages.shared.core import now
    from sqlalchemy import select

    with factory() as s:
        job = s.execute(
            select(Job).where(Job.task_id == task_id)
            .order_by(Job.created_at.desc()).limit(1)).scalar_one_or_none()
        if job is None:
            raise SystemExit("任务无对应作业: " + task_id)
        job.state = "pending"
        job.not_before = now()
        job.updated_at = now()
        s.commit()
        return job.job_id


def _verify_artifact_hashes(output_refs: list[dict]) -> bool:
    """核对磁盘上的产物哈希与登记值一致。"""
    import hashlib

    from packages.shared.core import settings

    ok = True
    for ref in output_refs:
        key = ref.get("ref")
        if not key:
            continue
        path = os.path.join(settings.storage_root, key)
        if not os.path.exists(path):
            ok = False
            continue
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        if "sha256:" + h.hexdigest() != ref.get("sha256"):
            ok = False
    return ok


def _failure_rework_cycle(client, factory, project_id: str,
                           requirement_version_id: str) -> dict:
    """A05：真实失败退回原任务 → 旧证据保留 → 重跑通过。

    失败构造方式是请求未登记的调制体制 QPSK，工具进程真实非零退出，
    不是打桩的假失败。返工与复测发生在同一个任务上，因此可以直接核对
    「退回后旧证据仍在、复测产生新 run 与新证据」。
    """
    from packages.adapters.worker import Worker
    from packages.db.models import Task
    from packages.shared.projects import transition_task
    from packages.shared.scheduler import dispatch_and_place

    # ---- 建任务，先跑一轮成功，留下证据 ----
    resp = client.post("/api/v1/projects/%s/tasks" % project_id,
                       headers=_hdr(PM), json={
                           "key": "COMM-SIM-2",
                           "title": "误码率仿真（首轮通过、复测返工）",
                           "requirement_version_id": requirement_version_id,
                           "required_tools": ["tool_comm_sim"],
                           "required_data_level": "internal",
                           "producer_agent_id": COMM,
                           "inputs": [SIM_PARAMS],
                       })
    resp.raise_for_status()
    task_id = resp.json()["task_id"]

    with factory() as s:
        result = dispatch_and_place(s, task_id, actor_id="service:scheduler",
                                    required_tool_id="tool_comm_sim")
        s.commit()
    if not result.dispatched:
        return {"passed": False, "reason": result.reason_code}

    worker = Worker(worker_id="toolrunner-rework")
    with factory() as s:
        first = worker.run_job(s, job_id=_job_id_of(factory, task_id))
        s.commit()
    _out("首轮运行", {"status": first.status, "run_id": first.run_id,
                       "evidence_ids": first.evidence_ids})
    if first.status != "completed":
        return {"passed": False, "reason": "首轮未成功"}

    first_evidence = list(first.evidence_ids)

    # ---- 任务推进到 submitted，复核结论为 rework（不通过验收） ----
    with factory() as s:
        task = s.get(Task, task_id)
        for to_status in ("running", "submitted"):
            task = transition_task(session=s, task_id=task_id,
                                   to_status=to_status,
                                   expected_revision=task.revision,
                                   actor_id="service:scheduler")
        s.commit()

    resp = client.get("/api/v1/requirements/%s" % requirement_version_id,
                       headers=_hdr(PM))
    resp.raise_for_status()
    criterion = resp.json()["acceptance_criteria"][0]
    resp = client.post("/api/v1/tasks/%s/reviews" % task_id,
                       headers=_hdr(REVIEWER), json={
                           "decision": "rework",
                           "requirement_version": requirement_version_id,
                           "results": [{"criterion_id": criterion["criterion_id"],
                                        "status": "failed",
                                        "expected": criterion.get("expected") or "",
                                        "actual": "rework"}],
                           "next_actions": ["以登记体制重跑"],
                       })
    resp.raise_for_status()
    _out("复核退回", resp.json())

    # ---- 退回后旧证据仍在 ----
    resp = client.get("/api/v1/runs/%s/evidence" % first.run_id,
                      headers=_hdr(AUDITOR_HEAD))
    resp.raise_for_status()
    kept = [e["evidence_id"] for e in (resp.json().get("items") or [])]
    kept_ok = set(first_evidence).issubset(set(kept))

    # ---- 修改任务输入为未登记体制，制造真实失败 ----
    with factory() as s:
        task = s.get(Task, task_id)
        task.inputs = [{"modulations": ["QPSK"],
                        "snr_db": [0, 2, 4],
                        "n_samples": 200000,
                        "seed": 20260101,
                        "noise_model": "awgn",
                        "rng_algorithm": "PCG64",
                        "ebn0_convention": "Eb=1，Es=1",
                        "q_function_convention": "Q(x)=0.5*erfc(x/sqrt(2))"}]
        task.revision += 1
        s.commit()

    # 一个任务只对应一个作业（job.task_id 唯一），因此返工复测不重新落位，
    # 而是复用同一作业：作业回到 pending，attempt 递增，轮次由 attempt 区分，
    # 产物目录亦按 attempt 隔离，互不覆盖。
    with factory() as s:
        task = s.get(Task, task_id)
        transition_task(session=s, task_id=task_id, to_status="ready",
                        expected_revision=task.revision, actor_id="service:scheduler")
        s.commit()
    with factory() as s:
        task = s.get(Task, task_id)
        transition_task(session=s, task_id=task_id, to_status="queued",
                        expected_revision=task.revision, actor_id="service:scheduler")
        s.commit()
    job_id = _requeue_job(factory, task_id)

    worker2 = Worker(worker_id="toolrunner-rework2")
    with factory() as s:
        failed = worker2.run_job(s, job_id=job_id)
        s.commit()
    _out("失败轮运行", {"status": failed.status,
                        "failure_reason": failed.failure_reason,
                        "exit_code": failed.exit_code,
                        "error": failed.error})

    # ---- 恢复登记体制，复测通过 ----
    with factory() as s:
        task = s.get(Task, task_id)
        task.inputs = [SIM_PARAMS]
        task.revision += 1
        s.commit()
    job_id = _requeue_job(factory, task_id)

    worker3 = Worker(worker_id="toolrunner-rework3")
    with factory() as s:
        retest = worker3.run_job(s, job_id=job_id)
        s.commit()
    _out("复测轮运行", {"status": retest.status, "run_id": retest.run_id,
                        "exit_code": retest.exit_code})

    # 同一任务下的三轮运行
    resp = client.get("/api/v1/tasks/%s/runs" % task_id, headers=_hdr(AUDITOR_HEAD))
    resp.raise_for_status()
    run_ids = {r.get("run_id") for r in (resp.json().get("items") or [])}

    return {
        "criterion": "失败退回并复测",
        "first_run_status": first.status,
        "failed_run_status": failed.status,
        "failed_run_reason": failed.failure_reason,
        "retest_status": retest.status,
        "retest_run_id": retest.run_id,
        "old_evidence_kept": kept_ok,
        "distinct_run_ids": len(run_ids),
        "passed": bool(failed.status == "failed"
                       and retest.status == "completed"
                       and retest.run_id and retest.run_id != first.run_id
                       and kept_ok and len(run_ids) >= 3),
    }


AUDITOR_HEAD = "auditor:trace"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.first_order",
                                     description="阶段 3 首单端到端")
    parser.add_argument("--keep-db", action="store_true",
                        help="保留本次使用的数据库文件")
    args = parser.parse_args(argv)

    tmpdir = tempfile.mkdtemp(prefix="first_order_")
    db_path = os.path.join(tmpdir, "app.db")
    db_url = "sqlite+pysqlite:///" + db_path.replace("\\", "/")

    from packages.shared.core import settings

    # 产物落在独立目录，避免污染开发库的对象存储。
    objects = os.path.join(tmpdir, "objects")
    os.makedirs(objects, exist_ok=True)
    old_storage = settings.storage_root
    settings.storage_root = objects

    try:
        client, factory = _build_client(db_url)
        report = run_first_order(client, factory)
        _out("阶段 3 验收记录", report)
        ok = all(v.get("passed") for v in report.values())
        print("\n阶段 3 验收: %s" % ("全部通过" if ok else "存在未通过项"))
        return 0 if ok else 1
    finally:
        settings.storage_root = old_storage
        if args.keep_db:
            print("保留目录: " + tmpdir)
        else:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
