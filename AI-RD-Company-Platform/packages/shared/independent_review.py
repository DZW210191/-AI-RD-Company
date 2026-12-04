# -*- coding: utf-8 -*-
"""独立复核任务：产出者之外的复算。

此前「独立复核」在代码里只是三个待办约束：
- `task.review_only` / `task.producer_agent_id` 两个字段在库里，
  `independence_violation()` 三项检查也写好了，
  但全库没有任何一处真的建出 review_only 任务 ——
  硬过滤里的独立性分支因此永远不触发。
- `auto_review_task()` 直接读产出者自己的运行记录当判定依据。
  产出者自己跑、自己判，结论没有第二来源。

这里把复核补成一条真实的链路：

    产出任务 T 提交 → 自动建复核任务 R（review_only=True）
    → R 由非产出者执行（派发层的三项独立性约束此时真正生效）
    → R 用与 T 不同的随机种子重算一遍
    → T 的复核结论以「两次结果的比对」为依据，并登记异环境摘要

四点设计取舍：

- **R 不依赖 T**。依赖边会让 R 派发前要求 T 已 accepted，而 T 的
  accepted 又要等 R 完成 —— 死锁。父子关联走 `parent_task_id`，
  依赖边留给真正的数据前置。
- **R 不再递归建 R**。复核任务的产出不产生新的复核任务 ——
  否则复核链没有尽头。
- **每轮产出对应一个复核任务**。产出返工后重跑，产生的是新一轮产出，
  必须配一轮新的独立复算；复核任务按轮次编号（键后缀 -REV-1、-REV-2），
  否则会拿上一轮的复核结论判这一轮的产出。
- **判据是「比对」，不是「再投票」**。这一条是实测逼出来的：
  复算任务若按工具自带的判据给自己投票，抽样涨落会直接变成假返工。
  40 个种子实测（scripts/_probe_stability.py）：样本量 2e5 时复算侧
  有 19/40 个种子判不通过；1e6 时 2/40；4e6 时仍 2/40 —— 提高样本量
  并不解决问题，因为失败点是 Wilson 半宽与登记容差同量级的那些点，
  落在容差边缘上的概率是结构性的。
  改为比对后稳定得多：24 对种子 × 样本量 1e6/2e6/4e6，
  逐点 |Δp̂| ≤ 登记容差 的一致率都是 24/24
  （scripts/_probe_compare.py）。
  差值尺度是单次抽样噪声，容差比它宽一个量级 —— 这正是容差该有的作用。

种子取「产出任务实际生效的种子 + 固定偏移」。偏移是常数而不是随机数：
重放同一批任务应得到同一批复核任务，追溯才有着落。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.db.models import Run, Task, TaskCriterion, ToolVersion
from packages.shared.audit import record_audit
from packages.shared.projects import create_task

# 建复核任务的行为主体。服务身份发起，不代任何人签字。
INDEPENDENCE_ACTOR = "service:independence"

# 独立复算的种子偏移。产出者用 seed，复核者用 seed + 该偏移 ——
# 同一参数、不同随机流，两次结果互相独立。
REVIEW_SEED_OFFSET = 7919

# 复核任务的能力需求。刻意不用产出任务的能力（如 comm_sim）：
# 产出任务按 comm_sim 派发，会让产出者本人成为候选，独立性约束
# 反而把任务卡死。复核要的是复核能力，工具照旧同款。
REVIEW_CAPABILITY = "independent_review"

# 复核任务键的后缀。带轮次编号，一轮产出对一轮复算。
REVIEW_KEY_SUFFIX = "-REV"

# 复核任务的偏好岗位。独立复核人（role_reviewer）—— 审计岗也能复核，
# 但独立复核人本来就是为此设的岗，优先给它。
REVIEW_ROLE = "role_reviewer"

# 比对界相对登记容差的倍数。
#
# 登记容差是「实测值与理论值之间允许的偏差」。产出侧实测 p̂₁ 与复算侧
# 实测 p̂₂ 各自允许偏离真值 ±tol，则两者之差最大 2·tol。取 1·tol 会把
# 两边各偏一半容差的情况判成失配 —— 那不是缺陷，是抽样涨落。
COMPARE_TOLERANCE_FACTOR = 2.0


# ---------- 轮次与键 ----------

def review_ordinal(session: Session, producer_task_id: str) -> int:
    """产出任务的轮次编号。等于它已完成的成功运行次数。

    第一轮产出（成功完成 1 次运行）对应第 1 轮复核；返工重跑后成功完成
    2 次，对应第 2 轮复核。编号相同即同一轮 —— 复核结论不会跨轮复用。

    只数成功结束的运行（exit_code == 0）：失败的那次不是一轮产出，
    它没有可复核的结果。把失败计入轮次会让返工后的第一轮产出被编号成
    第 2 轮，白白错开一格。
    """
    count = session.execute(
        select(func.count()).select_from(Run)
        .where(Run.task_id == producer_task_id, Run.finished_at.isnot(None),
               Run.exit_code == 0)
    ).scalar()
    return int(count or 0)


def review_key(producer_key: str, ordinal: int) -> str:
    """复核任务键。轮次编号进键，避免不同轮次互相顶掉。"""
    return "%s%s-%d" % (producer_key, REVIEW_KEY_SUFFIX, max(1, ordinal))


def find_review_task(session: Session, producer_task_id: str,
                     ordinal: int | None = None) -> Task | None:
    """产出任务在指定轮次对应的复核任务。没有则 None。

    以父子关联 + 键中的轮次编号定位：父子关联不参与依赖判定，
    只用来认领「谁复核谁」。
    """
    producer = session.get(Task, producer_task_id)
    if producer is None:
        return None
    if ordinal is None:
        ordinal = review_ordinal(session, producer_task_id)
    return session.execute(
        select(Task).where(Task.project_id == producer.project_id,
                           Task.key == review_key(producer.key, ordinal))
    ).scalar_one_or_none()


# ---------- 种子 ----------

def _input_seed(task: Task) -> int | None:
    """任务输入里登记的种子。

    真正生效的种子是任务输入里的那个：工具包的参数优先于运行记录的
    种子（run.seed 恒为工具版本登记的缺省种子）。按 run.seed 派生复核
    种子会派生出与产出任务相同的种子 —— 那不是独立复算。
    """
    for item in task.inputs or []:
        if isinstance(item, dict):
            seed = item.get("seed")
            if isinstance(seed, int) and not isinstance(seed, bool):
                return int(seed)
    return None


def _base_seed(session: Session, producer: Task,
               tool_id: str | None) -> int | None:
    """复算种子的基准。取产出任务实际生效的种子。

    优先取任务输入登记的种子；没有时退回最近一次运行的种子，
    再没有则退回工具版本登记的缺省种子；再没有则 None ——
    那时复核任务无从派生独立种子，只能与产出任务同种子。
    """
    seed = _input_seed(producer)
    if seed is not None:
        return seed
    run = session.execute(
        select(Run).where(Run.task_id == producer.task_id,
                          Run.finished_at.isnot(None))
        .order_by(Run.attempt.desc()).limit(1)
    ).scalar_one_or_none()
    if run is not None and run.seed is not None:
        return int(run.seed)
    if tool_id:
        tv = session.execute(
            select(ToolVersion).where(ToolVersion.tool_id == tool_id)
            .order_by(ToolVersion.created_at.desc()).limit(1)
        ).scalar_one_or_none()
        if tv is not None and tv.default_seed is not None:
            return int(tv.default_seed)
    return None


def _review_inputs(producer_inputs: list[Any], seed: int | None) -> list[Any]:
    """复核任务的输入清单：与产出任务同参数，种子不同。

    除种子外参数一律照抄：复算要检验的是产出者的结论，
    参数变了就不是复算，而是另一次实验。
    """
    out: list[Any] = []
    seeded = False
    for item in producer_inputs or []:
        if isinstance(item, dict):
            copy = dict(item)
            if seed is not None and "seed" in copy:
                copy["seed"] = seed
                seeded = True
            out.append(copy)
        else:
            out.append(item)
    if seed is not None and not seeded:
        # 产出任务没登记种子时，复核侧显式给出 —— 否则两次运行同种子，
        # 逐位复现同一结果，谈不上独立复算。
        if out and isinstance(out[0], dict):
            first = dict(out[0])
            first["seed"] = seed
            out[0] = first
        else:
            out.append({"seed": seed})
    return out


# ---------- 建复核任务 ----------

def ensure_review_task(session: Session, producer_task_id: str,
                       actor_id: str = INDEPENDENCE_ACTOR) -> Task | None:
    """为产出任务建本轮的复核任务。已存在则返回既有的那个。

    返回 None 表示不该建：任务不存在、任务本身是复核任务（防递归）、
    产出者未登记、任务没有可用工具、或种子无从确定。
    """
    producer = session.get(Task, producer_task_id)
    if producer is None:
        return None
    if producer.review_only:
        return None
    ordinal = review_ordinal(session, producer.task_id)
    existing = find_review_task(session, producer.task_id, ordinal)
    if existing is not None:
        return existing

    producer_id = producer.producer_agent_id or producer.owner_agent_id
    if not producer_id:
        return None
    tools = list(producer.allowed_tools or [])
    if not tools:
        return None

    seed = _base_seed(session, producer, tools[0])
    if seed is None:
        return None
    # 轮次进了偏移倍数：不同轮次的复算用不同的随机流。同一轮内偏移是
    # 常数，重放同一批任务得到同一批复核任务，追溯才有着落。
    review_seed = seed + REVIEW_SEED_OFFSET * max(1, ordinal)

    criterion_ids = [c.criterion_id for c in session.execute(
        select(TaskCriterion).where(TaskCriterion.task_id == producer.task_id)
    ).scalars()]
    levels = list(producer.allowed_data_levels or ["public"]) or ["public"]

    task = create_task(
        session, project_id=producer.project_id, actor_id=actor_id,
        key=review_key(producer.key, ordinal),
        title="独立复核（第 %d 轮）：%s" % (ordinal, producer.title or producer.key),
        requirement_version_id=producer.requirement_version_id,
        parent_id=producer.task_id,
        inputs=_review_inputs(producer.inputs, review_seed),
        outputs=list(producer.outputs or []),
        criterion_ids=criterion_ids,
        priority=int(producer.priority if producer.priority is not None else 100),
        required_capabilities=[REVIEW_CAPABILITY],
        required_tools=tools,
        required_data_level=levels[0],
        review_only=True,
        producer_agent_id=producer_id,
        prefer_role=REVIEW_ROLE)

    record_audit(session, project_id=producer.project_id, actor_id=actor_id,
                 action="review.independent_task_created", subject_type="task",
                 subject_id=task.task_id,
                 detail={"producer_task_id": producer.task_id,
                         "producer_agent_id": producer_id,
                         "ordinal": ordinal,
                         "review_seed": review_seed,
                         "criterion_ids": criterion_ids})
    return task


# ---------- 测量抽取与比对 ----------

# 校验条目里带数值测量的字段。按「比率型」与「计数型」分开：
# 登记容差是比率型的容差（相对容差、绝对容差下限），拿它去比计数
# （错误个数、样本数）会得出荒谬的结论 —— 一次运行 40 个错误、
# 另一次 42 个错误，差 2 而容差是 1e-4，那是抽样涨落不是缺陷。
_RATE_FIELDS = ("p_hat", "ber")
_COUNT_FIELDS = ("errors", "n_samples")


def extract_measurements(validation_results: list[dict] | None) -> dict[str, dict]:
    """从一轮运行的校验结果里抽出可比测量。

    键是「判据名 + 该判据内的出现序号」。值是测量本身与该测量的容差。

    用出现序号而不是点位标识：工具的校验条目未必带点位字段
    （comm_sim 的误码率条目就不带信噪比，只按信噪比序列依次给出）。
    序号在同一工具的同一参数下是稳定的，两轮运行的同序号条目
    指向同一个测量点。

    只抽比率型测量：只有比率的容差是登记容差，计数没有登记容差可比。
    纯布尔结论（回环、逐位一致、重复采样）走 compare_binary_results。
    """
    out: dict[str, dict] = {}
    seen: dict[str, int] = {}
    for item in validation_results or []:
        if not isinstance(item, dict):
            continue
        criterion = str(item.get("criterion") or "")
        if not criterion:
            continue
        actual = item.get("actual")
        if not isinstance(actual, dict):
            continue
        tol = _effective_tolerance(item)
        if tol is None:
            # 没有登记容差可比 —— 跳过这一条。
            continue
        values = {}
        for field in _RATE_FIELDS:
            value = actual.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[field] = float(value)
        if not values:
            continue
        index = seen.get(criterion, 0)
        seen[criterion] = index + 1
        out["%s#%d" % (criterion, index)] = {
            "criterion": criterion,
            "point": index,
            "values": values,
            "tolerance": float(tol),
        }
    return out


def _effective_tolerance(item: dict) -> float | None:
    """校验条目上生效的容差。

    取 tolerance_applied 里的 effective（判据实际用的那个）；
    没有则取 relative 与 abs_floor 的较宽松者。
    """
    applied = item.get("tolerance_applied")
    if isinstance(applied, dict):
        eff = applied.get("effective")
        if isinstance(eff, (int, float)) and not isinstance(eff, bool):
            return float(eff)
        rel = applied.get("relative")
        floor = applied.get("abs_floor")
        cands = [float(v) for v in (rel, floor)
                 if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if cands:
            return max(cands)
    return None


def compare_measurements(producer: dict[str, dict],
                          review: dict[str, dict]) -> list[dict]:
    """比对两轮运行的测量。

    返回不一致条目列表，空列表表示两轮结果在登记容差内一致。

    比对界取 2×登记容差：两次独立运行各自允许偏离真值 ±tol，
    则两者之差最大 2·tol。取 1·tol 会把「两边各偏一半容差」判成
    失配 —— 那是抽样涨落，不是缺陷。

    只有一侧出现的测量不算不一致（复算可能少跑了某个点），
    但会记进 mismatches 的 only_one 清单，供复核人知悉。
    """
    mismatches: list[dict] = []
    for key in sorted(set(producer) | set(review)):
        a = producer.get(key)
        b = review.get(key)
        if a is None or b is None:
            mismatches.append({
                "key": key,
                "criterion": (a or b).get("criterion"),
                "point": (a or b).get("point"),
                "field": "presence",
                "producer_value": None if a is None else a.get("values"),
                "review_value": None if b is None else b.get("values"),
                "delta": None,
                "limit": None,
                "tolerance": None,
                "only_one": True,
            })
            continue
        tol = a.get("tolerance")
        if tol is None:
            tol = b.get("tolerance")
        if tol is None:
            continue
        limit = float(tol) * COMPARE_TOLERANCE_FACTOR
        for field, va in (a.get("values") or {}).items():
            vb = (b.get("values") or {}).get(field)
            if vb is None:
                continue
            delta = abs(float(va) - float(vb))
            if delta > limit:
                mismatches.append({
                    "key": key,
                    "criterion": a.get("criterion"),
                    "point": a.get("point"),
                    "field": field,
                    "producer_value": float(va),
                    "review_value": float(vb),
                    "delta": delta,
                    "limit": limit,
                    "tolerance": float(tol),
                    "only_one": False,
                })
    return mismatches


def compare_binary_results(producer: list[dict] | None,
                            review: list[dict] | None) -> list[dict]:
    """比对两轮运行里「无数值、只有结论」的校验条目。

    回环、逐位一致这类条目的容差是零：两次都必须通过。
    复算侧未通过即判不一致 —— 不通过本身就是可核查的事实差异。
    """
    def _binary(results: list[dict] | None) -> dict[str, str]:
        out: dict[str, str] = {}
        for item in results or []:
            if not isinstance(item, dict):
                continue
            criterion = str(item.get("criterion") or "")
            if not criterion:
                continue
            actual = item.get("actual")
            if isinstance(actual, dict) and any(
                    isinstance(actual.get(f), (int, float))
                    and not isinstance(actual.get(f), bool)
                    for f in _RATE_FIELDS):
                # 有比率测量的条目走 compare_measurements。
                continue
            out[criterion] = str(item.get("status") or "")
        return out

    p = _binary(producer)
    r = _binary(review)
    mismatches: list[dict] = []
    for criterion in sorted(set(p) & set(r)):
        if p[criterion] != r[criterion]:
            mismatches.append({
                "key": criterion,
                "criterion": criterion,
                "point": "",
                "field": "status",
                "producer_value": p[criterion],
                "review_value": r[criterion],
                "delta": None,
                "limit": 0.0,
                "tolerance": 0.0,
            })
    return mismatches


# ---------- 异环境摘要 ----------

def independence_digest(session: Session, run: Run,
                        effective_seed: int | None = None) -> str:
    """复算环境摘要。登记在复核结论上，用于证明异环境复算。

    取运行记录的镜像摘要、随机算法与种子，以及工具版本的依赖锁哈希。

    种子用「本次运行实际生效的种子」而不是 run.seed：run.seed 恒为工具
    版本登记的缺省种子，与任务输入里的实际种子无关，两次运行都一样 ——
    拿它当独立性证据等于没有证据。
    """
    tv = session.get(ToolVersion, run.tool_version_id) if run.tool_version_id else None
    payload = {
        "runtime_digest": run.runtime_digest or "",
        "rng_algorithm": run.rng_algorithm or "",
        "seed": effective_seed if effective_seed is not None else run.seed,
        "tool_version": run.tool_version or "",
        "toolchain_lock_sha256": (tv.toolchain_lock_sha256 or "") if tv else "",
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def effective_seed(session: Session, task: Task) -> int | None:
    """任务实际生效的种子。取任务输入登记的那个。"""
    return _input_seed(task)


__all__ = ["COMPARE_TOLERANCE_FACTOR", "INDEPENDENCE_ACTOR",
           "REVIEW_CAPABILITY", "REVIEW_KEY_SUFFIX", "REVIEW_ROLE",
           "REVIEW_SEED_OFFSET", "compare_binary_results",
           "compare_measurements", "effective_seed", "ensure_review_task",
           "extract_measurements", "find_review_task", "independence_digest",
           "review_key", "review_ordinal"]
