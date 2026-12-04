# -*- coding: utf-8 -*-
"""复核登记与自动复核。

复核原本是纯手工的：任务推到 submitted 之后要有人主动调接口登记结论，
没人调，产物就躺在库里，交付物永远出不来。这里把复核登记抽成共享函数，
让 API 路由与自主执行链路共用同一份判定规则，并补上自动复核：

    任务 submitted → 找到最近一次完成的运行 → 读运行自带的校验结果
    → 全部通过则 accepted，否则 rework → 记录 Review 与 TestResult
    → 推进任务状态，返工的作业放回队列

但「产出者自己跑、自己判」不构成复核。判定依据必须是产出者之外的
第二次独立复算，因此这里接上了独立复核任务（见 independent_review.py）：

    产出任务 submitted → 建独立复核任务（异种子）→ 复核人执行
    → 产出任务的复核结论以复核任务的运行结果为依据

独立性约束不变，且自动复核同样受约束：产出者不得自签、上下级回避。
自动复核不降低复核的独立性要求 —— 它只是把「谁来点这个按钮」这件事
自动化，判定依据仍然是运行记录里那份带层级的校验结果。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import (
    AcceptanceCriterion,
    Agent,
    Review,
    Run,
    Task,
    TaskCriterion,
    TestResult,
)
from packages.shared.core import new_id, now
from packages.shared.errors import ApiError
from packages.shared.permissions import require_known_agent
from packages.shared.state_machine import REVIEW_VERDICTS

# 自动复核的行为主体。服务身份发起，实际复核人由规则选出并记名。
AUTONOMY_ACTOR = "service:autonomy"


# ---------- 共享复核登记 ----------

def producer_of(task: Task) -> str | None:
    """任务的产出者 —— 独立性检查的比对对象。

    复核任务的产出者是它的执行人（owner），不是它所复核的那个产出者。
    复核任务登记的 producer_agent_id 指向被复核的产出者，是派发时
    排除「产出者亲自复算」的依据；签收时比对的是谁做出了这份复算产物。
    """
    if task.review_only:
        return task.owner_agent_id or task.producer_agent_id
    return task.producer_agent_id or task.owner_agent_id


def check_review_independence(session: Session, task: Task,
                              reviewer_id: str) -> None:
    """独立性三项检查。命中即拒绝并登记研究诚信控制事件。

    产出者不得自签；直属上级不得复核下级；不得复核直属下级。
    产出者取 producer_agent_id，未登记时退回任务责任人 ——
    产出者字段缺失不等于可以由自己复核。
    """
    producer_id = producer_of(task)
    if not producer_id:
        return
    if producer_id == reviewer_id:
        _report_integrity_hit(session, task, rule="self_review",
                              subject_id=reviewer_id, action="denied")
        raise ApiError("REVIEW_SELF_CONFLICT", "复核人不得复核自己提交的产物",
                       {"author_agent_id": producer_id,
                        "reviewer_agent_id": reviewer_id})
    reviewer = session.get(Agent, reviewer_id)
    producer = session.get(Agent, producer_id)
    if reviewer is not None and reviewer.manager_agent_id == producer_id:
        _report_integrity_hit(session, task, rule="hierarchy_review",
                              subject_id=reviewer_id, action="denied")
        raise ApiError("REVIEW_SELF_CONFLICT", "直属上级不得复核下级产物",
                       {"author_agent_id": producer_id,
                        "reviewer_agent_id": reviewer_id})
    if producer is not None and producer.manager_agent_id == reviewer_id:
        _report_integrity_hit(session, task, rule="hierarchy_review",
                              subject_id=reviewer_id, action="denied")
        raise ApiError("REVIEW_SELF_CONFLICT", "不得复核直属下级的产物",
                       {"author_agent_id": producer_id,
                        "reviewer_agent_id": reviewer_id})


def _report_integrity_hit(session: Session, task: Task, *, rule: str,
                          subject_id: str, action: str) -> None:
    """独立性命中时登记研究诚信控制事件。

    事件留痕失败不得掩盖原本的独立性拒绝。
    """
    from packages.shared.ops import report_integrity_violation

    try:
        report_integrity_violation(session, rule=rule, subject_id=subject_id,
                                   object_id=task.task_id, action=action,
                                   actor_id="service:integrity",
                                   project_id=task.project_id)
    except Exception:
        session.rollback()


def record_review(session: Session, *, task_id: str, reviewer_id: str,
                  decision: str, results: list[dict] | None = None,
                  artifact_versions: list[str] | None = None,
                  next_actions: list[str] | None = None,
                  requirement_version_id: str | None = None,
                  independence_env_digest: str | None = None,
                  actor_id: str | None = None,
                  delivery_out: dict | None = None) -> Review:
    """登记一次复核结论。

    这是 API 路由与自动复核共用的唯一入口：结论枚举、独立性检查、
    Review 与 TestResult 落库、任务状态推进都在这里。

    delivery_out 给调用方一个回填自动交付结果的出口（复核通过时触发
    组包与复验）。留空则只触发不返回。
    """
    task = session.get(Task, task_id)
    if task is None:
        raise ApiError("NOT_FOUND", "任务不存在: " + task_id)

    if decision not in REVIEW_VERDICTS:
        raise ApiError("VALIDATION_FAILED",
                       "decision 只能是 accepted / rework / blocked",
                       {"decision": decision})

    # review.reviewer_agent_id 外键指向 agent 表。不在册的主体写进去
    # 就是 FOREIGN KEY constraint failed —— 复核结论变成 500。
    require_known_agent(session, reviewer_id, field="reviewer_id")

    check_review_independence(session, task, reviewer_id)

    items = list(results or [])
    failed: list[str] = []
    for r in items:
        if not isinstance(r, dict):
            continue
        if r.get("status") not in ("passed", "failed"):
            raise ApiError("VALIDATION_FAILED",
                           "验收项结果状态只能是 passed / failed")
        if r.get("status") == "failed" and r.get("criterion_id"):
            failed.append(r["criterion_id"])

    if decision == "accepted" and failed:
        raise ApiError("VALIDATION_FAILED", "存在未通过验收项，不得结论为 accepted",
                       {"failed_criterion_ids": failed})

    review = Review(
        review_id=new_id("rev_"), task_id=task_id,
        requirement_version_id=requirement_version_id
        or task.requirement_version_id,
        reviewer_agent_id=reviewer_id, decision=decision, results=items,
        artifact_versions=list(artifact_versions or []),
        next_actions=list(next_actions or []),
        independence_env_digest=independence_env_digest, created_at=now())
    session.add(review)
    session.flush()

    for r in items:
        if not isinstance(r, dict) or not r.get("criterion_id"):
            continue
        session.add(TestResult(
            test_result_id=new_id("tr_"), criterion_id=r["criterion_id"],
            review_id=review.review_id, expected=r.get("expected") or "",
            actual=r.get("actual") or "", status=r.get("status"),
            tolerance_applied=r.get("tolerance_applied"),
            evidence_ids=list(r.get("evidence_ids") or []), created_at=now()))
    session.flush()

    task_status = {"accepted": "accepted", "rework": "rework",
                   "blocked": "blocked"}[decision]
    from packages.shared.projects import transition_task

    transition_task(session, task_id=task_id, to_status=task_status,
                    expected_revision=task.revision,
                    actor_id=actor_id or reviewer_id,
                    reason="复核结论: " + decision,
                    evidence_refs=[{"review_id": review.review_id}])

    from packages.shared.audit import record_audit

    record_audit(session, project_id=task.project_id,
                 actor_id=actor_id or reviewer_id, action="review.record",
                 subject_type="review", subject_id=review.review_id,
                 detail={"decision": decision, "failed": failed})

    # 复核通过即自动交付：组包 → 清洁环境复验 → 项目推进到待签收。
    # CEO 只需再点一次签收。
    #
    # 为什么放在共享层而不是 API 路由：自动复核（auto_review_task）与
    # 人工复核（POST /v1/tasks/{id}/reviews）走的是同一个 record_review
    # 入口 —— 放在这里，两条路都会触发交付闭环。放在路由里，自动复核
    # 产出的包就出不来。
    if decision == "accepted" and not task.review_only:
        from packages.shared.delivery import auto_deliver

        try:
            delivery = auto_deliver(session, task_id)
        except Exception as exc:
            # 组包失败不推翻复核结论 —— 结论已经成立，产物与结论都还在，
            # 交付工程师可以重新发起。
            delivery = {"ok": False, "reason": "自动交付异常: %s" % exc}
        session.flush()
        if delivery_out is not None:
            delivery_out.update(delivery)

    return review


# ---------- 自动复核 ----------

def select_reviewer(session: Session, task: Task) -> str | None:
    """按规则选出复核人。

    规则：角色具备复核权限、在册在岗、不是产出者本人、不与产出者构成
    上下级关系。多个候选时取 agent_id 字典序最小的一个 —— 同样的名册
    得到同样的复核人，重放事件不会让复核结论换个来源。
    """
    from packages.db.models import Role

    producer_id = producer_of(task)
    candidates: list[str] = []
    roles = {r.role_id: r for r in session.execute(select(Role)).scalars()}
    for agent in session.execute(select(Agent)).scalars():
        if agent.status != "active":
            continue
        if agent.actor_type not in ("agent", "auditor"):
            continue
        role = roles.get(agent.role_id or "")
        if role is None or not role.can_review:
            continue
        if producer_id and agent.agent_id == producer_id:
            continue
        if producer_id:
            producer = session.get(Agent, producer_id)
            if producer is not None and producer.manager_agent_id == agent.agent_id:
                continue
            if agent.manager_agent_id == producer_id:
                continue
        candidates.append(agent.agent_id)
    if not candidates:
        return None
    return sorted(candidates)[0]


def task_criteria(session: Session, task: Task) -> list[AcceptanceCriterion]:
    """任务的验收项。

    优先取任务显式关联的验收项；未关联时退回该需求版本的验收项 ——
    需求版本冻结时登记的验收项对同版本下的任务同样成立。
    """
    criterion_ids = [c.criterion_id for c in session.execute(
        select(TaskCriterion).where(TaskCriterion.task_id == task.task_id)
    ).scalars()]
    if not criterion_ids:
        criterion_ids = [c.criterion_id for c in session.execute(
            select(AcceptanceCriterion).where(
                AcceptanceCriterion.requirement_version_id
                == task.requirement_version_id)
        ).scalars()]
    if not criterion_ids:
        return []
    return list(session.execute(
        select(AcceptanceCriterion).where(
            AcceptanceCriterion.criterion_id.in_(criterion_ids))
    ).scalars())


def latest_finished_run(session: Session, task_id: str) -> Run | None:
    """最近一次已结束的运行记录。"""
    return session.execute(
        select(Run).where(Run.task_id == task_id, Run.finished_at.isnot(None))
        .order_by(Run.attempt.desc(), Run.finished_at.desc()).limit(1)
    ).scalar_one_or_none()


def _latest_successful_run(session: Session, task_id: str) -> Run | None:
    """最近一次成功结束且留下校验结果的运行记录。"""
    rows = session.execute(
        select(Run).where(Run.task_id == task_id, Run.finished_at.isnot(None))
        .order_by(Run.attempt.desc(), Run.finished_at.desc())
    ).scalars().all()
    for r in rows:
        if r.exit_code == 0 and (r.validation_results or []):
            return r
    return None


def _reviewable_task(session: Session, task_id: str) -> Task | None:
    """待复核的产出任务。

    复核任务自己不在此列 —— 它的产出不产生新的复核任务。
    """
    task = session.get(Task, task_id)
    if task is None or task.review_only:
        return None
    return task


def auto_review_task(session: Session, task_id: str,
                     actor_id: str = AUTONOMY_ACTOR) -> dict | None:
    """对处于 submitted 的产出任务做一次自动复核。

    判定依据是「产出者那一轮」与「独立复算那一轮」的**比对**：

        产出任务 T 提交 → 建独立复核任务 R（异种子）
        → R 跑完 → 取两轮运行的测量值逐点比对
        → 差值在登记容差内即一致；有超出即判返工

    为什么不是「复算侧再对自己的判据投票一次」：实测 40 个种子，
    样本量 2e5 时复算侧有 19/40 个种子判不通过，1e6 时 2/40，
    4e6 时仍 2/40 —— 提高样本量不解决问题，失败点是 Wilson 半宽与
    登记容差同量级的那些点，落在容差边缘的概率是结构性的。那样做的
    后果是平台把抽样涨落当成缺陷，产出被反复冤枉返工。
    改为比对后，24 对种子 × 样本量 1e6/2e6/4e6，逐点差值都在
    登记容差内，一致率 24/24。

    产出者自己那一轮判不通过，仍是产出不合格 —— 那是产出侧的事实，
    与复算无关。

    返回复核结果字典；任务不处于 submitted、无可判定依据、独立复算
    尚未跑完、或无人可复核时返回 None —— 自动复核不阻塞主流程。
    """
    from packages.shared.independent_review import (
        compare_binary_results,
        compare_measurements,
        effective_seed,
        ensure_review_task,
        extract_measurements,
        independence_digest,
    )

    task = _reviewable_task(session, task_id)
    if task is None or task.status != "submitted":
        return None

    producer_run = latest_finished_run(session, task_id)
    if producer_run is None:
        return None
    producer_validations = list(producer_run.validation_results or [])
    if not producer_validations:
        # 运行没有留下分级校验结果，无从判定 —— 只能等人工复核。
        return None

    review_task = ensure_review_task(session, task_id)
    if review_task is None:
        # 建不出复核任务（无产出者、无工具、种子无从确定）。
        # 没有第二来源就不下结论 —— 产出者自己判自己的产物不算复核。
        return None

    review_run = latest_finished_run(session, review_task.task_id)
    if review_run is None:
        # 独立复算还没跑 —— 不下结论，等它跑完。
        return None
    review_validations = list(review_run.validation_results or [])
    if not review_validations:
        # 复算跑完但没留下校验结果（例如工具进程崩了）——
        # 无从比对，等复算任务返工重跑。
        return None

    # 产出侧自己判不通过的条目：产出不合格，与复算无关。
    failed_checks = [v for v in producer_validations
                     if v.get("status") != "passed"]

    # 两轮结果的比对。
    producer_measurements = extract_measurements(producer_validations)
    review_measurements = extract_measurements(review_validations)
    mismatches = compare_measurements(producer_measurements, review_measurements)
    mismatches += compare_binary_results(producer_validations,
                                         review_validations)

    # 「只有一侧有」的测量不判失配 —— 那是覆盖范围不同，不是结果冲突。
    # 但要记进后续动作，让复核人知道复算没覆盖到全部点位。
    hard_mismatches = [m for m in mismatches if not m.get("only_one")]
    soft_gaps = [m for m in mismatches if m.get("only_one")]

    criteria = task_criteria(session, task)
    evidence_ids = _evidence_of_run(session, producer_run.run_id)
    if review_run.run_id != producer_run.run_id:
        evidence_ids = evidence_ids + _evidence_of_run(session, review_run.run_id)

    results: list[dict[str, Any]] = []
    if criteria:
        for c in criteria:
            results.append({
                "criterion_id": c.criterion_id,
                "status": "failed" if (failed_checks or hard_mismatches)
                else "passed",
                "expected": c.expected or c.description or "",
                "actual": _judgement_actual(failed_checks, hard_mismatches),
                "tolerance_applied": c.tolerance_ref,
                "evidence_ids": evidence_ids,
            })
    else:
        # 没有验收项可挂时，逐条记录产出侧的校验结果。
        for v in producer_validations:
            results.append({
                "criterion_id": "",
                "status": "passed" if v.get("status") == "passed" else "failed",
                "expected": str(v.get("expected") or ""),
                "actual": str(v.get("actual") or ""),
                "evidence_ids": evidence_ids,
            })

    decision = "rework" if (failed_checks or hard_mismatches) else "accepted"
    reviewer_id = _pick_reviewer(session, task, review_task)
    if reviewer_id is None:
        return None

    next_actions: list[str] = []
    if failed_checks:
        next_actions.append("按失败条目修正后重新执行")
    if hard_mismatches:
        next_actions.append("独立复算与产出结果在登记容差外不一致，排查实现或参数")
    if soft_gaps:
        next_actions.append("独立复算未覆盖全部测量点位，需确认覆盖范围")

    delivery: dict = {}
    review = record_review(
        session, task_id=task_id, reviewer_id=reviewer_id, decision=decision,
        results=results,
        artifact_versions=[r.get("ref") for r in (review_run.output_refs or [])
                           if isinstance(r, dict) and r.get("ref")],
        next_actions=next_actions,
        independence_env_digest=independence_digest(
            session, review_run,
            effective_seed(session, review_task)),
        actor_id=actor_id, delivery_out=delivery)

    if decision == "rework":
        # 返工：作业放回队列，等待下一轮执行。任务由 rework → ready
        # → queued 的路径重新入队。
        from packages.shared.autonomy import requeue_job

        requeue_job(session, task_id, reason="自动复核未通过")

    # 复核任务自身收尾：它的工作（独立复算）已经完成，结论已入 Review。
    # 不收尾的话，复核任务永远停在 submitted，看起来像「还在等复核」——
    # 而它等的是自己产出的那份比对，比对早就做完了。
    _close_review_task(session, review_task, review.review_id)

    return {"review_id": review.review_id, "task_id": task_id,
            "decision": decision, "reviewer_id": reviewer_id,
            "source": "independent_recompute",
            "review_task_id": review_task.task_id,
            "basis_run_id": review_run.run_id,
            "producer_run_id": producer_run.run_id,
            "failed_checks": [v.get("criterion") for v in failed_checks],
            "mismatches": hard_mismatches,
            "coverage_gaps": soft_gaps,
            "delivery": delivery}


def _close_review_task(session: Session, review_task: Task,
                       review_id: str) -> None:
    """复核任务收尾：submitted → accepted。

    复核任务不做二次复核（它的产出不产生新的复核任务），它的工作在
    「复算跑完并纳入结论」那一刻就结束了。结论的证据指向产出任务的
    复核记录，收尾时一并登记。
    """
    from packages.shared.projects import transition_task

    if review_task.status != "submitted":
        return
    try:
        transition_task(session, task_id=review_task.task_id,
                        to_status="accepted",
                        expected_revision=review_task.revision,
                        actor_id=AUTONOMY_ACTOR,
                        reason="独立复算完成，结论已登记: " + review_id,
                        evidence_refs=[{"review_id": review_id}])
    except ApiError:
        # 收尾失败不掩盖已经登记的复核结论。
        pass


def _judgement_actual(failed_checks: list[dict],
                      mismatches: list[dict]) -> str:
    """复核结论的实际值说明。"""
    parts = []
    if failed_checks:
        parts.append("产出侧未通过：" + "；".join(
            str(v.get("criterion")) for v in failed_checks))
    if mismatches:
        parts.append("复算不一致：" + "；".join(
            "%s@%s %s 差 %.3g（界 %.3g）" % (
                m.get("criterion"), m.get("point"), m.get("field"),
                m.get("delta") or 0.0, m.get("limit") or 0.0)
            for m in mismatches))
    if not parts:
        return "产出与独立复算在登记容差内一致"
    return "；".join(parts)


def _pick_reviewer(session: Session, task: Task,
                   review_task: Task | None) -> str | None:
    """复核人。

    有独立复核任务时以它的实际执行人为准 —— 真正重算过的人才签这个结论。
    该执行人若与产出者构成自签或上下级关系，登记研究诚信事件并拒绝，
    不降级到别的复核人：换一个签收人不会让违规的复算变合法。

    没有独立复核任务时按规则选出复核人。
    """
    if review_task is not None and review_task.owner_agent_id:
        owner = review_task.owner_agent_id
        try:
            check_review_independence(session, task, owner)
        except ApiError:
            return None
        return owner
    return select_reviewer(session, task)


def _evidence_of_run(session: Session, run_id: str) -> list[str]:
    """一次运行登记的证据 id。"""
    from packages.db.models import Evidence

    rows = session.execute(
        select(Evidence).where(Evidence.run_id == run_id)).scalars().all()
    return [e.evidence_id for e in rows]


def auto_review_submitted(session: Session,
                          actor_id: str = AUTONOMY_ACTOR) -> list[dict]:
    """扫描全部 submitted 任务并自动复核。返回复核结果列表。"""
    tasks = session.execute(
        select(Task).where(Task.status == "submitted")).scalars().all()
    out: list[dict] = []
    for t in tasks:
        result = auto_review_task(session, t.task_id, actor_id=actor_id)
        if result is not None:
            out.append(result)
    return out


__all__ = ["AUTONOMY_ACTOR", "check_review_independence", "producer_of",
           "record_review", "select_reviewer", "task_criteria",
           "latest_finished_run", "auto_review_task", "auto_review_submitted"]
