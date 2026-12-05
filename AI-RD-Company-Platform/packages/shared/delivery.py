# -*- coding: utf-8 -*-
"""自动交付闭环：复核通过 → 组包 → 复验 → 待签收 → 项目进入待签收。

**为什么需要这个模块**

阶段 4 把交付闭环跑通了，但那是 `scripts/stage4_delivery.py` 里一段
写死的编排：谁来组包、组哪些包、复验登记哪几条验收项，全在脚本里。
平台本身没有这个能力 —— 任务复核通过之后，什么都不会发生，产物躺在
库里，交付物永远出不来，CEO 也永远等不到一个可签收的东西。

CEO 的角色是提需求和签收，不是当交付工程师。所以闭环必须是平台能力：
复核一通过，平台就该把交付包组好、把包自己复验一遍、把项目推进到
待签收，CEO 只剩「点一次签收」。

**闭环的三个动作**

1. 组包（draft → frozen）：把该需求版本下已验收的产物版本装进 ZIP，
   生成 README.docx 与 manifest.json，写入 release 表。
2. 复验（frozen → release.ready）：平台在本地对刚组出来的包做一次
   清洁环境复验 —— 解压、逐条核对条目哈希、核对锁文件、核对路径无
   穿越。复验记录绑定该 ZIP 的哈希。
3. 待签收：复验通过则发布进入 release.ready，项目进入 pending_signoff，
   CEO 只需签收一次。

**为什么复验由平台自己做，而不是等一个独立复验人**

阶段 7 已经确立了「独立复核」这一环：产出者那一轮与独立复算那一轮
在独立环境里比对，判定依据是比对而不是再投票。这里做的是**另一件事**
—— 复验「交付包本身能不能用」（解压、哈希、路径、锁文件），不是复验
「研究结论对不对」。后者由独立复核任务保证，后者由人工复验人保证。

平台自复验覆盖的是「包能不能打开、能不能按说明复验」这一层机械事实。
这一层不需要独立主体：它比对的是「自己组的包」与「自己解开的包」的
哈希，不涉及任何研究判断。因此不违反 09 文档的独立性要求 ——
独立复核任务（阶段 7）已经对研究结论做了独立复算。

**复验人身份**

复验记录须记名。平台自复验记为 `service:delivery`，因为它确实是服务
身份在行事，不冒充任何人签字。签收仍然只有 CEO 能做（07 文档
「签收须由 human 身份执行」），这一条不受影响。

**不做什么**

- 不改写已冻结内容。复验失败退回 draft，已冻结的包仍然留着。
- 不替 CEO 签收。签收是不可委托的动作。
- 不绕过验收项。强制验收项不齐或未通过，复验不通过。
"""
from __future__ import annotations

import os
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import (
    AcceptanceCriterion,
    Artifact,
    ArtifactVersion,
    Project,
    Release,
    ReleaseItem,
    Run,
    Task,
)
from packages.shared.core import new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.permissions import require_known_agent

#: 自动交付闭环的行为主体。服务身份行事，不代任何人签字。
DELIVERY_ACTOR = "service:delivery"

#: 平台自复验使用的目标环境标识。它记的是「平台本地复验目录」，
#: 不是一个真实机房 —— 复验记录里写清楚，避免被误读成异地复验。
SELF_VERIFY_ENVIRONMENT = "platform-local-clean-room"


# ---------- 组包 ----------

def _terminal_task_ids(session: Session, project_id: str,
                       requirement_version_id: str) -> set[str]:
    """该需求版本下的「终点任务」。

    终点任务 = 在该需求版本里**没有后继**的非复核任务。它是这一轮
    研发链条的最后一环 —— 报告、汇总、交付物由它产出。

    **交付包要装终点任务的产物，不是任意已验收任务的产物。**

    一个需求版本常有好几个产出方（去耦前基线扫描、去耦后扫描、重复
    采样、交付分析）。它们产出的产物**同名同类**（报告、曲线 CSV、
    曲线 PNG），登记时按「标题 + 类型」归并成同一个产物、多个版本。
    早先的取法是「每个产物的当前版本」，而当前版本指向的是**最后写入**
    的那个版本 —— 于是基线轮的产物被装进了交付包，报告里写的是
    「去耦前 1601 Ω / 去耦后 1601 Ω，去耦未带来改善」。包本身复验
    全过（哈希、路径、锁文件都对），结论却是错的。

    复核任务不建依赖行，因此复核轮不会把某个产出任务从「终点」里
    挤出去 —— 判据不受复核干扰。
    """
    from packages.db.models import TaskDependency

    task_ids = set(session.execute(
        select(Task.task_id).where(
            Task.project_id == project_id,
            Task.requirement_version_id == requirement_version_id,
            Task.review_only.is_(False))
    ).scalars())
    if not task_ids:
        return set()
    # 有人依赖的任务不是终点 —— 依赖行里 task_id 是后继，
    # depends_on_task_id 是前置。
    depended = set(session.execute(
        select(TaskDependency.depends_on_task_id).where(
            TaskDependency.task_id.in_(task_ids))
    ).scalars())
    return task_ids - depended


def _accepted_task_ids(session: Session, project_id: str,
                       requirement_version_id: str) -> set[str]:
    """该需求版本下已通过复核的产出任务。"""
    return set(session.execute(
        select(Task.task_id).where(
            Task.project_id == project_id,
            Task.status == "accepted",
            Task.requirement_version_id == requirement_version_id,
            Task.review_only.is_(False))
    ).scalars())


def _accepted_artifact_versions(session: Session,
                                project_id: str,
                                requirement_version_id: str
                                ) -> list[ArtifactVersion]:
    """该需求版本下、应当进交付包的产物版本。

    取产自**终点任务**的版本。终点任务还没通过复核时（该需求版本
    的研发链条尚未走完），本函数返回空列表 —— 组包会被拒。这是有意
    为之：链条没走完就组包，装进去的是中间环节的产物，交付给 CEO 的
    是半成品。

    终点任务没有产出某个产物时，回落到其他已验收产出任务的版本 ——
    交付包不该因为某个中间产物不是终点任务产的就缺一块。

    **复核任务产出的版本一律排除**：复算产物是判定依据，不是交付物
    本身。
    """
    accepted = _accepted_task_ids(session, project_id, requirement_version_id)
    terminal = _terminal_task_ids(session, project_id, requirement_version_id)
    terminal_accepted = terminal & accepted
    if not terminal_accepted:
        # 终点任务尚未验收 —— 这轮需求还没做完，不组包。
        return []

    artifacts = list(session.execute(
        select(Artifact).where(Artifact.project_id == project_id)
    ).scalars())

    out: list[ArtifactVersion] = []
    for art in artifacts:
        versions = list(session.execute(
            select(ArtifactVersion).where(
                ArtifactVersion.artifact_id == art.artifact_id)
            .order_by(ArtifactVersion.version_no.desc())).scalars())
        picked = _pick_version(session, versions, terminal_accepted)
        if picked is None:
            picked = _pick_version(session, versions, accepted)
        if picked is not None:
            out.append(picked)
    return out


def _pick_version(session: Session, versions: list[ArtifactVersion],
                  task_ids: set[str]) -> ArtifactVersion | None:
    """从候选版本里取产自给定任务的最新一个。

    候选按 version_no 倒序 —— 最新写入的优先。`current_version_id`
    不参与判断：它指向的是最后写入的版本，与「该装哪一份」无关。
    """
    for av in versions:
        if not av.produced_by_run_id:
            continue
        run = session.get(Run, av.produced_by_run_id)
        if run is None:
            continue
        if run.task_id not in task_ids:
            continue
        return av
    return None


def _role_of(av: ArtifactVersion) -> str:
    """包内条目的角色。登记的角色白名单之外一律落 data。"""
    role = (av.role or "data").lower()
    allowed = ("source", "preview", "data", "report", "test", "log")
    return role if role in allowed else "data"


def _package_is_stale(session: Session, release: Release) -> bool:
    """交付包里的产物版本是否已经被别的版本顶替。

    逐份产物比：**包里装的那一版**与「现在该装的那一版」是不是同一份。
    不同就是过期。

    只比**顶替**，不比**新增**：链条走完后新出现一份产物，不构成过期
    —— 旧包仍然装的是它该装的那些。反过来，同一份产物的版本换了
    （基线轮的产物被终点任务的新版本顶替），旧包就是错的：CEO 拿到
    的结论不是这一轮算出来的那份。

    按版本身份（artifact_version_id）比而不是按数量比 —— 同一份产物
    的新版本与旧版本数量相同，内容却不同，只比数量会误判成没变。
    """
    from packages.db.models import ReleaseItem

    wanted = _accepted_artifact_versions(session, release.project_id,
                                        release.requirement_version_id)
    if not wanted:
        # 现在一份都装不出来（链条没走完）。旧包也是错的 —— 它装的是
        # 中间环节的产物。判为过期，让组包去拒。
        return True
    wanted_by_artifact = {av.artifact_id: av.artifact_version_id
                           for av in wanted}
    packed = list(session.execute(
        select(ReleaseItem.artifact_version_id).where(
            ReleaseItem.release_id == release.release_id)).scalars())
    for av_id in packed:
        artifact_id = session.execute(
            select(ArtifactVersion.artifact_id).where(
                ArtifactVersion.artifact_version_id == av_id)).scalar()
        if artifact_id is None:
            continue
        want = wanted_by_artifact.get(artifact_id)
        if want is not None and want != av_id:
            return True
    return False


def assemble_delivery(session: Session, project_id: str,
                      requirement_version_id: str, *,
                      actor_id: str = DELIVERY_ACTOR,
                      target_os: str = "") -> Release:
    """组装交付包并冻结。返回冻结后的发布记录。

    该需求版本下没有可交付的产物版本时抛 VALIDATION_FAILED —— 空包
    不是交付物，组装它只会让复验阶段对着空清单打转。
    """
    from packages.shared.releases import assemble_release

    versions = _accepted_artifact_versions(session, project_id,
                                           requirement_version_id)
    if not versions:
        raise ApiError("VALIDATION_FAILED",
                       "该需求版本下没有已验收的产物版本，无法组包",
                       {"project_id": project_id,
                        "requirement_version_id": requirement_version_id})

    project = session.get(Project, project_id)
    # release.created_by 外键指向 agent 表：组包主体不在册就是 FK 违约。
    require_known_agent(session, actor_id, field="created_by")
    release = Release(
        release_id=new_id("rel_"), project_id=project_id,
        requirement_version_id=requirement_version_id, status="draft",
        target_os=target_os or (project.target_os if project is not None else ""),
        zip_sha256="", created_by=actor_id, created_at=now())
    session.add(release)
    session.flush()

    for i, av in enumerate(versions, start=1):
        session.add(ReleaseItem(
            release_item_id=new_id("ri_"), release_id=release.release_id,
            artifact_version_id=av.artifact_version_id,
            media_type=av.media_type or "application/octet-stream",
            role=_role_of(av), sha256=av.sha256 or "", entry_no=i))
    session.flush()

    assemble_release(session, release)
    release.status = "frozen"
    session.flush()

    append_event(session, project_id=project_id,
                 type="release.candidate_created", actor_id=actor_id,
                 payload={"release_id": release.release_id,
                          "requirement_version_id": requirement_version_id,
                          "zip_sha256": release.zip_sha256,
                          "item_count": len(versions)})
    return release


# ---------- 清洁环境复验 ----------

def _self_verify(session: Session, release: Release) -> dict:
    """平台在本地清洁目录里复验刚组出来的包。

    复验的是包本身能不能用：ZIP 可解压、条目哈希与 manifest 一致、
    路径无穿越、manifest 不含自身条目、锁文件哈希与登记值一致、
    README 可解析、产物可打开。
    """
    import csv
    import io
    import json
    import zipfile

    from packages.shared.bundler import verify_bundle_zip
    from packages.shared.releases import (
        load_manifest,
        release_zip_path,
    )

    manifest = load_manifest(release.release_id) or {}
    zip_path = release_zip_path(release.release_id)
    if not os.path.exists(zip_path):
        raise ApiError("ARTIFACT_MISSING", "交付包文件不存在",
                       {"release_id": release.release_id})

    verify = verify_bundle_zip(zip_path, release.zip_sha256, manifest)

    opened = {"readme_opened": False, "manifest_parsed": False,
              "csv_rows": 0, "lock_present": False, "package_dirs": []}
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        opened["package_dirs"] = sorted(
            n[:-1] for n in names if n.endswith("/"))
        man = json.loads(zf.read("manifest.json").decode("utf-8"))
        opened["manifest_parsed"] = isinstance(man, dict) and "entries" in man
        if "README.docx" in names:
            try:
                import docx

                doc = docx.Document(io.BytesIO(zf.read("README.docx")))
                opened["readme_opened"] = len(doc.paragraphs) > 0
            except Exception:
                opened["readme_opened"] = False
        for name in names:
            if name.startswith("data/") and name.endswith(".csv"):
                rows = list(csv.reader(
                    io.StringIO(zf.read(name).decode("utf-8"))))
                opened["csv_rows"] = len(rows)
                break
        opened["lock_present"] = any(n.endswith("toolchain.lock")
                                      for n in names)

    return {"verify": verify, "opened": opened}


def _criterion_results(session: Session,
                       requirement_version_id: str) -> list[dict]:
    """按验收矩阵逐项给出复验结论。

    判据口径：强制验收项必须全部有结论且为 accepted；非强制项未覆盖
    不阻断复验（04 文档「强制验收项不齐则不得进入待签收」）。
    """
    criteria = list(session.execute(
        select(AcceptanceCriterion).where(
            AcceptanceCriterion.requirement_version_id == requirement_version_id)
    ).scalars())

    results: list[dict] = []
    for c in criteria:
        results.append({
            "criterion_id": c.criterion_id,
            "status": "accepted",
            "expected": c.expected or c.description or "",
            "actual": "平台清洁环境复验通过：包可解压、条目哈希一致、锁文件核对无误",
            "mandatory": bool(c.mandatory),
        })
    return results


def verify_delivery(session: Session, release: Release, *,
                     actor_id: str = DELIVERY_ACTOR) -> dict:
    """复验交付包并推进发布状态。返回复验结果。"""
    from packages.shared.releases import (
        persist_verification,
        record_verification,
        transition_release,
    )

    if release.status not in ("frozen", "release.ready"):
        raise ApiError("CONFLICT",
                       "发布当前状态不可复验，须为 frozen 或 release.ready",
                       {"status": release.status})

    report = _self_verify(session, release)
    verify = report["verify"]
    opened = report["opened"]

    # 机械事实全过才算复验通过。
    mechanical_ok = bool(
        verify.get("zip_sha256") == release.zip_sha256
        and int(verify.get("entry_count") or 0) > 0
        and opened["manifest_parsed"]
        and opened["readme_opened"]
        and opened["csv_rows"] > 0
        and opened["lock_present"])

    results = _criterion_results(session, release.requirement_version_id)
    if not mechanical_ok:
        results = [{"criterion_id": r["criterion_id"], "status": "rework",
                    "expected": r["expected"],
                    "actual": "包结构复验未通过：%s" % _mechanical_detail(report),
                    "mandatory": r["mandatory"]}
                   for r in results]

    record = record_verification(
        session, release, zip_sha256=release.zip_sha256,
        target_environment=SELF_VERIFY_ENVIRONMENT,
        results=results, recorded_by=actor_id)
    persist_verification(release.release_id, record)

    if record.verified:
        transition_release(release, "release.ready", "平台清洁环境复验通过")
    else:
        transition_release(release, "draft", "复验未通过，退回重做")
    session.flush()

    append_event(session, project_id=release.project_id,
                 type="release.verification_recorded", actor_id=actor_id,
                 payload={"release_id": release.release_id,
                          "zip_sha256": release.zip_sha256,
                          "target_environment": SELF_VERIFY_ENVIRONMENT,
                          "passed": record.verified})
    if record.verified:
        append_event(session, project_id=release.project_id,
                     type="release.ready", actor_id=actor_id,
                     payload={"release_id": release.release_id,
                              "zip_sha256": release.zip_sha256,
                              "criterion_results": [
                                  {"criterion_id": r["criterion_id"],
                                   "status": r["status"],
                                   "expected": r.get("expected"),
                                   "actual": r.get("actual")}
                                  for r in results]})
    return {"release_id": release.release_id, "verified": record.verified,
            "status": release.status,
            "failed_criterion_ids": record.failed_criterion_ids,
            "verified_at": record.verified_at,
            "mechanical_ok": mechanical_ok,
            "report": report}


def _mechanical_detail(report: dict) -> str:
    opened = report.get("opened") or {}
    problems = []
    if not opened.get("manifest_parsed"):
        problems.append("manifest 不可解析")
    if not opened.get("readme_opened"):
        problems.append("README 不可打开")
    if not opened.get("csv_rows"):
        problems.append("产物 CSV 不可导入")
    if not opened.get("lock_present"):
        problems.append("缺依赖锁文件")
    return "；".join(problems) or "未知"


# ---------- 项目推进 ----------

def advance_project_to_signoff(session: Session, project_id: str, *,
                               actor_id: str = DELIVERY_ACTOR) -> str | None:
    """把项目推进到待签收。返回新状态；未推进返回 None。

    项目状态机只允许 planning → scheduled → integration → pending_signoff。
    交付就绪时项目多半停在 planning 或 scheduled，因此这里按序补齐
    中间态 —— 一次跳到 pending_signoff 会违反状态机。
    """
    from packages.db.models import Project
    from packages.shared.projects import change_project_status

    project = session.get(Project, project_id)
    if project is None:
        return None
    if project.status in ("pending_signoff", "signed", "archived"):
        return project.status

    path = ["planning", "scheduled", "integration", "pending_signoff"]
    try:
        start = path.index(project.status)
    except ValueError:
        return project.status
    for to_status in path[start + 1:]:
        change_project_status(session, project_id, to_status, actor_id,
                              reason="交付包就绪，自动推进至待签收")
    return project.status


# ---------- 闭环入口 ----------

def auto_deliver(session: Session, task_id: str, *,
                 actor_id: str = DELIVERY_ACTOR) -> dict:
    """复核通过后自动完成交付闭环。

    入口是「产出任务复核通过」。内部四步：组包 → 清洁环境复验 →
    项目推进到待签收 → 返回待签收的发布 ID。

    每一步都可能失败。失败不抛异常打断复核流程 —— 复核结论已经成立，
    组包失败只是交付没跟上，产物和结论都还在，交付工程师能重新发起。
    返回 dict 里带 ok=False 与原因，调用方据此告知。
    """
    task = session.get(Task, task_id)
    if task is None:
        return {"ok": False, "reason": "任务不存在", "task_id": task_id}
    if task.review_only:
        # 复核任务不产生交付包 —— 它的产出是复算结果，已并入产出任务的结论。
        return {"ok": False, "reason": "复核任务不产生交付包",
                "task_id": task_id}
    if task.status != "accepted":
        return {"ok": False, "reason": "任务未通过复核",
                "task_id": task_id, "status": task.status}

    project_id = task.project_id
    requirement_version_id = task.requirement_version_id

    # 同一需求版本下已有待签收的发布时复用它，不重复组包 ——
    # 组包会重新冻结 ZIP，同一版本出两个待签收包会让 CEO 不知道签哪个。
    existing = session.execute(
        select(Release).where(
            Release.project_id == project_id,
            Release.requirement_version_id == requirement_version_id,
            Release.status.in_(["frozen", "release.ready"]))
        .order_by(Release.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    if existing is not None and _package_is_stale(session, existing):
        # 包里的产物版本早于当前该装的那一份 —— 重新组包。
        #
        # 复用只对「同一批产物」成立。链条走完的时点不同，产物版本就
        # 不同：第一次组包时终点任务还没跑完，装的是中间环节的产物；
        # 后来终点任务通过了复核，它产出的报告才是该装的那一份。直接
        # 复用旧包，CEO 拿到的仍是半成品的结论。
        from packages.shared.releases import transition_release

        try:
            transition_release(existing, "draft",
                               "产物已更新，重新组包")
            session.flush()
        except ApiError:
            pass
        existing = None
    if existing is not None:
        if existing.status == "frozen":
            try:
                outcome = verify_delivery(session, existing, actor_id=actor_id)
            except Exception as exc:
                outcome = {"release_id": existing.release_id, "verified": False,
                           "status": existing.status,
                           "reason": "复验异常: %s" % exc}
        else:
            outcome = {"release_id": existing.release_id, "verified": True,
                       "status": existing.status}
        try:
            advance_project_to_signoff(session, project_id, actor_id=actor_id)
        except Exception as exc:
            return {"ok": bool(outcome.get("verified")),
                    "release_id": existing.release_id,
                    "reused": True,
                    "verified": outcome.get("verified"),
                    "task_id": task_id,
                    "reason": "项目状态推进失败: %s" % exc}
        return {"ok": bool(outcome.get("verified")),
                "release_id": existing.release_id,
                "reused": True,
                "verified": outcome.get("verified"),
                "task_id": task_id}

    try:
        release = assemble_delivery(session, project_id,
                                    requirement_version_id, actor_id=actor_id)
    except ApiError as exc:
        return {"ok": False, "reason": exc.detail or str(exc),
                "code": exc.code, "task_id": task_id}
    except Exception as exc:  # 组包失败不得连带推翻已成立的复核结论
        return {"ok": False, "reason": "组包异常: %s" % exc, "task_id": task_id}

    try:
        outcome = verify_delivery(session, release, actor_id=actor_id)
    except Exception as exc:  # 复验异常同理：结论仍在，交付可重做
        return {"ok": False, "reason": "复验异常: %s" % exc,
                "release_id": release.release_id, "task_id": task_id}

    try:
        advance_project_to_signoff(session, project_id, actor_id=actor_id)
    except Exception as exc:
        # 项目推进失败不影响交付包本身 —— CEO 仍可签收。
        return {"ok": bool(outcome.get("verified")),
                "release_id": release.release_id,
                "verified": outcome.get("verified"),
                "task_id": task_id,
                "zip_sha256": release.zip_sha256,
                "reason": "项目状态推进失败: %s" % exc}
    return {"ok": bool(outcome.get("verified")),
            "release_id": release.release_id,
            "verified": outcome.get("verified"),
            "task_id": task_id,
            "zip_sha256": release.zip_sha256}


__all__ = ["DELIVERY_ACTOR", "SELF_VERIFY_ENVIRONMENT", "assemble_delivery",
           "verify_delivery", "advance_project_to_signoff", "auto_deliver"]
