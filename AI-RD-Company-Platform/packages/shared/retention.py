# -*- coding: utf-8 -*-
"""项目收尾与留存处置。

**为什么需要这个模块**

02 文档表 6 的项目状态机有六态，最后两态 `signed` 与 `archived` 在平台里
没有任何代码路径抵达：CEO 签收后发布进入 signed，项目永远停在
pending_signoff；总部也没有归档动作。07 文档表 8 要求的「按保留规则处置
运行日志、清理须留有可解释记录」同样没有落点 —— ProjectSettings 里登记了
retention_days 与 archive_policy，但没有任何代码读它们。

CEO 的角色是提需求与签收。签完这一次，项目就该由公司自己收尾：推进到
已签收、按项目配置的保留策略处置运行日志、归档项目。

**三个动作**

1. 签收收尾（`close_project_on_signoff`）：CEO 签收通过 → 项目
   pending_signoff → signed；CEO 退回 → 项目退回 integration 继续联调。
2. 归档（`archive_project`）：总部按项目保留策略把已签收项目归档，
   signed → archived。
3. 留存处置（`dispose_run_logs`）：按 archive_policy 处置运行日志。

**处置边界**

- 交付包（`releases/`）永久保留，不参与任何清理（13 文档表 59）。
- 产物（`artifacts/`、`runs/` 下的产物文件）归档保留，清理不得波及 ——
  07 文档表 8「运行日志到期清理，不影响归档产物」。
- 运行日志（`runs/<run_dir>/logs.jsonl`）是唯一会被清理的对象。产物与
  日志同在 `runs/<run_dir>/` 目录下，因此清理只删日志文件本身，绝不删目录。
- 事件流、审计记录、运行记录在库里只归档不删除（13 文档第五章第 10 条），
  本模块不触碰它们。
- 任何清理都留审计记录 —— 清理须留有可解释记录（07 文档表 8）。

**保留期有两个口径，别混**

| 口径 | 默认 | 来源 | 用途 |
|---|---|---|---|
| 项目保留期 | 365 天 | 13 文档表 56 RETENTION_DAYS | 签收后多久可以归档 |
| 运行日志保留期 | 180 天 | 07 文档表 8 | 运行日志多久到期清理 |

项目配置（ProjectSettings.retention_days）覆盖两者 —— 项目配置可覆盖
默认保留规则（13 文档表 56）。

**归档策略（ProjectSettings.archive_policy）**

| 策略 | 运行日志处置 |
|---|---|
| retain | 全部保留，不清理 |
| archive | 冻结保留：文件不删，登记归档清单，审计可查 |
| purge | 到期日志删除，审计记原对象键、字节数与处置时间 |
"""
from __future__ import annotations

import datetime
import os
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import (
    Project,
    ProjectSettings,
    Run,
    Signoff,
    Task,
)
from packages.shared.audit import record_audit
from packages.shared.core import as_utc, now
from packages.shared.errors import ApiError

#: 收尾与留存动作的行为主体。总部执行，不代任何人签字。
RETENTION_ACTOR = "service:retention"

#: 项目保留期（天）。13 文档表 56「RETENTION_DAYS 默认 365」。
DEFAULT_RETENTION_DAYS = 365

#: 运行日志保留期（天）。07 文档表 8「运行日志 180 天」。
DEFAULT_LOG_RETENTION_DAYS = 180

#: 项目状态机的合法路径。签收收尾按这条路径逐级迁移 ——
#: 一次跳多态违反状态机。
_PROJECT_PATH = ("planning", "scheduled", "integration", "pending_signoff",
                 "signed")

#: 合法的归档策略。
ARCHIVE_POLICIES = ("retain", "archive", "purge")


# ---------- 配置读取 ----------

def project_settings_of(session: Session, project_id: str) -> ProjectSettings | None:
    return session.get(ProjectSettings, project_id)


def _configured_days(settings: ProjectSettings | None) -> int | None:
    """项目配置里登记的保留天数。未登记或非法时返回 None。"""
    if settings is None or settings.retention_days is None:
        return None
    try:
        days = int(settings.retention_days)
    except (TypeError, ValueError):
        return None
    return days if days > 0 else None


def retention_days_of(session: Session, project_id: str) -> int:
    """项目保留期（天）—— 签收后多久可归档。

    未登记项目配置时取 13 文档表 56 的默认值 365。
    """
    days = _configured_days(project_settings_of(session, project_id))
    return days if days is not None else DEFAULT_RETENTION_DAYS


def log_retention_days_of(session: Session, project_id: str) -> int:
    """运行日志保留期（天）。

    项目配置覆盖 07 文档表 8 的 180 天默认值；未登记时取 180。
    """
    days = _configured_days(project_settings_of(session, project_id))
    return days if days is not None else DEFAULT_LOG_RETENTION_DAYS


def archive_policy_of(session: Session, project_id: str) -> str:
    """项目配置的归档策略。未登记或非法值按 retain 处理 ——
    处置策略不明时保留是唯一安全的一侧。"""
    s = project_settings_of(session, project_id)
    policy = (s.archive_policy if s is not None else None) or ""
    policy = policy.strip().lower()
    return policy if policy in ARCHIVE_POLICIES else "retain"


# ---------- 签收收尾 ----------

def close_project_on_signoff(session: Session, release, decision: str, *,
                             actor_id: str = RETENTION_ACTOR) -> dict[str, Any]:
    """CEO 签收后收尾项目。

    decision 为 accepted → 项目推进到 signed；为 rejected → 项目退回
    integration 继续联调。

    项目已签收（signed）后再签收另一个发布时，项目状态不动 —— signed 只能
    向 archived 迁移。签收记录本身绑定发布与版本，精确到版本由 signoff 表
    与 release.status 承载，不需要靠项目状态重复表达。

    返回 {ok, status, moved}。ok 为 False 时 reason 说明原因，不抛异常 ——
    签收结论已经成立，项目状态没跟上不该推翻结论。
    """
    project = session.get(Project, release.project_id)
    if project is None:
        return {"ok": False, "reason": "项目不存在",
                "project_id": release.project_id}

    before = project.status
    if decision == "accepted":
        moved = _advance_to_signed(session, project, actor_id)
    elif decision == "rejected":
        moved = _back_to_integration(session, project, actor_id)
    else:
        return {"ok": False, "reason": "未知签收结论: " + str(decision),
                "project_id": project.project_id, "status": before}

    record_audit(session, project_id=project.project_id, actor_id=actor_id,
                 action="project.signoff_closeout",
                 subject_type="project", subject_id=project.project_id,
                 detail={"release_id": getattr(release, "release_id", ""),
                         "decision": decision,
                         "from": before, "to": project.status})
    return {"ok": True, "project_id": project.project_id,
            "status": project.status, "moved": moved}


def _advance_to_signed(session: Session, project: Project,
                       actor_id: str) -> bool:
    """把项目推进到 signed。

    项目多半已停在 pending_signoff（交付闭环推进的），但发布也可能是手工
    组包复验后签收的 —— 那时项目还停在 planning 或 integration。因此按
    状态机路径逐级补齐中间态，不跳态。这与交付闭环推进项目到待签收的
    做法一致：项目状态是粗粒度生命周期标记，中间态由平台补齐。

    已签收或已归档的项目不动 —— signed 只能向 archived 迁移。
    """
    if project.status in ("signed", "archived"):
        return False
    try:
        start = _PROJECT_PATH.index(project.status)
    except ValueError:
        return False
    from packages.shared.projects import change_project_status

    for to_status in _PROJECT_PATH[start + 1:]:
        change_project_status(session, project.project_id, to_status,
                              actor_id, reason="CEO 签收通过，项目收尾")
    return True


def _back_to_integration(session: Session, project: Project,
                         actor_id: str) -> bool:
    """CEO 退回：项目退回 integration 继续联调。

    已签收（signed）或已归档（archived）的项目不再退回 —— 改动须生成新
    版本重新验收，那是发布层面的事（04 文档「改动产生新版本且保留历史」）。
    """
    if project.status != "pending_signoff":
        return False
    from packages.shared.projects import change_project_status

    change_project_status(session, project.project_id, "integration",
                          actor_id, reason="CEO 退回修改，继续联调")
    return True


# ---------- 归档 ----------

def signed_at_of(session: Session, project_id: str) -> datetime.datetime | None:
    """项目最近一次签收通过的时刻。

    取项目下发布状态为 signed 的最近一次签收记录。没有签收记录时返回
    None —— 项目不该在无签收的情况下被归档。
    """
    from packages.db.models import Release

    row = session.execute(
        select(Signoff.signed_at)
        .join(Release, Release.release_id == Signoff.release_id)
        .where(Release.project_id == project_id,
               Release.status == "signed",
               Signoff.decision == "accepted")
        .order_by(Signoff.signed_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    return as_utc(row) if row is not None else None


def archive_due_projects(session: Session, *,
                         actor_id: str = RETENTION_ACTOR) -> list[str]:
    """归档已签收且超过保留期的项目。返回归档的项目标识。

    保留期从签收时刻起算 —— 项目签收后 2 年才清理事件流（07 文档表 8），
    归档是那个起点的标志。归档时刻同样受项目配置约束。
    """
    projects = list(session.execute(
        select(Project).where(Project.status == "signed")).scalars())
    out: list[str] = []
    for project in projects:
        days = retention_days_of(session, project.project_id)
        signed_at = signed_at_of(session, project.project_id)
        if signed_at is None:
            continue
        cutoff = now() - datetime.timedelta(days=days)
        if signed_at > cutoff:
            continue
        outcome = archive_project(session, project.project_id, actor_id=actor_id)
        if outcome.get("ok"):
            out.append(project.project_id)
    return out


def archive_project(session: Session, project_id: str, *,
                    actor_id: str = RETENTION_ACTOR) -> dict[str, Any]:
    """归档项目：signed → archived，并按保留策略处置运行日志。

    归档只对已签收项目开放。归档失败返回 {ok: False, reason}，不抛异常。
    """
    project = session.get(Project, project_id)
    if project is None:
        raise ApiError("NOT_FOUND", "项目不存在: " + project_id)
    if project.status == "archived":
        return {"ok": True, "project_id": project_id, "status": "archived",
                "reused": True, "logs": {}}
    if project.status != "signed":
        return {"ok": False, "project_id": project_id, "status": project.status,
                "reason": "项目未签收，不归档"}

    policy = archive_policy_of(session, project_id)
    days = log_retention_days_of(session, project_id)

    from packages.shared.projects import change_project_status

    change_project_status(session, project_id, "archived", actor_id,
                          reason="按项目保留策略归档")

    # 日志处置在归档之后：归档是既成事实，日志清理失败只是处置未完成，
    # 有审计可查，不该把项目卡在 signed 上。
    logs = dispose_run_logs(session, project_id, policy=policy,
                            retention_days=days, actor_id=actor_id)

    record_audit(session, project_id=project_id, actor_id=actor_id,
                 action="project.archive", subject_type="project",
                 subject_id=project_id,
                 detail={"policy": policy, "retention_days": days,
                         "logs": logs})
    return {"ok": True, "project_id": project_id, "status": "archived",
            "policy": policy, "retention_days": days, "logs": logs}


# ---------- 运行日志处置 ----------

def dispose_run_logs(session: Session, project_id: str, *, policy: str,
                     retention_days: int | None = None,
                     actor_id: str = RETENTION_ACTOR) -> dict[str, Any]:
    """按保留策略处置项目下的运行日志。

    - retain：全部保留。
    - archive：冻结保留，文件不删，登记归档清单（审计可查）。
    - purge：删除已过期日志（保留期从运行结束时刻起算），审计记原对象键、
      字节数与处置时间。

    产物与交付包不参与处置 —— 日志与产物同在 `runs/<run_dir>/` 目录下，
    因此只删日志文件本身，绝不删目录。
    """
    days = retention_days if retention_days is not None \
        else log_retention_days_of(session, project_id)
    runs = _project_runs(session, project_id)
    expired = [r for r in runs if _is_expired(r, days)]

    result = {"policy": policy, "retention_days": days,
              "total": len(runs), "expired": len(expired),
              "removed": 0, "kept": 0, "archived": [], "removed_refs": []}
    if policy == "retain":
        result["kept"] = len(runs)
        return result

    if policy == "archive":
        # 冻结保留：文件不删，但登记清单，让「这些日志已归档」可被审计查到。
        result["archived"] = [r.logs_ref for r in expired if r.logs_ref]
        result["kept"] = len(runs)
        record_audit(session, project_id=project_id, actor_id=actor_id,
                     action="retention.logs_archived", subject_type="project",
                     subject_id=project_id,
                     detail={"retention_days": days,
                             "archived_logs": result["archived"],
                             "count": len(result["archived"])})
        return result

    # purge
    for run in expired:
        ref = run.logs_ref
        if not ref:
            continue
        removed, size = _remove_log_object(ref)
        if not removed:
            result["kept"] += 1
            continue
        # 库内运行记录保留，只清掉指向已删文件的引用。
        run.logs_ref = None
        result["removed"] += 1
        result["removed_refs"].append(ref)
        record_audit(session, project_id=project_id, actor_id=actor_id,
                     action="retention.log_purged", subject_type="run",
                     subject_id=run.run_id,
                     detail={"logs_ref": ref, "size_bytes": size,
                             "retention_days": days})
    result["kept"] = len(runs) - result["removed"]
    session.flush()
    return result


def dispose_expired_logs(session: Session, *,
                         actor_id: str = RETENTION_ACTOR) -> dict[str, Any]:
    """按各项目策略处置已过期的运行日志。返回汇总。

    07 文档表 8「运行日志 180 天，到期清理」是与项目归档并行的一条规则 ——
    日志到期就该清理，不必等项目先归档。逐项目按其策略执行：retain 不动，
    archive 登记清单，purge 删文件。

    单个项目处置失败不影响其余项目 —— 一个项目的对象存储异常不该让整轮
    留存处置停摆。
    """
    project_ids = list(session.execute(
        select(Project.project_id)).scalars())
    summary = {"projects": 0, "removed": 0, "archived": 0, "failed": []}
    for project_id in project_ids:
        policy = archive_policy_of(session, project_id)
        if policy == "retain":
            continue
        try:
            result = dispose_run_logs(session, project_id, policy=policy,
                                       actor_id=actor_id)
        except Exception as exc:
            summary["failed"].append({"project_id": project_id,
                                      "reason": "%s: %s" % (type(exc).__name__,
                                                           exc)})
            continue
        summary["projects"] += 1
        summary["removed"] += int(result.get("removed") or 0)
        summary["archived"] += len(result.get("archived") or [])
    return summary


def _project_runs(session: Session, project_id: str) -> list[Run]:
    task_ids = list(session.execute(
        select(Task.task_id).where(Task.project_id == project_id)).scalars())
    if not task_ids:
        return []
    return list(session.execute(
        select(Run).where(Run.task_id.in_(task_ids))).scalars())


def _is_expired(run: Run, retention_days: int) -> bool:
    """运行日志是否已过保留期。

    未结束的运行不参与处置 —— 日志还在写，删了就是毁掉现场。
    """
    if not run.logs_ref:
        return False
    finished = as_utc(run.finished_at)
    if finished is None:
        return False
    cutoff = now() - datetime.timedelta(days=max(1, int(retention_days)))
    return finished < cutoff


def _remove_log_object(ref: str) -> tuple[bool, int]:
    """删除对象存储里的日志文件。返回 (是否删除, 字节数)。

    路径必须落在存储根目录内 —— 对象键来自数据库，但删除是破坏性动作，
    越界的键一律拒绝。交付包目录（releases/）永久保留，任何情况下不删。
    """
    from packages.shared.core import settings

    root = os.path.abspath(settings.storage_root)
    path = os.path.abspath(os.path.join(root, ref))
    if not path.startswith(root + os.sep):
        return False, 0
    releases_dir = os.path.join(root, "releases")
    if path.startswith(releases_dir + os.sep):
        return False, 0
    if not os.path.isfile(path):
        return False, 0
    try:
        size = os.path.getsize(path)
        os.remove(path)
    except OSError:
        return False, 0
    return True, size


__all__ = ["ARCHIVE_POLICIES", "DEFAULT_LOG_RETENTION_DAYS",
           "DEFAULT_RETENTION_DAYS", "RETENTION_ACTOR", "archive_due_projects",
           "archive_policy_of", "archive_project", "close_project_on_signoff",
           "dispose_expired_logs", "dispose_run_logs", "log_retention_days_of",
           "project_settings_of", "retention_days_of", "signed_at_of"]
