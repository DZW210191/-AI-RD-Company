# -*- coding: utf-8 -*-
"""需求理解与澄清闭环：CEO 提需求 → 公司理解 → 澄清 → 冻结需求版本。

覆盖六条链路：
    指令正文真落盘并可读回
    模型产出待澄清问题并落澄清表
    CEO 答复后重新理解并冻结需求版本
    模型不可用 → 不落澄清、不冻结
    模型输出不合规 → 不落澄清、不冻结
    正文读不回 → 不理解、不编造
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from tests.conftest import CEO, PM, as_, make_project
from packages.db.models import Clarification, Direction

ANALYSIS_OUTPUT = {
    "intent_summary": "做一条 QPSK 链路的误码率实测",
    "deliverables": [{"name": "误码率数据 CSV", "kind": "data"}],
    "constraints": {"target_os": "linux-x86_64"},
    "acceptance_criteria": [
        {
            "criterion_key": "DEC-A",
            "expected": "实测误码率落在理论值登记容差内",
            "procedure": "Wilson 区间 99% 双向判定",
            "mandatory": True,
            "target_environment": "clean-room",
            "verification_level": "L2",
        }
    ],
    "confidence_by_dimension": {"objective": 0.8, "acceptance": 0.7},
    "assumptions": ["BPSK 单体制"],
    "clarifications": [
        {"dimension": "scope", "question": "误码率下限要测到多少？",
         "blocking": True},
    ],
}

NO_QUESTION_OUTPUT = dict(ANALYSIS_OUTPUT, clarifications=[])


def _transport(payload):
    def _call(profile, request, credential, timeout):
        return json.dumps(payload, ensure_ascii=False), 10, 20
    return _call


@pytest.fixture(autouse=True)
def _storage(tmp_path, monkeypatch):
    """指令正文落临时目录，不污染开发库的对象存储。"""
    from packages.shared import core

    root = tmp_path / "objects"
    root.mkdir()
    monkeypatch.setattr(core.settings, "storage_root", str(root))
    return str(root)


@pytest.fixture(autouse=True)
def _credential(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-credential")


def _submit(client, project_id, instruction="做一条 QPSK 链路的误码率实测"):
    resp = client.post("/api/v1/projects/%s/directions" % project_id,
                       headers=as_(CEO), json={
                           "instruction": instruction,
                           "target_os": "linux-x86_64",
                           "delivery_format": ["csv", "png"],
                           "budget": {"amount": 1000},
                       })
    assert resp.status_code == 200, resp.text
    return resp.json()


def _answer(client, session, direction_id, question_id, answer):
    """CEO 答复澄清。

    API 路由用请求级会话，本测试的 session 是另一个会话 —— 写完之后
    必须让本会话丢弃身份映射里的旧对象，否则读到的是答复前的快照。
    """
    resp = client.post("/api/v1/directions/%s/clarifications/%s/answer"
                       % (direction_id, question_id),
                       headers=as_(CEO), json={"answer": answer})
    assert resp.status_code == 200, resp.text
    session.expire_all()
    return resp.json()


def test_direction_stores_instruction_body(client, session):
    """指令正文真落盘 —— 此前只存了摘要，模型读不到 CEO 说了什么。"""
    pid = make_project(client)
    _submit(client, pid, instruction="把误码率测到 1e-5 并交付 CSV")

    from packages.db.models import Direction
    from packages.shared.intake import load_instruction

    d = session.execute(select(Direction)).scalars().one()
    assert d.instruction_ref.startswith("directions/")
    assert not d.instruction_ref.startswith("memory/")
    assert load_instruction(session, d) == "把误码率测到 1e-5 并交付 CSV"
    # 摘要与正文分离：库里不落正文。
    assert "把误码率测到" not in d.instruction_digest


def test_direction_detail_returns_instruction_text(client):
    """指令详情回的是正文，不是假引用路径。"""
    pid = make_project(client)
    res = _submit(client, pid, instruction="交付一份消融实验报告")
    resp = client.get("/api/v1/directions/%s" % res["direction_id"],
                      headers=as_(CEO))
    assert resp.status_code == 200, resp.text
    assert resp.json()["instruction"] == "交付一份消融实验报告"


def test_direction_submit_emits_event(client, session):
    """提交指令发 direction.submitted 事件 —— 该类型早已登记却没人发过。"""
    pid = make_project(client)
    _submit(client, pid)
    session.commit()

    from packages.db.models import Event

    types = {e.type for e in session.execute(select(Event)).scalars()}
    assert "direction.submitted" in types


def test_analysis_creates_clarification_rows(client, session):
    """模型提出的澄清问题落澄清表 —— 此前没有任何代码创建过 Clarification 行。"""
    from packages.db.models import Clarification
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(ANALYSIS_OUTPUT))
    session.commit()

    assert outcome["status"] == "clarifying", outcome
    rows = session.execute(select(Clarification)).scalars().all()
    assert len(rows) == 1
    assert rows[0].dimension == "scope"
    assert rows[0].question == "误码率下限要测到多少？"
    assert rows[0].blocking is True
    assert rows[0].answer is None

    d = session.execute(select(Clarification)).scalars().one()
    assert d.direction_id == res["direction_id"]


def test_analysis_emits_clarification_event(client, session):
    from packages.db.models import Event
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()

    types = {e.type for e in session.execute(select(Event)).scalars()}
    assert "direction.analyzed" in types
    assert "direction.clarification_requested" in types


def test_answer_then_refreeze_freezes_requirement(client, session):
    """CEO 答复最后一个问题后，指令重新理解并冻结需求版本。"""
    from packages.db.models import Clarification, RequirementVersion
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()

    q = session.execute(select(Clarification)).scalars().one()
    result = _answer(client, session, res["direction_id"], q.question_id,
                     "测到 1e-5")
    assert result["pending_count"] == 0
    session.commit()

    # 答复后重新理解：模型这次不再提问，直接冻结。
    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(NO_QUESTION_OUTPUT))
    session.commit()
    assert outcome["status"] == "analyzed", outcome

    rv = session.execute(select(RequirementVersion)).scalars().one()
    assert rv.status == "frozen"
    assert rv.intent_summary == "做一条 QPSK 链路的误码率实测"
    assert rv.confidence_by_dimension["objective"] == 0.8


def test_answering_does_not_duplicate_clarifications(client, session):
    """再理解不重复落已答复的问题 —— CEO 不该看到两条一样的待办。"""
    from packages.db.models import Clarification
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    q = session.execute(select(Clarification)).scalars().one()
    _answer(client, session, res["direction_id"], q.question_id, "测到 1e-5")
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()

    rows = session.execute(select(Clarification)).scalars().all()
    assert len(rows) == 1


def test_analysis_without_model_creates_nothing(client, session, monkeypatch):
    """模型不可用时不落澄清、不冻结需求版本。"""
    from packages.db.models import AuditEntry, Clarification, RequirementVersion
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    def _boom(profile, request, credential, timeout):
        raise AssertionError("不应发出模型调用")

    monkeypatch.setattr("packages.adapters.model_client._call_provider", _boom)
    monkeypatch.setattr("packages.adapters.model_client.resolve_credential",
                        lambda profile: (None, "ANTHROPIC_API_KEY"))

    outcome = analyze_direction(session, res["direction_id"])
    session.commit()
    assert outcome["status"] == "model_unavailable", outcome
    assert not session.execute(select(Clarification)).scalars().all()
    assert not session.execute(select(RequirementVersion)).scalars().all()
    audits = session.execute(select(AuditEntry)).scalars().all()
    assert any(a.action == "direction.analyze_skipped" for a in audits)


def test_analysis_rejects_nonconforming_output(client, session):
    """模型输出不合规时不落澄清、不冻结。"""
    from packages.db.models import Clarification, RequirementVersion
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport({"clarifications": "不是数组"}))
    session.commit()
    assert outcome["status"] == "invalid_output", outcome
    assert not session.execute(select(Clarification)).scalars().all()
    assert not session.execute(select(RequirementVersion)).scalars().all()


def test_analysis_without_readable_instruction_creates_nothing(client, session):
    """正文读不回就不理解 —— 平台宁可空着，也不编造验收项。"""
    from packages.db.models import Clarification, Direction, RequirementVersion
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    # 抹掉正文对象，模拟历史数据或对象丢失。
    d = session.get(Direction, res["direction_id"])
    d.instruction_ref = "directions/gone.txt"
    session.commit()

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    assert outcome["status"] == "no_instruction", outcome
    assert not session.execute(select(Clarification)).scalars().all()
    assert not session.execute(select(RequirementVersion)).scalars().all()


def test_criterion_with_unregistered_tolerance_is_rejected(client, session):
    """验收标准里的容差数值不在登记表内 —— 不冻结。

    真实事故：模型写出 expected 说「15% 相对容差」、procedure 却写
    「<= 0.1」的判定式，两者互相矛盾。平台照单冻结下来，
    到了复核阶段这条标准根本无法判定。
    """
    from packages.db.models import AcceptanceCriterion, Clarification, RequirementVersion
    from packages.shared.intake import analyze_direction

    bad = dict(ANALYSIS_OUTPUT)
    bad["acceptance_criteria"] = [{
        "criterion_key": "DEC-A",
        "expected": "实测误码率落在理论值 15% 相对容差内",
        "procedure": "检查 ber_measured / ber_theory <= 0.1",
        "mandatory": True,
        "target_environment": "clean-room",
        "verification_level": "L2",
    }]

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(bad))
    session.commit()
    assert outcome["status"] == "invalid_output", outcome
    assert outcome["code"] == "TOLERANCE_NOT_REGISTERED", outcome
    assert not session.execute(select(RequirementVersion)).scalars().all()
    assert not session.execute(select(AcceptanceCriterion)).scalars().all()


def test_pm_direct_freeze_cannot_bypass_tolerance_registry(client, session):
    """PM 直接冻结需求同样不得绕过容差登记表。

    此前校验只挂在需求理解路径上，PM 直接冻结一条未登记容差的验收标准
    就能把它带进交付链 —— 复核阶段按登记值判定，而这条没有登记值，
    无从判定。08 文档：「未登记的项一律视为未通过」。
    """
    from packages.db.models import AcceptanceCriterion, RequirementVersion

    pid = make_project(client)
    resp = client.post("/api/v1/projects/%s/requirements" % pid,
                       headers=as_(PM), json={
                           "deliverables": [{"kind": "report", "name": "交付物"}],
                           "acceptance_criteria": [{
                               "criterion_key": "X1", "expected": "1.0",
                               "procedure": "实测与理论偏差不超过 25% 即可"}],
                           "intent_summary": "容差旁路"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "VALIDATION_FAILED"
    assert not session.execute(select(RequirementVersion)).scalars().all()
    assert not session.execute(select(AcceptanceCriterion)).scalars().all()


def test_pm_direct_freeze_registers_tolerance_ref_and_registry(client, session):
    """PM 直接冻结的验收项也带登记项引用，登记表随需求版本冻结。"""
    from packages.db.models import AcceptanceCriterion, RequirementVersion

    pid = make_project(client)
    resp = client.post("/api/v1/projects/%s/requirements" % pid,
                       headers=as_(PM), json={
                           "deliverables": [{"kind": "report", "name": "交付物"}],
                           "acceptance_criteria": [{
                               "criterion_key": "OK-A", "expected": "1.0",
                               "procedure": "偏差不超过 15% 即可"}],
                           "intent_summary": "容差登记"})
    assert resp.status_code == 200, resp.text

    ac = session.execute(select(AcceptanceCriterion)).scalars().one()
    assert ac.tolerance_ref == "relative_tolerance"

    rv = session.execute(select(RequirementVersion)).scalars().one()
    assert rv.constraints["tolerance_registry"]["relative_tolerance"]["value"] == 0.15


def test_frozen_criteria_carry_tolerance_ref(client, session):
    """冻结的验收项带容差登记项引用，登记表随需求版本冻结。"""
    from packages.db.models import AcceptanceCriterion, RequirementVersion
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(NO_QUESTION_OUTPUT))
    session.commit()
    assert outcome["status"] == "analyzed", outcome

    ac = session.execute(select(AcceptanceCriterion)).scalars().one()
    assert ac.tolerance_ref == "relative_tolerance"

    rv = session.execute(select(RequirementVersion)).scalars().one()
    assert "tolerance_registry" in rv.constraints
    assert rv.constraints["tolerance_registry"]["relative_tolerance"]["value"] == 0.15


def test_tolerance_registry_rejects_unregistered_numbers():
    """登记表校验：登记外的数值判不合规，登记内的写法放行。"""
    from packages.shared.tolerance import check_criterion_consistency

    ok = {"expected": "落在 15% 相对容差内",
          "procedure": "检查相对偏差 <= 0.15"}
    assert check_criterion_consistency(ok) == []

    bad = {"expected": "落在 15% 相对容差内",
           "procedure": "检查相对偏差 <= 0.1"}
    problems = check_criterion_consistency(bad)
    assert problems, "0.1 不在登记表内，应当被判不合规"

    # 信噪比与样本量不是容差，不该被拦。
    fine = {"expected": "覆盖 0 dB 至 8 dB",
            "procedure": "每点至少发送 1e6 比特，累计 100 个错误比特后停止"}
    assert check_criterion_consistency(fine) == []

    # 样本量出现在带容差词的句子里也不该误报 ——
    # 真实事故：模型写「每点至少发送 1e6 比特」被判成容差超登记表。
    sample_size = {
        "expected": "各点样本量达标",
        "procedure": "对每点重复采样 5 次；每点至少发送 1e6 比特，累计 100 个错误比特后停止",
    }
    assert check_criterion_consistency(sample_size) == [], \
        check_criterion_consistency(sample_size)

    # 容差语境里的登记外阈值仍要拦。
    caught = {
        "expected": "落在 15% 相对容差内",
        "procedure": "检查相对偏差 <= 0.1",
    }
    assert check_criterion_consistency(caught)


def test_tolerance_check_accepts_real_model_sampling_rules():
    """真实模型输出：采样规则写成比较式，不得被判成容差超登记表。

    真实事故（2026-12-03）：模型把 CEO 指令里的采样规则写成
    「bits_transmitted >= 1e6 且 errors >= 100」，整批验收标准被判
    TOLERANCE_NOT_REGISTERED，需求永远冻结不了。
    句级语境判断拦不住 —— 句子里出现了「阈值」「一致」；
    只能靠比较式左侧的量词区分：左边是计数就不是容差。
    """
    from packages.shared.tolerance import check_criterion_consistency

    sampling = {
        "expected": "采样与停止规则符合指令：每个 Eb/N0 点发送比特数不少于 1e6，"
                    "累计错误比特数达到 100 后停止该点采样。",
        "procedure": "对 CSV 每个点检查 bits_transmitted >= 1e6 且 errors >= 100，"
                     "并确认 errors 计数与停止判据一致；"
                     "对高误码率点，检查在达到 1e6 比特时若错误数已达 100 则停止，"
                     "两条停止条件取先满足者。",
    }
    assert check_criterion_consistency(sampling) == [], \
        check_criterion_consistency(sampling)

    # 同一批输出里的复现性验收项：重复 5 次、末位差 1e-9。
    repeat = {
        "expected": "参考信号级复现可用：同一配置在干净环境下重跑 5 次"
                    "（登记 repeat_sampling），产生的数值末位一致，偏差不超过 1e-9。",
        "procedure": "在 clean-room 上以同一配置独立运行 5 次；"
                     "比对其 ber_theory、ber_measured 及 CSV 中全部数值列的逐元素差值，"
                     "检查每个差值的绝对值 <= 1e-9；"
                     "同时校验每次生成的 CSV 与 PNG 的表头/列结构完全一致。",
    }
    assert check_criterion_consistency(repeat) == [], \
        check_criterion_consistency(repeat)


def test_tolerance_check_still_catches_deviation_thresholds():
    """左侧是偏差量时，登记外的阈值仍要拦。"""
    from packages.shared.tolerance import check_criterion_consistency

    for procedure in ("检查 rel_error <= 0.2",
                      "检查相对偏差 <= 0.05",
                      "检查绝对误差 <= 1e-3"):
        problems = check_criterion_consistency(
            {"expected": "落在 15% 相对容差内", "procedure": procedure})
        assert problems, procedure


def test_tolerance_registry_has_no_phantom_forms():
    """白名单不得含伪形式。

    绝对量与计数类没有百分数写法 —— 1e-4 若也允许 1e-2，
    白名单会多出一批看起来合法、实际不存在的数值。
    """
    from packages.shared.tolerance import allowed_numeric_forms

    allowed = allowed_numeric_forms()
    assert 0.01 not in allowed, "1e-4 的百分数形式不应进白名单"
    assert 500.0 not in allowed, "5 次的百分数形式不应进白名单"
    assert 1e-7 not in allowed, "1e-9 的百分数形式不应进白名单"
    assert 0.15 in allowed and 15.0 in allowed


def test_pending_directions_skips_unanswered(client, session):
    """待理解清单只收「已提交未理解」与「澄清已答完」的指令。"""
    from packages.db.models import Clarification
    from packages.shared.intake import analyze_direction, pending_directions

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    # 还有未答复的问题 —— 不进待理解清单。
    assert res["direction_id"] not in [d.direction_id
                                       for d in pending_directions(session)]

    q = session.execute(select(Clarification)).scalars().one()
    _answer(client, session, res["direction_id"], q.question_id, "测到 1e-5")
    session.commit()
    assert res["direction_id"] in [d.direction_id
                                   for d in pending_directions(session)]


def test_clarification_converges_after_round_limit(client, session):
    """澄清不收敛就永远冻结不了 —— 超过轮次上限后强制定稿。

    模型每轮都能追出新问题，CEO 永远答不完。这里验证第 MAX 轮之后
    模型返回的问题不再落表，需求版本照常冻结。
    """
    from packages.db.models import Clarification, RequirementVersion
    from packages.shared.intake import (
        MAX_CLARIFICATION_ROUNDS, analyze_direction, answer_clarification)

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    # 每轮模型都提一个"新"问题 —— 模拟不收敛。
    # 注意：各轮问题必须是**不同主题**，否则会被近义去重当成重复问题
    # 滤掉（那是另一个测试覆盖的行为），这里要测的是轮次上限本身。
    round_no = [0]
    topics = ["交付粒度怎么定？", "数据保留多久合适？", "评审流程由谁负责？"]

    def _new_question(profile, request, credential, timeout):
        round_no[0] += 1
        payload = dict(ANALYSIS_OUTPUT)
        payload["clarifications"] = [
            {"dimension": "scope",
             "question": "第 %d 轮新问题：%s" % (round_no[0],
                                            topics[(round_no[0] - 1) % len(topics)]),
             "blocking": True}]
        return json.dumps(payload, ensure_ascii=False), 10, 20

    # 先跑满上限，每轮答完上一轮的问题。
    for i in range(MAX_CLARIFICATION_ROUNDS):
        analyze_direction(session, res["direction_id"],
                          transport=_new_question)
        session.commit()
        pending = session.execute(
            select(Clarification).where(Clarification.answer.is_(None))).scalars().all()
        for c in pending:
            answer_clarification(session, res["direction_id"], c.question_id,
                                 "按最常规的粒度处理", actor_id=CEO)
        session.commit()

    # 收敛轮：模型仍返回问题，但不再落表。
    outcome = analyze_direction(session, res["direction_id"],
                                transport=_new_question)
    session.commit()
    assert outcome["status"] == "analyzed", outcome

    rows = session.execute(select(Clarification)).scalars().all()
    assert all(c.answer for c in rows), "收敛轮不应留下未答复问题"

    rv = session.execute(select(RequirementVersion)).scalars().one()
    assert rv.status == "frozen"
    # 未答复的澄清缺口记进 assumptions，供复核阶段核对。
    assert "unresolved_clarifications" not in rv.assumptions["intake"]


# ---------- 澄清答复期限 ----------

def _age_pending_questions(session, seconds: int) -> None:
    """把未答复问题的提出时间往前推，模拟 CEO 沉默。"""
    import datetime

    rows = session.execute(
        select(Clarification).where(Clarification.answer.is_(None))).scalars().all()
    for c in rows:
        c.created_at = c.created_at - datetime.timedelta(seconds=seconds)
    session.commit()


def test_silence_before_deadline_keeps_waiting_for_ceo(client, session):
    """期限未到照旧等 CEO —— 答复期限不是立即放弃的理由。"""
    from packages.db.models import Clarification, RequirementVersion
    from packages.shared.intake import (CLARIFICATION_SILENCE_SECONDS,
                                       analyze_direction, pending_directions)

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    assert outcome["status"] == "clarifying", outcome

    # 沉默到期限前一分钟
    _age_pending_questions(session, CLARIFICATION_SILENCE_SECONDS - 60)

    assert res["direction_id"] not in [d.direction_id
                                       for d in pending_directions(session)], \
        "期限未到就把指令丢出待理解清单"

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    assert outcome["status"] == "clarifying", outcome
    assert not session.execute(select(RequirementVersion)).scalars().all()


def test_silence_past_deadline_freezes_requirement(client, session):
    """CEO 沉默到期限：公司自主定稿，需求冻结，不再永久停摆。

    这是架构级死锁的回归。此前澄清问题只要还剩一条没答，指令就永远
    停在 clarifying —— 待理解清单跳过它，analyze_direction 也不冻结。
    CEO 沉默一次，整条需求链就永久停摆：没有需求版本就没有任务，
    没有任务就没有交付。
    """
    from packages.db.models import AuditEntry, Clarification, RequirementVersion
    from packages.shared.intake import (CLARIFICATION_SILENCE_SECONDS,
                                       analyze_direction, pending_directions)

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    assert not session.execute(select(RequirementVersion)).scalars().all()

    # CEO 沉默超过期限
    _age_pending_questions(session, CLARIFICATION_SILENCE_SECONDS + 3600)

    # 静默超期的指令要重新进入待理解清单，否则没人会管它
    assert res["direction_id"] in [d.direction_id
                                   for d in pending_directions(session)], \
        "静默超期的指令没有回到待理解清单"

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    assert outcome["status"] == "analyzed", outcome

    rv = session.execute(select(RequirementVersion)).scalars().one()
    assert rv.status == "frozen"
    d = session.get(Direction, res["direction_id"])
    assert d.status == "frozen"

    # 缺口不丢：未答复的问题带 blocking 标记记进需求版本
    gaps = rv.assumptions["intake"]["unresolved_clarifications"]
    assert len(gaps) == 1, gaps
    assert gaps[0]["question"] == "误码率下限要测到多少？"
    assert gaps[0]["blocking"] is True

    # 沉默本身要有痕迹
    audits = session.execute(select(AuditEntry)).scalars().all()
    assert any(a.action == "direction.clarification_timed_out" for a in audits), \
        "静默定稿没有留审计痕迹"


def test_silence_does_not_swallow_already_answered_questions(client, session):
    """静默定稿只影响未答复的缺口，已答复的照常进 assumptions。"""
    from packages.db.models import Clarification, RequirementVersion
    from packages.shared.intake import (CLARIFICATION_SILENCE_SECONDS,
                                       analyze_direction, answer_clarification)

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    q = session.execute(select(Clarification)).scalars().one()
    answer_clarification(session, res["direction_id"], q.question_id,
                         "测到 1e-5", actor_id=CEO)
    session.commit()

    # 还有一个未答复的问题，且已沉默超期
    from packages.db.models import Clarification as C

    late = C(question_id="q_late_00000000", direction_id=res["direction_id"],
             dimension="scope", question="步长怎么定？", blocking=True,
             answer=None, answered_by=None, answered_at=None,
             created_at=_old_created_at())
    session.add(late)
    session.commit()

    outcome = analyze_direction(session, res["direction_id"],
                                transport=_transport(NO_QUESTION_OUTPUT))
    session.commit()
    assert outcome["status"] == "analyzed", outcome

    rv = session.execute(select(RequirementVersion)).scalars().one()
    gaps = rv.assumptions["intake"]["unresolved_clarifications"]
    assert [g["question"] for g in gaps] == ["步长怎么定？"], gaps


def _old_created_at():
    """一个早于答复期限的提问时间。"""
    import datetime

    from packages.shared.core import now
    from packages.shared.intake import CLARIFICATION_SILENCE_SECONDS

    return now() - datetime.timedelta(
        seconds=CLARIFICATION_SILENCE_SECONDS + 3600)


def test_clarification_round_counts_audits(client, session):
    """澄清轮次按审计计数，不改模型表 —— 字段数是契约门禁的一部分。"""
    from packages.shared.intake import analyze_direction, clarification_round

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    assert clarification_round(session, res["direction_id"]) == 0
    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    assert clarification_round(session, res["direction_id"]) == 1


def test_scheduler_runs_intake_step(client, session):
    """调度循环里跑需求理解 —— 这一步此前根本不存在。"""
    from apps.worker.scheduler import understand_directions

    pid = make_project(client)
    _submit(client, pid)
    session.commit()

    assert understand_directions(session, "service:scheduler") == 0


# ---------- 澄清问题的近义去重 ----------

NEAR_DUP_OUTPUT = dict(ANALYSIS_OUTPUT, clarifications=[
    {"dimension": "scope", "question": "PNG 的具体规格是什么？", "blocking": True},
    # 同一主题的近义改写 —— 只换措辞。
    {"dimension": "deliverable",
     "question": "PNG 的具体输出规格要求是什么：单张图还是多张、画布尺寸与分辨率？",
     "blocking": True},
    # 本轮内部自己撞车。
    {"dimension": "scope", "question": "PNG的具体规格是什么", "blocking": False},
    # 真正不同的主题 —— 不能被误杀。
    {"dimension": "scope", "question": "CSV 需要包含哪些列？", "blocking": True},
    {"dimension": "objective",
     "question": "仿真实现使用何种编程语言与依赖？", "blocking": True},
])


def test_near_duplicate_questions_are_filtered(client, session):
    """换个措辞问同一件事，不该让 CEO 多答一遍。

    实测一条指令累积 25 个澄清问题，「PNG 规格」被问了 3 遍 ——
    待办清单被措辞变体淹没，真正的缺口反而看不见。
    """
    from packages.db.models import Clarification
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(NEAR_DUP_OUTPUT))
    session.commit()

    rows = session.execute(select(Clarification)).scalars().all()
    texts = [c.question for c in rows]
    assert len(rows) == 3, texts
    assert "PNG 的具体规格是什么？" in texts
    assert "CSV 需要包含哪些列？" in texts
    assert "仿真实现使用何种编程语言与依赖？" in texts
    assert not any("PNG 的具体输出规格要求是什么" in t for t in texts)


def test_answered_topic_rephrased_is_filtered(client, session):
    """已答复的话题换个措辞再问，也不该再落表 ——
    CEO 的答复仍然适用，再问一遍是白问。"""
    from packages.db.models import Clarification
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(NEAR_DUP_OUTPUT))
    session.commit()
    q = session.execute(
        select(Clarification).where(Clarification.answer.is_(None))).scalars().first()
    _answer(client, session, res["direction_id"], q.question_id, "单张 PNG")
    session.commit()

    # 同一批问题再来一轮 —— 全部已覆盖，不该新增。
    analyze_direction(session, res["direction_id"],
                      transport=_transport(NEAR_DUP_OUTPUT))
    session.commit()

    rows = session.execute(select(Clarification)).scalars().all()
    assert len(rows) == 3, [c.question for c in rows]


def test_similarity_module_keeps_distinct_questions():
    """近义判定的基本行为：改写判近义，异题判异题。"""
    from packages.shared.clarify_dedup import (
        filter_near_duplicates, is_near_duplicate, similarity)

    j, c = similarity("PNG 的具体规格是什么",
                      "PNG 的具体输出规格要求是什么：单张图还是多张")
    assert c >= 0.75, (j, c)
    assert is_near_duplicate("Eb/N0 扫描范围和步长是多少",
                             "扫描范围与步长具体是多少")
    assert not is_near_duplicate("PNG 的具体规格是什么",
                                 "CSV 需要包含哪些列？")
    # 否定要义相反 —— 字组上几乎一样，但要求相反，不能当成同一件事。
    assert not is_near_duplicate("图表是否需要误差棒", "图表不需要误差棒")
    # 下限与上限只差一字，纯 unigram 会误判，bigram 保留了区分。
    assert not is_near_duplicate("误码率下限要测到多少", "误码率上限要测到多少")

    kept = filter_near_duplicates(
        ["PNG 的具体规格是什么", "PNG 的具体输出规格要求是什么：单张图还是多张"],
        [])
    assert len(kept) == 1


def test_near_duplicate_rule_on_labeled_real_cases():
    """真实数据标注集的回归。

    标注集全部来自真实端点跑出来的澄清问题 —— 手写的理想用例容易只
    覆盖自己想到的写法，模型会写出你想不到的。

    这条断言的取向是**宁可漏判不可误杀**：词法相似度有天花板，判不出的
    靠提示词解决（模型看不到待答复的问题才会重问），但误杀一条不同
    的问题，CEO 就白答一遍却什么也没解决。
    """
    from packages.shared.clarify_dedup import is_near_duplicate
    from tests.clarify_dedup_cases import LABELED_PAIRS, OPPOSED_PAIRS

    missed = []
    for a, b, same in LABELED_PAIRS:
        got = is_near_duplicate(a, b)
        if got and not same:
            pytest.fail("误判为近义（不同的事被合并）：\n  A: %s\n  B: %s"
                        % (a, b))
        if same and not got:
            missed.append((a, b))
    # 漏判率上限：词法判不出的那些留给提示词，不靠放宽阈值硬抓。
    assert len(missed) <= 11, missed

    # 相反的要求必须判为不同 —— 否则 CEO 会给出互相矛盾的信息。
    for a, b in OPPOSED_PAIRS:
        assert not is_near_duplicate(a, b), (a, b)


def test_pending_questions_are_shown_to_model(client, session):
    """待答复的问题必须进提示词 —— 这是澄清增殖的根因。

    模型看不到 CEO 手上已有的待办，只能凭记忆重问，换个措辞就变成一条
    新的待办。实测一条指令累积 25 个澄清问题，「PNG 规格」被问了 3 遍。
    """
    from packages.db.models import Clarification
    from packages.shared.intake import analyze_direction, build_prompt

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    q = session.execute(select(Clarification)).scalars().one()

    prompt = build_prompt("做一条 QPSK 链路的误码率实测", "linux-x86_64",
                          ["csv", "png"], [], pending=[
                              {"dimension": q.dimension, "question": q.question}])
    assert q.question in prompt
    assert "尚未答复" in prompt


def test_unknown_actor_cannot_answer_clarification(client, session):
    """未知主体答复澄清必须 403，不是 500。

    `clarification.answered_by` 有指向 agent 表的外键。身份前缀
    `user:` 只说明「这个标识声称是什么类型」，不证明它是谁 —— 未知
    主体如果还能通过授权，写库时就是 FOREIGN KEY constraint failed，
    一次越权请求变成 500。
    """
    from packages.db.models import Clarification
    from packages.shared.intake import analyze_direction

    pid = make_project(client)
    res = _submit(client, pid)
    session.commit()

    analyze_direction(session, res["direction_id"],
                      transport=_transport(ANALYSIS_OUTPUT))
    session.commit()
    q = session.execute(select(Clarification)).scalars().one()

    resp = client.post("/api/v1/directions/%s/clarifications/%s/answer"
                       % (res["direction_id"], q.question_id),
                       headers=as_("user:ghost"), json={"answer": "1e-3"})
    assert resp.status_code == 403, resp.text
    assert resp.json().get("code") == "PERMISSION_DENIED", resp.text


def test_unknown_actor_gets_no_personal_permissions(session):
    """未知 user/agent 主体不得拿到任何个人权限位。

    曾经 `ACTOR_TYPE_PERMS["user"] = {ceo, member}` 无条件生效，
    `user:ghost` 直接拿到 CEO 权限 —— 身份前缀不是身份证明。
    """
    from packages.shared.permissions import resolve_principal

    ghost = resolve_principal(session, "user:ghost")
    assert not ghost.has("ceo")
    assert not ghost.has("member")

    # 已知 CEO 仍然正常
    ceo = resolve_principal(session, CEO)
    assert ceo.has("ceo")
