# -*- coding: utf-8 -*-
"""发布服务层 —— 组装交付包、登记复验、绑定签收。

三个动作对应 02 文档的发布状态机：

- 组装（draft → frozen）：把固定需求版本下的产物、源码、依赖锁、数据与
  验收矩阵装进一个 ZIP，同时生成 README.docx 与 manifest.json。
- 复验（frozen → release.ready / draft）：按登记容差独立复算全部强制
  验收项；复验记录的 zip_sha256 必须与冻结值一致；任一强制项未通过则
  退回 draft，不得进入待签收。
- 签收（release.ready → signed）：CEO 绑定不可变的发布 ID 与 ZIP 哈希；
  退回不得改写已冻结内容。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import (
    AcceptanceCriterion,
    Agent,
    Artifact,
    ArtifactVersion,
    Release,
    ReleaseItem,
    RequirementVersion,
    Run,
    Signoff,
    Task,
    TestResult,
    ToolVersion,
)
from packages.shared.bundler import (
    BundleEntry,
    LOCK_MEDIA_TYPE,
    build_bundle,
    check_package_path,
    manifest_bytes,
    normalize_entry_path,
    open_with_for,
    sha256_bytes,
)
from packages.shared.core import iso, new_id, now, settings
from packages.shared.errors import ApiError
from packages.shared.permissions import require_known_agent
from packages.shared.readme_builder import build_readme
from packages.shared.state_machine import RELEASE_TRANSITIONS, check_transition
from packages.shared.toolchain import lock_text


@dataclass
class VerificationRecord:
    """成品包复验记录。独立于发布本体，单独与发布 ID 和 ZIP 哈希绑定。"""
    verification_id: str
    release_id: str
    zip_sha256: str
    target_environment: str
    verified: bool
    failed_criterion_ids: list[str]
    results: list[dict]
    verified_at: str
    recorded_by: str


def release_zip_path(release_id: str) -> str:
    return os.path.join(settings.storage_root, "releases", release_id,
                        "delivery.zip")


def release_manifest_path(release_id: str) -> str:
    return os.path.join(settings.storage_root, "releases", release_id,
                        "manifest.json")


def _toolchain_of(session: Session, items: list[ReleaseItem]) -> dict:
    """取交付项所属运行与工具版本的复现绑定六要素。"""
    toolchain = {
        "rng_algorithm": "", "seed": None, "image_digest": "",
        "toolchain_lock_sha256": "", "thread_count": 0, "float_mode": "",
    }
    for item in items:
        av = session.get(ArtifactVersion, item.artifact_version_id)
        if av is None or not av.produced_by_run_id:
            continue
        run = session.get(Run, av.produced_by_run_id)
        if run is None:
            continue
        toolchain["rng_algorithm"] = toolchain["rng_algorithm"] or run.rng_algorithm
        if toolchain["seed"] in (None, 0):
            toolchain["seed"] = run.seed
        tv = session.get(ToolVersion, run.tool_version_id)
        if tv is not None:
            toolchain["image_digest"] = toolchain["image_digest"] or tv.image_digest
            toolchain["toolchain_lock_sha256"] = (
                toolchain["toolchain_lock_sha256"] or tv.toolchain_lock_sha256)
            toolchain["rng_algorithm"] = toolchain["rng_algorithm"] or tv.rng_algorithm
            toolchain["thread_count"] = toolchain["thread_count"] or tv.thread_count
            toolchain["float_mode"] = toolchain["float_mode"] or tv.float_mode
    return toolchain


def _artifact_entries(session: Session, items: list[ReleaseItem],
                      project_id: str) -> list[BundleEntry]:
    """把发布清单项对应的产物文件读成包内条目。"""
    entries: list[BundleEntry] = []
    for item in items:
        av = session.get(ArtifactVersion, item.artifact_version_id)
        if av is None:
            continue
        src = os.path.join(settings.storage_root, av.object_key)
        if not os.path.exists(src):
            raise ApiError("ARTIFACT_MISSING",
                           "交付项对象不存在: " + av.object_key,
                           {"artifact_version_id": av.artifact_version_id})
        with open(src, "rb") as fh:
            data = fh.read()
        role = item.role or "data"
        if role not in ("source", "preview", "data", "report", "test", "log"):
            role = "data"
        path = normalize_entry_path(role, av.object_key)
        entries.append(BundleEntry(
            path=path, data=data, media_type=av.media_type or item.media_type,
            role=role, open_with=open_with_for(av.media_type or item.media_type, role),
            artifact_version=av.artifact_version_id))
    return entries


def _lock_entry(session: Session, items: list[ReleaseItem]) -> BundleEntry | None:
    """依赖锁文件条目。哈希必须与 toolchain_lock_sha256 一致。"""
    for item in items:
        av = session.get(ArtifactVersion, item.artifact_version_id)
        if av is None or not av.produced_by_run_id:
            continue
        run = session.get(Run, av.produced_by_run_id)
        if run is None:
            continue
        tv = session.get(ToolVersion, run.tool_version_id)
        if tv is None:
            continue
        text = lock_text(tv.tool_id, tv.version, {
            "rng_algorithm": tv.rng_algorithm, "seed": tv.default_seed,
            "image_digest": tv.image_digest,
            "thread_count": tv.thread_count, "float_mode": tv.float_mode})
        data = text.encode("utf-8")
        path = normalize_entry_path("source", "toolchain.lock")
        return BundleEntry(path=path, data=data, media_type=LOCK_MEDIA_TYPE,
                           role="lock", open_with="文本编辑器",
                           artifact_version=tv.tool_version_id)
    return None


def _tests_of(session: Session, requirement_version_id: str) -> list[dict]:
    """验收矩阵：需求版本下的逐项验收条件与最近结果。"""
    criteria = list(session.execute(
        select(AcceptanceCriterion).where(
            AcceptanceCriterion.requirement_version_id == requirement_version_id
        ).order_by(AcceptanceCriterion.criterion_no)).scalars())
    out = []
    for c in criteria:
        result = session.execute(
            select(TestResult).where(TestResult.criterion_id == c.criterion_id)
            .order_by(TestResult.created_at.desc()).limit(1)).scalar_one_or_none()
        out.append({
            "criterion_id": c.criterion_id,
            "description": c.description,
            "expected": c.expected,
            "procedure": c.procedure,
            "mandatory": bool(c.mandatory),
            "target_environment": c.target_environment,
            "actual": result.actual if result is not None else "",
            "status": result.status if result is not None else "pending",
            "tolerance_applied": result.tolerance_applied if result is not None else "",
        })
    return out


def _known_issues_of(session: Session, requirement_version_id: str) -> list[str]:
    """交付包的「遗留限制」——需求冻结时尚未澄清的缺口。

    澄清有答复期限：CEO 沉默超期后公司会带着已知缺口定稿继续干，
    但缺口必须一路透传到 CEO 签收时看到的 README，不能在中途
    被悄悄消化掉。每条缺口写明问题原文与是否阻塞。
    """
    rv = session.get(RequirementVersion, requirement_version_id)
    if rv is None:
        return []
    assumptions = rv.assumptions if isinstance(rv.assumptions, dict) else {}
    intake = assumptions.get("intake")
    if not isinstance(intake, dict):
        return []
    gaps = intake.get("unresolved_clarifications")
    if not isinstance(gaps, list):
        return []
    issues = []
    for gap in gaps:
        if not isinstance(gap, dict):
            continue
        question = str(gap.get("question") or "").strip()
        if not question:
            continue
        dimension = str(gap.get("dimension") or "").strip()
        blocking = bool(gap.get("blocking"))
        issues.append("需求冻结时未获答复的澄清（%s，%s）：%s" % (
            dimension or "未分类", "阻塞项" if blocking else "非阻塞项", question))
    return issues


def assemble_release(session: Session, release: Release) -> dict:
    """组装交付包并冻结。返回 ZIP 哈希与 manifest。"""
    items = list(session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release.release_id)
        .order_by(ReleaseItem.entry_no)).scalars())
    if not items:
        raise ApiError("VALIDATION_FAILED", "发布清单为空，无法组装交付包")

    toolchain = _toolchain_of(session, items)
    entries = _artifact_entries(session, items, release.project_id)
    lock = _lock_entry(session, items)
    if lock is not None:
        entries.append(lock)
        # 04 文档「锁文件条目的 sha256 与 toolchain_lock_sha256 一致」。
        # 包内锁文件是复验方唯一能核对的实体，因此 manifest 以它的实际
        # 摘要为准（与其它条目的 sha256 同为裸十六进制）；工具版本登记值
        # （带 sha256: 前缀）另存于 toolchain.toolchain_lock_sha256_ref。
        toolchain["toolchain_lock_sha256_ref"] = toolchain["toolchain_lock_sha256"]
        toolchain["toolchain_lock_sha256"] = sha256_bytes(lock.data)

    tests = _tests_of(session, release.requirement_version_id)
    known_issues = _known_issues_of(session, release.requirement_version_id)
    readme = build_readme(
        release_id=release.release_id,
        requirement_version=release.requirement_version_id,
        target_os=release.target_os,
        entries=[{"path": e.path} for e in entries],
        toolchain=toolchain,
        tests=tests,
        known_issues=known_issues,
        verification_notes="复验方须在独立环境按 manifest 的 toolchain 重建环境，"
                          "按 tests 的验收矩阵逐项复算。")

    zip_path = release_zip_path(release.release_id)
    result = build_bundle(
        zip_path=zip_path, release_id=release.release_id,
        requirement_version=release.requirement_version_id,
        target_os=release.target_os, entries=entries, toolchain=toolchain,
        tests=tests, known_issues=known_issues, readme_bytes=readme)

    # manifest 落盘为对象，供 bundle 端点与复验方读取。
    save_manifest(release.release_id, result.manifest)

    release.zip_sha256 = result.zip_sha256
    session.flush()
    return {"zip_sha256": result.zip_sha256, "manifest": result.manifest,
            "zip_path": zip_path, "entry_count": len(entries)}


def save_manifest(release_id: str, manifest: dict) -> None:
    """把 manifest 落盘为对象，供 bundle 端点与复验方读取。"""
    path = release_manifest_path(release_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(manifest_bytes(manifest))


def load_manifest(release_id: str) -> dict | None:
    path = release_manifest_path(release_id)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def verification_of(manifest: dict | None) -> dict | None:
    """从 manifest 取出外部验收记录（与 ZIP 哈希绑定的复验记录）。"""
    if not manifest:
        return None
    v = manifest.get("verification")
    return v if isinstance(v, dict) else None


def mandatory_criteria(session: Session, requirement_version_id: str) -> list[str]:
    rows = session.execute(
        select(AcceptanceCriterion.criterion_id).where(
            AcceptanceCriterion.requirement_version_id == requirement_version_id,
            AcceptanceCriterion.mandatory.is_(True))).scalars().all()
    return list(rows)


def _release_producers(session: Session, release: Release) -> list[str]:
    """发布内容里出现过的产出者（执行方）主体标识。

    独立性检查（09 第四章）的比对对象：产出者不得为该产物签发独立复核，
    上下级不得复核下级产物。
    """
    items = list(session.execute(
        select(ReleaseItem).where(ReleaseItem.release_id == release.release_id)
    ).scalars())
    producers: list[str] = []
    for item in items:
        av = session.get(ArtifactVersion, item.artifact_version_id)
        if av is None or not av.produced_by_run_id:
            continue
        run = session.get(Run, av.produced_by_run_id)
        if run is None:
            continue
        task = session.get(Task, run.task_id)
        producer = (task.producer_agent_id if task is not None else None) \
            or (task.owner_agent_id if task is not None else None)
        if producer and producer not in producers:
            producers.append(producer)
    return producers


def assert_verification_independence(session: Session, release: Release,
                                      reviewer_id: str) -> None:
    """成品包复验的独立性强制（09 第四章四项独立控制）。

    1. 产出者不得自签 —— 复验人不得是发布内容的产出者。
    2. 上下级回避 —— 复验人不得是产出者的直属上级，也不得是其下级。
    3. 独立复算 —— 复验主体必须不同于执行主体。

    这三项由服务端强制，不依赖岗位自觉。
    """
    producers = _release_producers(session, release)
    if not producers:
        return
    reviewer = session.get(Agent, reviewer_id)
    manager_id = reviewer.manager_agent_id if reviewer is not None else None
    for producer in producers:
        if producer == reviewer_id:
            raise ApiError("REVIEW_SELF_CONFLICT",
                           "复验人不得复验自己产出的交付包",
                           {"author_agent_id": producer,
                            "reviewer_agent_id": reviewer_id})
        if manager_id and manager_id == producer:
            raise ApiError("REVIEW_SELF_CONFLICT",
                           "直属上级不得复验下级产出的交付包",
                           {"author_agent_id": producer,
                            "reviewer_agent_id": reviewer_id})
        producer_agent = session.get(Agent, producer)
        if producer_agent is not None \
                and producer_agent.manager_agent_id == reviewer_id:
            raise ApiError("REVIEW_SELF_CONFLICT",
                           "不得复验直属下级产出的交付包",
                           {"author_agent_id": producer,
                            "reviewer_agent_id": reviewer_id})


def record_verification(session: Session, release: Release, *,
                        zip_sha256: str, target_environment: str,
                        results: list[dict], recorded_by: str) -> VerificationRecord:
    """登记成品包复验结果。

    zip_sha256 必须与冻结值一致：复验记录绑定的是「下载后的同一个包」。
    复验记录另存为与 ZIP 哈希绑定的外部验收记录（04 文档「交付包结构」章），
    落在 manifest 对象的 verification 段，不改写包内已冻结内容。
    """
    if not release.zip_sha256:
        raise ApiError("CONFLICT", "发布尚未冻结交付包，无法登记复验")
    if zip_sha256 != release.zip_sha256:
        raise ApiError("ARTIFACT_HASH_MISMATCH",
                       "复验包哈希与冻结值不一致",
                       {"expected": release.zip_sha256, "actual": zip_sha256})

    mandatory = set(mandatory_criteria(session, release.requirement_version_id))
    failed = []
    covered: set[str] = set()
    for r in results:
        if not isinstance(r, dict):
            continue
        cid = r.get("criterion_id")
        if not cid:
            continue
        status = r.get("status")
        if status not in ("accepted", "rework", "blocked"):
            raise ApiError("VALIDATION_FAILED",
                           "验收项结论只能是 accepted / rework / blocked",
                           {"criterion_id": cid, "status": status})
        covered.add(cid)
        if status != "accepted" and (cid in mandatory or r.get("mandatory")):
            failed.append(cid)
    # 强制验收项不齐即不得通过（04 文档「强制验收项不齐则不得冻结」）。
    missing = sorted(c for c in mandatory if c not in covered)
    failed.extend(missing)
    failed = list(dict.fromkeys(failed))
    verified = not failed

    record = VerificationRecord(
        verification_id=new_id("vf_"), release_id=release.release_id,
        zip_sha256=zip_sha256, target_environment=target_environment,
        verified=verified, failed_criterion_ids=failed,
        results=[r for r in results if isinstance(r, dict)],
        verified_at=iso(now()), recorded_by=recorded_by)
    return record


def persist_verification(release_id: str, record: VerificationRecord) -> dict:
    """把复验记录写入 manifest 对象的外部验收记录段并落盘。

    包内内容不可改写，因此这里改的是包外的 manifest.json 副本
    （storage_root/releases/<id>/manifest.json），交付包 ZIP 本身保持冻结。
    """
    manifest = load_manifest(release_id) or {}
    manifest["verification"] = {
        "verification_id": record.verification_id,
        "release_id": record.release_id,
        "zip_sha256": record.zip_sha256,
        "target_environment": record.target_environment,
        "verified": record.verified,
        "failed_criterion_ids": list(record.failed_criterion_ids),
        "results": list(record.results),
        "verified_at": record.verified_at,
        "recorded_by": record.recorded_by,
    }
    save_manifest(release_id, manifest)
    return manifest


def sign_release(session: Session, release: Release, *, decision: str,
                 reason: str, required_changes: list[str],
                 signer_agent_id: str) -> Signoff:
    """绑定不可变发布 ID 与 ZIP 哈希的签收记录。

    decision 取契约枚举 accepted / rejected：
    accepted → 状态迁移到 signed；rejected → 退回 draft，已冻结内容不改写。
    """
    if not release.zip_sha256:
        raise ApiError("CONFLICT", "发布尚未冻结交付包，不可签收")
    # signoff.signer_agent_id 外键指向 agent 表，不在册的主体写进去
    # 就是 FOREIGN KEY constraint failed —— 签收变成 500。
    require_known_agent(session, signer_agent_id, field="signer_agent_id")
    so = Signoff(
        signoff_id=new_id("sign_"), release_id=release.release_id,
        decision=decision, reason=reason, signer_agent_id=signer_agent_id,
        required_changes=list(required_changes or []), signed_at=now())
    session.add(so)
    session.flush()
    return so


def latest_signoff(session: Session, release_id: str) -> Signoff | None:
    return session.execute(
        select(Signoff).where(Signoff.release_id == release_id)
        .order_by(Signoff.signed_at.desc()).limit(1)).scalar_one_or_none()


def artifact_label(session: Session, artifact_version_id: str) -> str:
    av = session.get(ArtifactVersion, artifact_version_id)
    if av is None:
        return ""
    art = session.get(Artifact, av.artifact_id)
    return art.title if art is not None else av.object_key


def transition_release(release: Release, to_status: str, reason: str) -> None:
    """发布状态迁移，走 02 文档的发布状态机。

    frozen → release.ready → signed；复验失败或 CEO 退回 → draft。
    已签收为终态，不可再迁移（改动须生成新版本重新验收）。
    """
    try:
        check_transition("release", RELEASE_TRANSITIONS, release.status,
                         to_status, reason)
    except Exception as exc:
        raise ApiError("CONFLICT", str(exc),
                       {"from": release.status, "to": to_status}) from exc
    release.status = to_status


__all__ = [
    "VerificationRecord", "assemble_release", "load_manifest",
    "mandatory_criteria", "record_verification", "sign_release",
    "latest_signoff", "release_zip_path", "release_manifest_path",
    "artifact_label", "check_package_path", "save_manifest",
    "verification_of", "persist_verification", "transition_release",
    "assert_verification_independence", "_release_producers",
]
