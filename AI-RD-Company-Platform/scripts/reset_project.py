# -*- coding: utf-8 -*-
"""清掉端到端验证留下的脏数据，重置任务状态。

只针对指定项目。运行记录与租约按 task_id 删（先删子表再删父表），
任务重置到 draft、作业取消、revision 归零 —— 让新一轮分解/派发从干净
状态开始。

删除顺序按外键依赖自底向上：
  release_item -> evidence -> artifact_version -> artifact -> run ->
  job_lease -> job -> dispatch_decision / task_criterion
注意：证据与产物版本在项目范围内是交叉引用的（某任务的证据可能指向
另一任务产出的 artifact_version），所以必须整项目统一删，不能按任务
分批删。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PROJECT_ID = "p_96b8d7a0af93"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", default=PROJECT_ID)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--drop-tasks", action="store_true",
                        help="连同任务一并删除，便于重新分解")
    args = parser.parse_args()

    from packages.db.session import get_session_factory
    from packages.db.models import (
        Artifact, ArtifactVersion, DispatchDecision, Evidence, Job, JobLease,
        ReleaseItem, Run, Task, TaskCriterion, TaskDependency,
    )
    from sqlalchemy import select

    session = get_session_factory()()
    tasks = session.execute(
        select(Task).where(Task.project_id == args.project_id)).scalars().all()
    task_ids = [t.task_id for t in tasks]
    if not task_ids:
        print("项目无任务")
        return 0

    run_ids = list(session.execute(
        select(Run.run_id).where(Run.task_id.in_(task_ids))).scalars().all())
    artifact_ids = list(session.execute(
        select(Artifact.artifact_id).where(
            Artifact.project_id == args.project_id)).scalars().all())

    counts = {"release_item": 0, "evidence": 0, "artifact_version": 0,
              "artifact": 0, "run": 0, "job_lease": 0, "job": 0,
              "dispatch_decision": 0, "task_criterion": 0, "task_dependency": 0}

    def drop(model, ids, key="id", count_key=None):
        if not ids:
            return
        rows = session.execute(
            select(model).where(getattr(model, key).in_(ids))).scalars().all()
        ck = count_key or model.__name__.lower()
        counts[ck] = counts.get(ck, 0) + len(rows)
        for row in rows:
            session.delete(row)
        session.flush()

    # 1) 组包条目（引用 artifact_version）
    if run_ids:
        av_ids = session.execute(
            select(ArtifactVersion.artifact_version_id).where(
                ArtifactVersion.produced_by_run_id.in_(run_ids))).scalars().all()
    else:
        av_ids = []
    if artifact_ids:
        av_ids = list(set(av_ids) | set(session.execute(
            select(ArtifactVersion.artifact_version_id).where(
                ArtifactVersion.artifact_id.in_(artifact_ids))).scalars().all()))
    drop(ReleaseItem, av_ids, "artifact_version_id", "release_item")

    # 2) 证据（同时引用 run 与 artifact_version）
    if run_ids:
        ev_ids = session.execute(
            select(Evidence.evidence_id).where(
                Evidence.run_id.in_(run_ids))).scalars().all()
    else:
        ev_ids = []
    drop(Evidence, ev_ids, "evidence_id", "evidence")

    # 3) 产物版本：先断开 artifact.current_version_id 这条回指
    session.execute(
        Artifact.__table__.update().where(
            Artifact.artifact_id.in_(artifact_ids)
            if artifact_ids else Artifact.artifact_id.is_(None)
        ).values(current_version_id=None))
    session.flush()
    drop(ArtifactVersion, av_ids, "artifact_version_id", "artifact_version")

    # 4) 产物
    drop(Artifact, artifact_ids, "artifact_id", "artifact")

    # 5) 运行记录
    drop(Run, run_ids, "run_id", "run")

    # 6) 租约 -> 作业
    job_ids = session.execute(
        select(Job.job_id).where(Job.task_id.in_(task_ids))).scalars().all()
    if job_ids:
        lease_ids = session.execute(
            select(JobLease.lease_id).where(JobLease.job_id.in_(job_ids))
        ).scalars().all()
        drop(JobLease, lease_ids, "lease_id", "job_lease")
    drop(Job, job_ids, "job_id", "job")

    # 7) 派工决策与验收判据、任务依赖
    drop(DispatchDecision, task_ids, "task_id", "dispatch_decision")
    drop(TaskCriterion, task_ids, "task_id", "task_criterion")
    dep_ids = session.execute(
        select(TaskDependency.dependency_id).where(
            TaskDependency.task_id.in_(task_ids))).scalars().all()
    drop(TaskDependency, list(dep_ids), "dependency_id", "task_dependency")

    # 8) 任务重置
    for t in tasks:
        if args.drop_tasks:
            continue
        t.status = "draft"
        t.owner_agent_id = None
        t.revision = 1
        t.block_reason = None

    # 8b) 可选：连任务一并删除（重新分解用）
    if args.drop_tasks:
        session.execute(
            Task.__table__.update().where(
                Task.project_id == args.project_id).values(
                parent_task_id=None, owner_agent_id=None))
        session.flush()
        from packages.db.models import (
            ActionItem, Message, ModelInvocation, Review,
        )
        for model, key in ((ActionItem, "action_item_id"),
                           (Message, "message_id"),
                           (ModelInvocation, "invocation_id"),
                           (Review, "review_id")):
            try:
                ids = list(session.execute(
                    select(getattr(model, key)).where(
                        model.task_id.in_(task_ids))).scalars().all())
            except Exception:
                continue
            drop(model, ids, key, model.__name__.lower())
        for t in tasks:
            session.delete(t)
        session.flush()
        counts["task"] = len(tasks)

    # 9) 清除需求版本上的分解标记，允许重新分解
    from packages.db.models import RequirementVersion
    rvs = session.execute(
        select(RequirementVersion).where(
            RequirementVersion.project_id == args.project_id)).scalars().all()
    for rv in rvs:
        assumptions = dict(rv.assumptions or {})
        if "decomposition" in assumptions:
            assumptions.pop("decomposition")
            rv.assumptions = assumptions
            counts["rv_decomposition_marker"] = counts.get(
                "rv_decomposition_marker", 0) + 1

    session.flush()
    if args.apply:
        session.commit()
        print("已清理: " + ", ".join("%s=%d" % kv for kv in counts.items()))
    else:
        session.rollback()
        print("（未落库，加 --apply 生效）将清理: " + ", ".join(
            "%s=%d" % kv for kv in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
