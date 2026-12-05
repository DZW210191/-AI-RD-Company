# -*- coding: utf-8 -*-
"""需求理解：CEO 指令 → 意图解析 → 待澄清 → 需求版本冻结。

此前 CEO 提交的指令只留了一句摘要，指令正文从未被存下来 —— 模型读不到
CEO 说了什么，验收项只能由人手工填写，「需求理解」这一环根本不存在。
澄清表与事件类型早已登记，却没有任何代码往里写过一行。

这里把链路接上：

    提交指令 → 正文落对象存储 → 模型理解 → 澄清问题落表 → CEO 答复
             → 并入答复再理解 → 冻结需求版本 → 交给分解器拆任务

三条硬约束：

- 正文只存对象存储，库里留摘要与引用。指令正文不与业务表混存，
  与记忆条目「内容引用 + 内容哈希」的约定一致。
- 无据不建：模型不可用、输出不合规时一律不冻结需求版本、不建澄清问题，
  留审计痕迹说明为什么没做。平台宁可空着，也不编造验收项。
- 幂等：同一指令只理解一次；答复后的再理解不重复落已答复的问题。

澄清有答复期限。澄清问题只要还剩一条没答，指令就永远停在 clarifying ——
CEO 沉默一次，整条需求链就永久停摆。期限到期后公司自主定稿，
未答复的缺口如实记进需求版本，由复核与交付环节照着核对。

事件只复用已登记的类型（direction.submitted、direction.analyzed、
direction.clarification_requested、direction.clarification_answered、
requirement.frozen），不新增事件类型 —— 事件目录的计数是契约门禁的一部分。
"""
from __future__ import annotations

import datetime
import os
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Agent, Clarification, Direction, RequirementVersion
from packages.shared.audit import record_audit
from packages.shared.clarify_dedup import filter_near_duplicates
from packages.shared.core import as_utc, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.projects import (
    _constraints_with_registry,
    delivery_formats,
    freeze_requirement,
    submit_direction,
)
from packages.shared.tolerance import (
    DEFAULT_TOLERANCE_REF,
    check_criteria,
    describe_for_prompt,
)

# 需求理解的行为主体。服务身份发起，不代任何人签字。
INTAKE_ACTOR = "service:intake"

# 承担指令理解分析的岗位。系统分析师具备需求理解能力。
ANALYZER_AGENT_ID = "agent:analyst"

# 指令正文在对象存储中的相对键前缀。
INSTRUCTION_PREFIX = "directions"

# 指令正文的对象键。
def instruction_key(direction_id: str) -> str:
    return "%s/%s.txt" % (INSTRUCTION_PREFIX, os.path.basename(direction_id))


# ---------- 正文存取 ----------

def store_instruction(session: Session, direction_id: str, text: str) -> str:
    """把指令正文写入对象存储，返回对象键。

    正文不进业务表：指令正文是 CEO 的原话，业务表里留摘要与引用，
    引用可解、正文可查，两者不混存。
    """
    from packages.shared.core import settings

    key = instruction_key(direction_id)
    root = os.path.abspath(settings.storage_root)
    path = os.path.join(root, key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return key


def load_instruction(session: Session, direction: Direction) -> str:
    """读回指令正文。正文对象缺失时返回空串，不抛错。

    读不回正文时不能编造：调用方据此判定该指令不可理解。
    """
    from packages.shared.core import settings

    ref = direction.instruction_ref or ""
    if not ref or ref.startswith("memory/"):
        # 旧数据：只有假引用，没有正文。
        return ""
    root = os.path.abspath(settings.storage_root)
    path = os.path.abspath(os.path.join(root, ref))
    if not path.startswith(root + os.sep):
        return ""
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        return fh.read()


# ---------- 提交 ----------

def submit_instruction(session: Session, *, project_id: str, instruction: str,
                       actor_id: str, target_os: str,
                       delivery_format: list[str], budget: dict[str, Any],
                       deadline=None, attachments: list[str] | None = None
                       ) -> Direction:
    """提交指令并落正文。

    与 projects.submit_direction 的差别只有一处：正文真落盘，且补发
    direction.submitted 事件 —— 事件目录里登记了这个类型，此前没人发过。
    """
    d = submit_direction(
        session, project_id=project_id, instruction=instruction,
        actor_id=actor_id, target_os=target_os, delivery_format=delivery_format,
        budget=budget, deadline=deadline, attachments=attachments)
    key = store_instruction(session, d.direction_id, instruction)
    d.instruction_ref = key
    session.flush()

    append_event(session, project_id=d.project_id, type="direction.submitted",
                 actor_id=actor_id,
                 payload={"direction_id": d.direction_id,
                          "instruction_digest": d.instruction_digest,
                          "attachment_ids": list(d.attachment_ids or [])})
    record_audit(session, project_id=d.project_id, actor_id=actor_id,
                 action="direction.submit", subject_type="direction",
                 subject_id=d.direction_id,
                 detail={"digest": d.instruction_digest,
                         "instruction_ref": key})
    return d


# ---------- 模型理解 ----------

# 模型输出的 schema。字段与本模块的校验一一对应。
#
# 嵌套项不设 additionalProperties: False —— 模型爱给交付物加 notes /
# content_columns 这类描述字段，一个多余的说明字段不该让整批验收标准作废。
# 平台只读自己认识的字段，多余的键在冻结时自然被丢掉。
ANALYSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["intent_summary", "deliverables", "acceptance_criteria",
                 "clarifications"],
    "properties": {
        "intent_summary": {"type": "string"},
        "deliverables": {
            "type": "array",
            "minItems": 1,
            "maxItems": 12,
            "items": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string"},
                    "format": {"type": "string"},
                    "description": {"type": "string"},
                },
            },
        },
        "constraints": {"type": "object"},
        "acceptance_criteria": {
            "type": "array",
            "minItems": 1,
            "maxItems": 12,
            "items": {
                "type": "object",
                "required": ["criterion_key", "expected", "procedure"],
                "properties": {
                    "criterion_key": {"type": "string"},
                    "expected": {"type": "string"},
                    "procedure": {"type": "string"},
                    "mandatory": {"type": "boolean"},
                    "target_environment": {"type": "string"},
                    "verification_level": {"type": "string"},
                    "tolerance_ref": {"type": "string"},
                },
            },
        },
        "confidence_by_dimension": {"type": "object"},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "clarifications": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "required": ["dimension", "question"],
                "properties": {
                    "dimension": {"type": "string"},
                    "question": {"type": "string"},
                    "blocking": {"type": "boolean"},
                },
            },
        },
    },
}

SYSTEM_PROMPT = (
    "你是科研公司的需求理解岗位。读 CEO 的原始指令，产出：意图摘要、交付物清单、"
    "可判定的验收条件草案、以及真正影响方案的关键澄清问题。"
    "验收条件必须可判定 —— 写出期望结果与验证过程，不要写「质量良好」这类无法验证的话。"
    "指令本身信息不足时，用 clarifications 提问；一个问题只问一件事。"
    "只输出 JSON。"
)

# 输出模板。字段名写死 —— 模型爱用 acceptance / deliverables 等变体写法，
# 与 schema 不符整批作废，模板比措辞管用。
OUTPUT_TEMPLATE = """{
  "intent_summary": "一句话说明 CEO 要什么",
  "deliverables": [
    {"name": "误码率数据 CSV", "kind": "data", "format": "csv"}
  ],
  "constraints": {"target_os": "linux"},
  "acceptance_criteria": [
    {
      "criterion_key": "DEC-A",
      "expected": "实测误码率落在理论值登记容差内",
      "procedure": "Wilson 区间 99% 双向判定",
      "mandatory": true,
      "target_environment": "clean-room",
      "verification_level": "L2",
      "tolerance_ref": "relative_tolerance"
    }
  ],
  "confidence_by_dimension": {"objective": 0.8, "scope": 0.7, "acceptance": 0.6},
  "assumptions": ["BPSK 单体制"],
  "clarifications": [
    {"dimension": "scope", "question": "误码率下限要测到多少？", "blocking": true}
  ]
}"""

# 澄清轮次上限。模型每轮都能基于答复追出新的问题，CEO 永远答不完 ——
# 澄清是收敛过程，不是无限追问。超过上限后要求模型按已确认信息定稿，
# 剩余缺口写进 assumptions，不再阻塞需求冻结。
MAX_CLARIFICATION_ROUNDS = 3

# 澄清答复期限（秒）。到期后公司自主定稿，不再等 CEO。
#
# 为什么需要它：澄清问题只要还剩一条没答，指令就永远停在 clarifying ——
# pending_directions 会跳过有未答复问题的指令，analyze_direction 也只在
# 全部答完时才冻结。于是 CEO 只要沉默一次，整条需求链就永久停摆：
# 没有需求版本就没有任务、没有任务就没有交付。轮次上限救不了这个局面，
# 因为轮次只在「全部答完」之后才增长。
#
# 期限的意义是把「CEO 不回话」从死锁降级为「公司按工程默认定稿，
# 缺口如实记账」。CEO 之后仍可答复，答复会触发重新理解。
CLARIFICATION_SILENCE_SECONDS = 24 * 3600

# 单次理解的输出上限。验收条件与澄清问题加起来容易超长，
# 默认的 2048 token 会让 JSON 在中途截断 —— 截断的 JSON 解析不出来。
MAX_OUTPUT_TOKENS = 8192


def build_prompt(instruction: str, target_os: str, delivery_format: list[str],
                 answered: list[dict[str, Any]],
                 pending: list[dict[str, Any]] | None = None,
                 final_round: bool = False) -> str:
    """装配理解提示词。正文只进提示词，不进日志。

    final_round 为 True 时要求模型定稿：不再提问，缺口按合理默认处理。

    pending 是已提出但 CEO 尚未答复的问题。**必须一并告诉模型** ——
    模型看不到待答复的问题时，只能凭记忆重问，换个措辞就变成一条新的
    待办。实测一条指令累积 25 个澄清问题，「PNG 规格」被问了 3 遍，
    全是这么来的。
    """
    parts = ["CEO 原始指令：\n%s" % instruction]
    parts.append("目标操作系统：%s" % (target_os or "未指定"))
    parts.append("交付格式要求：%s" % ("、".join(delivery_format) or "未指定"))
    if answered:
        parts.append("CEO 已答复的澄清（据此直接采用，不要重复提问）：")
        for item in answered:
            parts.append("  [%s] %s\n    答复：%s" % (item.get("dimension") or "",
                                                   item.get("question") or "",
                                                   item.get("answer") or ""))
    if pending:
        parts.append("已提出但尚未答复的问题（CEO 手上已经有了这些待办，"
                     "不要换个说法再问一遍）：")
        for item in pending:
            parts.append("  [%s] %s" % (item.get("dimension") or "",
                                       item.get("question") or ""))
    if final_round:
        parts.append(
            "本轮必须定稿：clarifications 一律返回空数组 []。"
            "信息仍有缺口的地方，按最合理、最常规的工程默认取值，"
            "并在 assumptions 里写明这些默认假设，由后续复核阶段去核对。"
            "不要再提出任何新问题 —— 提问到这一步已经超出 CEO 的耐心。"
        )
    parts.append("请解析上述指令。验收条件要可判定；不确定的地方用 clarifications 提问。")
    parts.append(describe_for_prompt())
    parts.append("输出必须严格用下面的字段名，不要改写或简写：\n" + OUTPUT_TEMPLATE)
    return "\n\n".join(parts)


def clarification_round(session: Session, direction_id: str) -> int:
    """这条指令已经经历过几轮澄清。

    用审计条目计数，不给 direction 表加列 —— 模型表的字段数是契约门禁的一部分。
    """
    from packages.db.models import AuditEntry

    rows = session.execute(
        select(AuditEntry.action)
        .where(AuditEntry.subject_type == "direction",
               AuditEntry.subject_id == direction_id,
               AuditEntry.action == "direction.analyze")
    ).scalars().all()
    return len(rows)


def _clarifications_of(session: Session, direction_id: str) -> list[Clarification]:
    return list(session.execute(
        select(Clarification)
        .where(Clarification.direction_id == direction_id)
        .order_by(Clarification.created_at, Clarification.question_id)
    ).scalars())


def pending_directions(session: Session, limit: int = 20) -> list[Direction]:
    """待理解的指令：已提交未理解、或澄清已答完待再理解。

    analyzed 也算待处理 —— 那是「CEO 已答完问题、指令等着重新理解」的
    状态。只看 submitted 与 clarifying 的话，最后一个答复之后指令就没人管了。
    """
    rows = session.execute(
        select(Direction).where(
            Direction.status.in_(["submitted", "clarifying", "analyzed"]))
        .order_by(Direction.created_at)
    ).scalars().all()
    out: list[Direction] = []
    for d in rows:
        if d.status != "submitted" and _unanswered(session, d.direction_id):
            # 还有未答复的问题 —— 不到再理解的时候。
            # 除非已经沉默到答复期限：那时由公司自主定稿，
            # 否则这条指令永远没人管，需求永远冻结不了。
            if not _silence_expired(session, d.direction_id):
                continue
        out.append(d)
        if len(out) >= limit:
            break
    return out


def _unanswered(session: Session, direction_id: str) -> list[Clarification]:
    return [c for c in _clarifications_of(session, direction_id) if not c.answer]


def _silence_expired(session: Session, direction_id: str) -> bool:
    """CEO 是否已沉默到答复期限。

    判据是**最早一个未答复问题的提出时间**：只要最早的待办还挂在那里，
    就还没到期限。这比「最近一次分析的时间」更严 —— 模型反复重问不会
    刷新期限，否则死循环里的每次重问都能让沉默无限延续。

    没有未答复问题时返回 False —— 那种情况本来就该冻结了。
    """
    pending = _unanswered(session, direction_id)
    if not pending:
        return False
    oldest = min(c.created_at for c in pending)
    if oldest is None:
        return False
    # 库里读出的时间可能是 naive，as_utc 统一按 UTC 处理。
    deadline = as_utc(oldest) + datetime.timedelta(
        seconds=CLARIFICATION_SILENCE_SECONDS)
    return now() >= deadline


def analyze_direction(session: Session, direction_id: str, *,
                      actor_id: str = INTAKE_ACTOR,
                      transport: Callable[..., tuple[str, int, int]] | None = None,
                      ) -> dict[str, Any]:
    """理解一条指令。返回理解结果。

    返回字典的 status 取值：
      analyzed            已理解，无待澄清问题，需求版本已冻结
      clarifying          已理解，有待澄清问题，等 CEO 答复
      already_frozen      已冻结过，本次不动
      no_instruction      指令正文读不回来，无法理解
      model_unavailable   模型不可用，未落澄清、未冻结
      invalid_output      模型输出不合规，未落澄清、未冻结
    """
    d = session.get(Direction, direction_id)
    if d is None:
        raise ApiError("NOT_FOUND", "指令不存在: " + direction_id)
    if d.status == "frozen":
        return {"status": "already_frozen", "direction_id": d.direction_id}
    if d.status == "cancelled":
        return {"status": "already_frozen", "direction_id": d.direction_id}

    instruction = load_instruction(session, d)
    if not instruction.strip():
        record_audit(session, project_id=d.project_id, actor_id=actor_id,
                     action="direction.analyze_skipped", subject_type="direction",
                     subject_id=d.direction_id,
                     detail={"code": "NO_INSTRUCTION",
                             "reason": "指令正文不可读"})
        return {"status": "no_instruction", "direction_id": d.direction_id}

    existing = _clarifications_of(session, d.direction_id)
    answered = [{"dimension": c.dimension, "question": c.question, "answer": c.answer}
                for c in existing if c.answer]
    # 待答复的问题也要进提示词 —— 模型看不到它们就会换个措辞重问。
    pending_asked = [{"dimension": c.dimension, "question": c.question}
                     for c in existing if not c.answer]
    answered_keys = {(c.dimension or "", c.question or "") for c in existing}

    # 澄清轮次收敛：超过上限后强制定稿，不再把问题抛回 CEO。
    round_no = clarification_round(session, d.direction_id)
    final_round = round_no >= MAX_CLARIFICATION_ROUNDS

    # CEO 沉默到答复期限：公司自主定稿，不再等答复。
    #
    # 这是「CEO 不回话」与「需求永久停摆」之间的分界。期限未到时照旧
    # 等 CEO；到期后按工程默认冻结需求版本，把未答复的缺口如实记进
    # assumptions —— 缺口不会消失，它会被推到复核与交付环节去暴露。
    silence_expired = _silence_expired(session, d.direction_id)
    if silence_expired:
        final_round = True

    prompt = build_prompt(instruction, d.target_os or "",
                          delivery_formats(d), answered,
                          pending=pending_asked, final_round=final_round)

    from packages.adapters.model_client import ModelRequest, invoke_model

    try:
        result = invoke_model(
            session,
            ModelRequest(agent_id=ANALYZER_AGENT_ID, prompt=prompt,
                         system=SYSTEM_PROMPT, data_level="internal",
                         output_schema=ANALYSIS_SCHEMA,
                         project_id=d.project_id,
                         max_output_tokens=MAX_OUTPUT_TOKENS),
            transport=transport)
    except ApiError as exc:
        status = ("invalid_output" if exc.code == "MODEL_SCHEMA_INVALID"
                  else "model_unavailable")
        record_audit(session, project_id=d.project_id, actor_id=actor_id,
                     action="direction.analyze_skipped", subject_type="direction",
                     subject_id=d.direction_id,
                     detail={"code": exc.code, "reason": exc.detail})
        return {"status": status, "direction_id": d.direction_id,
                "code": exc.code, "reason": exc.detail}

    payload = result.output
    if not isinstance(payload, dict) or not isinstance(payload.get("clarifications"), list):
        record_audit(session, project_id=d.project_id, actor_id=actor_id,
                     action="direction.analyze_skipped", subject_type="direction",
                     subject_id=d.direction_id,
                     detail={"code": "MODEL_SCHEMA_INVALID",
                             "reason": "模型输出不含澄清问题数组"})
        return {"status": "invalid_output", "direction_id": d.direction_id,
                "code": "MODEL_SCHEMA_INVALID"}

    # 容差必须落在登记表内。模型自己写的容差数字既可能与登记值冲突
    # （「15% 容差」配「<= 0.1」的判定式），也可能根本没登记 ——
    # 这类验收标准到了复核阶段根本无法判定，不能让它冻结下来。
    criteria_raw = [c for c in (payload.get("acceptance_criteria") or [])
                    if isinstance(c, dict)]
    tolerance_findings = check_criteria(criteria_raw)
    if tolerance_findings:
        record_audit(session, project_id=d.project_id, actor_id=actor_id,
                     action="direction.analyze_skipped", subject_type="direction",
                     subject_id=d.direction_id,
                     detail={"code": "TOLERANCE_NOT_REGISTERED",
                             "reason": "验收标准中的容差数值不在登记表内",
                             "findings": tolerance_findings})
        return {"status": "invalid_output", "direction_id": d.direction_id,
                "code": "TOLERANCE_NOT_REGISTERED",
                "tolerance_findings": tolerance_findings}

    # 澄清问题落表。已问过的问题不重复落 —— 答复后的再理解可能又生成同样的
    # 问题，重复落表会让 CEO 看到两条一模一样的待办。
    #
    # 光按 (dimension, question) 完全相等去重不够：模型会把同一个主题
    # 换着措辞反复问（「PNG 的具体规格是什么」/「PNG 的具体输出规格要求
    # 是什么」），逐字比对一个都拦不住，待办清单就被措辞变体淹没了。
    # 这里补一层近义判定（见 packages/shared/clarify_dedup.py）。已答复的
    # 问题同样参与比对 —— 答复过的话题换个措辞再问一遍，CEO 的答复仍然适用。
    new_questions: list[Clarification] = []
    proposed = payload.get("clarifications") or []
    if final_round:
        # 收敛轮：模型即使仍返回问题也不再落表，否则澄清永远不收敛。
        proposed = []
    candidates: list[tuple[str, str, bool]] = []
    for item in proposed:
        if not isinstance(item, dict):
            continue
        dimension = str(item.get("dimension") or "objective").strip()[:64]
        question = str(item.get("question") or "").strip()[:1000]
        if not question:
            continue
        if (dimension, question) in answered_keys:
            continue
        candidates.append((dimension, question, bool(item.get("blocking", True))))
    # 既有问题的正文作为比对基准 —— 不论是否已答复。
    existing_texts = [c.question or "" for c in existing]
    kept = filter_near_duplicates(candidates, existing_texts,
                                  key=lambda t: t[1])
    for dimension, question, blocking in kept:
        c = Clarification(
            question_id=new_id("q_"), direction_id=d.direction_id,
            dimension=dimension, question=question,
            blocking=blocking,
            answer=None, answered_by=None, answered_at=None, created_at=now())
        session.add(c)
        new_questions.append(c)
    session.flush()

    pending = _unanswered(session, d.direction_id)

    # 静默超时：CEO 沉默到期限，缺口不再阻塞冻结。
    #
    # 缺口不丢 —— 它会写进需求版本的 assumptions["intake"]
    # ["unresolved_clarifications"]，再由复核与交付环节照着核对。
    # 这里冻结的不是一个「假装没有缺口」的版本，而是一个「带着已知缺口
    # 明确交付」的版本。
    blocking_pending = pending if not silence_expired else []

    d.status = "clarifying" if pending else "analyzed"
    session.flush()

    append_event(session, project_id=d.project_id, type="direction.analyzed",
                 actor_id=actor_id,
                 payload={"requirement_version_id": None,
                          "confidence_by_dimension": payload.get("confidence_by_dimension") or {},
                          "assumptions": payload.get("assumptions") or [],
                          "clarifications": [c.question for c in new_questions]})

    if new_questions:
        append_event(session, project_id=d.project_id,
                     type="direction.clarification_requested", actor_id=actor_id,
                     payload={"questions": [
                         {"question_id": c.question_id, "dimension": c.dimension,
                          "question": c.question, "blocking": c.blocking}
                         for c in new_questions],
                         "blocking_criterion_ids": [
                             c.question_id for c in new_questions if c.blocking]})

    record_audit(session, project_id=d.project_id, actor_id=actor_id,
                 action="direction.analyze", subject_type="direction",
                 subject_id=d.direction_id,
                 detail={"questions": len(new_questions),
                         "pending": len(pending),
                         "silence_expired": silence_expired,
                         "model_profile_id": result.model_profile_id,
                         "model_id": result.model_id})

    if silence_expired and pending:
        # CEO 沉默到期限：登记这次「公司自主定稿」，让沉默本身有痕迹。
        record_audit(session, project_id=d.project_id, actor_id=actor_id,
                     action="direction.clarification_timed_out",
                     subject_type="direction", subject_id=d.direction_id,
                     detail={"pending": len(pending),
                             "silence_seconds": CLARIFICATION_SILENCE_SECONDS,
                             "questions": [{"dimension": c.dimension,
                                            "question": c.question}
                                           for c in pending]})

    if blocking_pending:
        return {"status": "clarifying", "direction_id": d.direction_id,
                "question_ids": [c.question_id for c in new_questions],
                "pending_count": len(pending),
                "analysis": payload}

    frozen = _freeze_from_analysis(session, d, payload, actor_id)
    d.status = "frozen"
    session.flush()
    return {"status": "analyzed", "direction_id": d.direction_id,
            "requirement_version_id": frozen,
            "analysis": payload}


def _freeze_from_analysis(session: Session, d: Direction,
                          payload: dict[str, Any], actor_id: str) -> str:
    """按理解结果冻结需求版本。返回需求版本标识。

    验收项用模型草案；CEO 答复过的澄清按已确认约束写进 assumptions。
    """
    deliverables = []
    for item in payload.get("deliverables") or []:
        if isinstance(item, dict):
            deliverables.append(item)
        elif isinstance(item, str):
            deliverables.append({"name": item})
    criteria = []
    for item in payload.get("acceptance_criteria") or []:
        if isinstance(item, dict):
            criteria.append(item)

    # 验收项带容差登记项引用。未登记视为未通过 —— 复核阶段按登记值判定，
    # 没有登记项的验收标准无从判定。
    for item in criteria:
        ref = str(item.get("tolerance_ref") or "").strip()
        if not ref:
            item["tolerance_ref"] = DEFAULT_TOLERANCE_REF
        else:
            item["tolerance_ref"] = ref

    base = _latest_requirement(session, d.project_id)
    rv = freeze_requirement(
        session, project_id=d.project_id, actor_id=actor_id,
        deliverables=deliverables,
        constraints=_constraints_with_registry(payload.get("constraints")),
        acceptance_criteria=criteria,
        base_version=base.requirement_version_id if base is not None else None,
        intent_summary=str(payload.get("intent_summary") or ""))

    # 置信度与假设写回需求版本。JSON 列按值比较，须整体替换。
    confidence = payload.get("confidence_by_dimension")
    if isinstance(confidence, dict):
        rv.confidence_by_dimension = dict(confidence)
    assumptions = rv.assumptions if isinstance(rv.assumptions, dict) else {}
    assumptions = dict(assumptions)
    assumptions["intake"] = {
        "direction_id": d.direction_id,
        "instruction_digest": d.instruction_digest,
        "assumptions": list(payload.get("assumptions") or []),
        "at": now().isoformat(),
    }
    # CEO 答复过的澄清必须逐条记下来 —— 这是需求里**唯一的确定性参数
    # 来源**（叠层、过孔坐标、去耦容值、VRM 源…全在这些答复里）。
    #
    # 不记下来，分解阶段就看不到它们，模型只能按自己的理解瞎猜：
    # 猜出来的过孔坐标、容值、源阻抗全错，而失败原因落在下游工具上，
    # 很难回溯到「答复没进提示词」这一步。
    answered_rows = [
        {"dimension": c.dimension, "question": c.question, "answer": c.answer}
        for c in _clarifications_of(session, d.direction_id) if c.answer]
    if answered_rows:
        assumptions["intake"]["clarifications"] = answered_rows
    # 澄清未收敛就被迫定稿时，把未答复的问题记下来 ——
    # 复核阶段要照着这些缺口核对，不能让它们悄悄消失。
    #
    # 缺口带 blocking 标记：blocking=True 的问题一旦被静默定稿跳过，
    # 复核环节必须显式看到它。定稿原因（澄清轮次上限 / 答复期限）也一并
    # 记下 —— 「公司自己定的稿」与「CEO 答完了」不是一回事。
    unanswered = _unanswered(session, d.direction_id)
    if unanswered:
        assumptions["intake"]["unresolved_clarifications"] = [
            {"dimension": c.dimension, "question": c.question,
             "blocking": bool(c.blocking)}
            for c in unanswered]
    rv.assumptions = assumptions
    session.flush()

    record_audit(session, project_id=d.project_id, actor_id=actor_id,
                 action="requirement.freeze", subject_type="requirement_version",
                 subject_id=rv.requirement_version_id,
                 detail={"direction_id": d.direction_id,
                         "version_no": rv.version_no,
                         "criteria": len(criteria),
                         "unresolved_clarifications": len(unanswered)})
    return rv.requirement_version_id


def _latest_requirement(session: Session, project_id: str) -> RequirementVersion | None:
    return session.execute(
        select(RequirementVersion)
        .where(RequirementVersion.project_id == project_id)
        .order_by(RequirementVersion.version_no.desc())
        .limit(1)
    ).scalar_one_or_none()


# ---------- 澄清答复 ----------

def answer_clarification(session: Session, direction_id: str, question_id: str,
                         answer: str, *, actor_id: str) -> dict[str, Any]:
    """记录 CEO 的澄清答复。

    答复本身不代表需求已就绪：全部答复之后还需要再理解一次，
    由调度器触发。本函数只负责如实记录。
    """
    d = session.get(Direction, direction_id)
    if d is None:
        raise ApiError("NOT_FOUND", "指令不存在: " + direction_id)
    c = session.get(Clarification, question_id)
    if c is None or c.direction_id != direction_id:
        raise ApiError("NOT_FOUND", "澄清问题不存在: " + question_id)
    text = (answer or "").strip()
    if not text:
        raise ApiError("VALIDATION_FAILED", "answer 不得为空")
    # answered_by 有指向 agent 表的外键。答复人必须在 agent 表里存在，
    # 否则写库时触发 FOREIGN KEY constraint failed —— 一次答复变成 500。
    if session.get(Agent, actor_id) is None:
        raise ApiError("PERMISSION_DENIED", "答复人不是已知主体: " + actor_id)
    c.answer = text
    c.answered_by = actor_id
    c.answered_at = now()
    session.flush()

    append_event(session, project_id=d.project_id,
                 type="direction.clarification_answered", actor_id=actor_id,
                 payload={"question_id": question_id, "answer": text})

    record_audit(session, project_id=d.project_id, actor_id=actor_id,
                 action="clarification.answer", subject_type="clarification",
                 subject_id=question_id, detail={"direction_id": direction_id})

    pending = _unanswered(session, direction_id)
    # 仍有未答复问题时保持澄清中；全部答复完则转回 analyzed，
    # 等调度器再理解一次后冻结。
    d.status = "clarifying" if pending else "analyzed"
    session.flush()
    return {"question_id": question_id, "pending_count": len(pending),
            "direction_id": direction_id, "direction_status": d.status}


__all__ = ["ANALYZER_AGENT_ID", "ANALYSIS_SCHEMA", "CLARIFICATION_SILENCE_SECONDS",
           "INTAKE_ACTOR", "MAX_CLARIFICATION_ROUNDS", "answer_clarification",
           "analyze_direction", "build_prompt", "clarification_round",
           "load_instruction", "pending_directions", "store_instruction",
           "submit_instruction"]
