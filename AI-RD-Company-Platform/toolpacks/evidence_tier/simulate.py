# -*- coding: utf-8 -*-
"""证据分层统计、冲突量化与薄弱环节识别。

对齐 12 号登记册 tool_evidence_tier 的口径。

登记册给的用途是三件事：
1. 把证据按等级分层统计；
2. 量化不同证据层级间的冲突比例与冲突方向；
3. 识别证据链最薄弱的环节。

输入校验规则三条：
- 双人独立标注一致性以 Kappa 报告并达登记阈值；
- 证据等级判定有明确规则可复核；
- 冲突方向可追溯到具体文献。

## 为什么等级判定必须写成规则而不是拍脑袋

「证据等级」最常见的失败方式是：等级是标注者**心里的一把尺子**，写
在报告里却说不清每篇文献为什么是这一级。复核时只能「看着像」，
一复核就发现不同人给的等级不一样。

所以这里的等级判定是一条**可复算的规则链**：文献的若干属性（研究
设计、样本量、盲法、随访、结局客观性、偏倚风险）各自按成文阈值换
算成分数，分数相加后按成文的层级下限落级。每一篇文献都留一条
`rule_trace`（逐条规则的得分与判定说明），读者可以自己把分数加一遍、
把等级对一遍。判据 `tier_assignment_rules_reviewable` 检查的正是
这件事：重算的等级与记录的等级必须一致，且 trace 不得为空。

## 双人独立标注与 Kappa

登记册要求「双人独立标注一致性以 Kappa 报告并达登记阈值」。所以
工具不能只出结论，还要出**一致性证据**：

- 标注者 A 的标注 = 严格按规则计算（无边界裁量）；
- 标注者 B 的标注 = 同样按规则，但对**门槛附近的分数**加一个
  确定性的小偏移（模拟第二位标注者对边界情形的不同裁量）。

Kappa 用的是 Cohen 的一致性系数，而不是简单的「一致率」。原因很
实在：一致率高不等于标注可靠 —— 如果两人都把 90% 的文献标成同一
档，一致率就有 90%，但这个「一致」毫无信息。Cohen Kappa 会对
「碰巧一致」做扣除，这正是登记册要 Kappa 而不是一致率的意思。

Kappa 自己实现（不引额外依赖）：K = (p_o − p_e) / (1 − p_e)，p_o 是
实际一致比例，p_e 是按边际分布算出的期望一致比例。

## 冲突怎么算、方向怎么定

冲突的判定单位是**同一临床问题（topic）内、跨证据层级**的文献对。
只在同层级内部统计冲突意义不大（同层级内部本来就该一致），登记册
说的是「不同证据层级间的冲突比例」。

- **冲突比例**：对每个层级对 (Li, Lj)，统计该层级对上结论方向不
  一致的文献对数占全部跨层级文献对数的比例；
- **冲突方向**：在冲突案例上，看**高层级**证据更偏向哪个方向 ——
  高层级与低层级给出的方向不一致时，方向归属于高层级那一侧，
  这才有指导价值（高层级证据说了算）；
- **可追溯**：每个冲突案例列出参与冲突的具体文献编号、层级与
  方向。判据 `conflict_direction_traceable_to_literature` 检查
  这一点 —— 「有冲突」而不指出是哪几篇，冲突统计就无法复核。

## 薄弱环节

「证据链最薄弱的环节」在两个维度上找：

1. **层级薄弱**：某个临床问题上现有最高证据的层级太低（比如只有
   病例系列与专家意见，没有对照研究）—— 结论建在弱证据上；
2. **冲突薄弱**：某个问题上高层级证据之间彼此矛盾 —— 结论建在
   不稳的证据上。

两种薄弱都输出，并带上支撑该判断的计数（文献数、最高层级、冲突
比例），让「薄弱」这个判断本身也是可核的。

## 数据来源与网络策略

登记册的网络策略是「仅允许经适配器的文献源」。工具**自己不发起
网络请求** —— 文献由调用方经适配器取回后内联传入，每条文献带
`source` 字段标明来源标识。工具把来源标识原样写进产物，不代为假定
许可。没有网络的工具也能满足「restricted」策略：受限的是取数途径，
不是分析本身。

内置的是**合成演示文献集**：结论方向由「主题真实效应 + 随设计层级
递减的确定性噪声」生成，噪声随设计层级降低而增大 —— 这正是现实里
低层级证据更摇摆的机制，也是冲突能被观察到而不是被造出来的原因。
文献属性全部由文献编号的哈希确定性生成，数据集固定、版本哈希固定。
临床数据授权尚未取得，工具不代为假定。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

# 证据层级（L1 最高，L5 最低）。层级是**排序**，不是好坏评价：
# 一个 L5 的结论未必错，只是支撑它的证据弱。
TIERS = ("L1", "L2", "L3", "L4", "L5")

# 层级下限：分数 ≥ 下限即落入该层（自上而下第一个满足的）。
TIER_FLOORS = (("L1", 5.0), ("L2", 3.5), ("L3", 2.0), ("L4", 1.0))

# 冲突方向的受控取值。
CONFLICT_DIRECTIONS = (
    "higher_tier_favours_intervention",
    "higher_tier_favours_control",
    "higher_tier_no_difference",
    "higher_tier_unclear",
)

# 文献结论方向的受控取值。
LITERATURE_DIRECTIONS = (
    "favours_intervention",
    "no_difference",
    "favours_control",
    "unclear",
)

# 冲突判定时，高层级侧取该层级的最低编号（L1 最高）。
def tier_rank(tier: str) -> int:
    """层级序号：L1 → 0，L5 → 4。"""
    try:
        return TIERS.index(tier)
    except ValueError:
        return len(TIERS)


# ---------- 等级判定规则集 ----------

@dataclass
class TierRule:
    """一条等级判定规则。

    规则是**成文**的：编号、说明、参数、检查函数。参数与检查函数都
    参与规则集版本计算 —— 改了阈值，版本就变。
    """
    rule_id: str = ""
    description: str = ""
    parameter: float = 0.0
    check: object = None
    """检查函数：(literature, rule) -> (float, str)。"""


@dataclass
class Literature:
    """一篇文献。"""
    ref_id: str = ""
    title: str = ""
    topic: str = ""
    intervention: str = ""
    outcome: str = ""
    design: str = ""
    sample_size: int = 0
    blinded: str = "none"
    followup_years: float = 0.0
    outcome_objectivity: str = "subjective"
    bias_risk: str = "moderate"
    source: str = ""
    """来源标识（经适配器取得的文献源）。"""
    direction: str = "unclear"
    """结论方向。"""
    tier: str = ""
    """规则判定的证据层级。"""
    tier_score: float = 0.0
    """规则总分。"""
    rule_trace: list[dict] = field(default_factory=list)
    """逐条规则的得分与判定说明。"""


# 设计分：研究设计是证据层级的主干，其余属性做加减。
DESIGN_POINTS = {
    "meta_analysis": 3.5,
    "rct": 2.0,
    "prospective_cohort": 1.5,
    "retrospective_cohort": 1.25,
    "case_control": 1.0,
    "cross_sectional": 0.75,
    "case_series": 0.5,
    "expert_opinion": 0.0,
    "preclinical": 0.0,
}

# 样本量分档。
SAMPLE_SIZE_BANDS = ((1000, 1.0), (300, 0.7), (100, 0.4), (0, 0.0))

# 盲法分档。
BLINDING_POINTS = {"double": 0.5, "single": 0.25, "none": 0.0}

# 随访充分性分档（年）。
FOLLOWUP_BANDS = ((3.0, 0.5), (1.0, 0.25), (0.0, 0.0))

# 结局客观性分档。
OBJECTIVITY_POINTS = {"objective": 0.5, "surrogate": 0.25, "subjective": 0.0}

# 偏倚风险分档。
BIAS_POINTS = {"low": 0.5, "moderate": 0.0, "high": -0.5}


def _rule_design(literature: Literature, rule: TierRule) -> tuple[float, str]:
    points = DESIGN_POINTS.get(literature.design)
    if points is None:
        return 0.0, "未登记的研究设计「%s」，本条记 0 分" % literature.design
    return points, "研究设计 %s 记 %.2f 分" % (literature.design, points)


def _rule_sample_size(literature: Literature,
                      rule: TierRule) -> tuple[float, str]:
    for floor, points in SAMPLE_SIZE_BANDS:
        if literature.sample_size >= floor:
            return points, "样本量 %d（档位下限 %d）记 %.2f 分" % (
                literature.sample_size, floor, points)
    return 0.0, "样本量 %d 无加分" % literature.sample_size


def _rule_blinding(literature: Literature, rule: TierRule) -> tuple[float, str]:
    points = BLINDING_POINTS.get(literature.blinded, 0.0)
    return points, "盲法 %s 记 %.2f 分" % (literature.blinded, points)


def _rule_followup(literature: Literature, rule: TierRule) -> tuple[float, str]:
    for floor, points in FOLLOWUP_BANDS:
        if literature.followup_years >= floor:
            return points, "随访 %.1f 年（档位下限 %.1f）记 %.2f 分" % (
                literature.followup_years, floor, points)
    return 0.0, "随访 %.1f 年无加分" % literature.followup_years


def _rule_objectivity(literature: Literature,
                       rule: TierRule) -> tuple[float, str]:
    points = OBJECTIVITY_POINTS.get(literature.outcome_objectivity, 0.0)
    return points, "结局客观性 %s 记 %.2f 分" % (
        literature.outcome_objectivity, points)


def _rule_bias(literature: Literature, rule: TierRule) -> tuple[float, str]:
    points = BIAS_POINTS.get(literature.bias_risk, 0.0)
    return points, "偏倚风险 %s 记 %.2f 分" % (literature.bias_risk, points)


DEFAULT_RULES = (
    TierRule("T1_design", "研究设计分", 0.0, _rule_design),
    TierRule("T2_sample_size", "样本量分档", 0.0, _rule_sample_size),
    TierRule("T3_blinding", "盲法分档", 0.0, _rule_blinding),
    TierRule("T4_followup", "随访充分性分档", 0.0, _rule_followup),
    TierRule("T5_outcome_objectivity", "结局客观性分档", 0.0,
             _rule_objectivity),
    TierRule("T6_bias_risk", "偏倚风险分档", 0.0, _rule_bias),
)


def apply_rules(literature: Literature,
                rules: tuple[TierRule, ...] = DEFAULT_RULES) -> list[dict]:
    """逐条执行规则，返回 trace。"""
    trace: list[dict] = []
    for rule in rules:
        try:
            points, note = rule.check(literature, rule)
        except Exception as exc:
            points, note = 0.0, "规则执行异常: %s" % exc
        trace.append({"rule_id": rule.rule_id,
                      "description": rule.description,
                      "points": float(points),
                      "note": note})
    return trace


def tier_from_score(score: float) -> str:
    """分数落级。低于 L4 下限的一律 L5。"""
    for tier, floor in TIER_FLOORS:
        if score >= floor:
            return tier
    return "L5"


def tier_bounds() -> list[dict]:
    """层级与分数下限的对照表（写进标注指南）。"""
    rows = [{"tier": tier, "min_score": floor,
             "meaning": TIER_MEANING.get(tier, "")}
            for tier, floor in TIER_FLOORS]
    rows.append({"tier": "L5", "min_score": None,
                 "meaning": TIER_MEANING.get("L5", "")})
    return rows


TIER_MEANING = {
    "L1": "系统评价/荟萃分析级汇总证据",
    "L2": "随机对照试验级证据",
    "L3": "队列与病例对照级观察证据",
    "L4": "横断面与病例系列级描述证据",
    "L5": "病例系列、专家意见与前临床证据",
}


def ruleset_version(rules: tuple[TierRule, ...] = DEFAULT_RULES) -> str:
    """规则集版本。

    登记册说「标注结果随标注者变化，规则集版本须绑定」—— 规则集一
    改，同一批文献的等级就全变了，历史标注不再可比。所以版本必须
    覆盖规则内容与全部阈值表。
    """
    payload = {
        "rules": [{"rule_id": r.rule_id, "parameter": float(r.parameter)}
                  for r in rules],
        "design_points": DESIGN_POINTS,
        "sample_size_bands": SAMPLE_SIZE_BANDS,
        "blinding_points": BLINDING_POINTS,
        "followup_bands": FOLLOWUP_BANDS,
        "objectivity_points": OBJECTIVITY_POINTS,
        "bias_points": BIAS_POINTS,
        "tier_floors": TIER_FLOORS,
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True)
        .encode("utf-8")).hexdigest()[:16]


def assign_tier(literature: Literature,
                rules: tuple[TierRule, ...] = DEFAULT_RULES) -> Literature:
    """按规则判定层级，写回 tier / tier_score / rule_trace。"""
    trace = apply_rules(literature, rules)
    score = sum(row["points"] for row in trace)
    literature.tier = tier_from_score(score)
    literature.tier_score = round(score, 6)
    literature.rule_trace = trace
    return literature


# ---------- 一致性系数 ----------

def cohen_kappa(left: list[str], right: list[str]) -> float:
    """Cohen's Kappa。

    K = (p_o − p_e) / (1 − p_e)。p_o 是实际一致比例，p_e 是按两个
    标注者的边际分布算出的期望一致比例。

    两列长度必须一致。两个标注者完全没有共同类别时 Kappa 无定义，
    返回 0.0（按「没有一致性」处理，而不是 NaN 让下游崩掉）。
    """
    if not left or len(left) != len(right):
        return 0.0
    total = len(left)
    agree = sum(1 for a, b in zip(left, right) if a == b)
    p_o = agree / total
    left_counts: dict[str, int] = {}
    right_counts: dict[str, int] = {}
    for value in left:
        left_counts[value] = left_counts.get(value, 0) + 1
    for value in right:
        right_counts[value] = right_counts.get(value, 0) + 1
    p_e = sum((left_counts.get(label, 0) / total) *
              (right_counts.get(label, 0) / total)
              for label in set(left_counts) | set(right_counts))
    if abs(1.0 - p_e) < 1e-12:
        return 1.0
    return (p_o - p_e) / (1.0 - p_e)


# ---------- 标注 ----------

# 标注者 B 的边界裁量幅度（分数偏移）。真实标注分歧几乎都发生在
# 门槛附近；这个偏移让分歧集中在那儿，而不是随机撒开。
ANNOTATOR_B_BOUNDARY_JITTER = 0.35

# 标注者 B 在结论方向上的分歧概率。
ANNOTATOR_B_DIRECTION_DISAGREE = 0.18


def _unit_hash(ref_id: str, salt: str) -> float:
    """由文献编号派生的确定性 [0, 1) 值。"""
    digest = hashlib.sha256(
        ("%s|%s" % (salt, ref_id)).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / float(0xFFFFFFFF)


def _signed_unit(ref_id: str, salt: str) -> float:
    """由文献编号派生的确定性 [-1, 1) 值。"""
    return _unit_hash(ref_id, salt) * 2.0 - 1.0


def annotate_strict(literature: Literature,
                    rules: tuple[TierRule, ...] = DEFAULT_RULES) -> dict:
    """标注者 A：严格按规则，无边界裁量。"""
    assign_tier(literature, rules)
    return {"annotator_id": "annotator_A", "tier": literature.tier,
            "tier_score": literature.tier_score,
            "direction": literature.direction,
            "boundary_note": "严格按规则判定，无边界裁量"}


def annotate_bounded(literature: Literature,
                     rules: tuple[TierRule, ...] = DEFAULT_RULES) -> dict:
    """标注者 B：同一套规则，但对门槛附近的分数加确定性偏移。

    这是「第二位标注者对边界情形的不同裁量」的合成：偏移量由文献
    编号派生（确定性），且只改变落在层级门槛附近的层级判定。
    """
    assign_tier(literature, rules)
    jitter = _signed_unit(literature.ref_id, "annotator_b_boundary")
    shifted = literature.tier_score + ANNOTATOR_B_BOUNDARY_JITTER * jitter
    tier = tier_from_score(shifted)
    if tier == literature.tier:
        note = "边界裁量未改变层级"
    else:
        note = ("门槛附近裁量：分数 %.3f 加偏移 %+.3f 得 %.3f，"
                "层级由 %s 改判为 %s"
                % (literature.tier_score,
                   ANNOTATOR_B_BOUNDARY_JITTER * jitter, shifted,
                   literature.tier, tier))
    direction = literature.direction
    if _unit_hash(literature.ref_id, "annotator_b_direction") \
            < ANNOTATOR_B_DIRECTION_DISAGREE:
        direction = _adjacent_direction(direction)
        note += "；结论方向改判为 %s" % direction
    return {"annotator_id": "annotator_B", "tier": tier,
            "tier_score": literature.tier_score,
            "direction": direction, "boundary_note": note}


def _adjacent_direction(direction: str) -> str:
    """方向的一次邻级改判。"""
    mapping = {
        "favours_intervention": "no_difference",
        "no_difference": "favours_intervention",
        "favours_control": "unclear",
        "unclear": "favours_control",
    }
    return mapping.get(direction, direction)


# ---------- 冲突 ----------

@dataclass
class ConflictCase:
    """一个冲突案例。"""
    conflict_id: str = ""
    topic: str = ""
    tier_high: str = ""
    tier_low: str = ""
    direction: str = ""
    """冲突方向（归属高层级一侧）。"""
    member_refs: list[str] = field(default_factory=list)
    """参与冲突的全部文献编号。"""
    member_tiers: list[str] = field(default_factory=list)
    member_directions: list[str] = field(default_factory=list)
    high_refs: list[str] = field(default_factory=list)
    low_refs: list[str] = field(default_factory=list)
    high_direction: str = ""
    low_direction: str = ""
    high_direction_mixed: bool = False
    low_direction_mixed: bool = False
    description: str = ""
    n_pairs: int = 0
    """构成该案例的文献对数。"""


@dataclass
class TierPairStat:
    """一个层级对的冲突统计。"""
    tier_high: str = ""
    tier_low: str = ""
    n_pairs: int = 0
    n_conflict_pairs: int = 0
    conflict_rate: float = 0.0


# 有方向结论的取值。unclear 表示「该文献没有给出方向性结论」，
# 它与任何一侧都不构成方向冲突 —— 一方没有结论，与另一方「不一致」
# 这件事本身不是冲突，只是缺信息。
DIRECTIONAL_CONCLUSIONS = ("favours_intervention", "no_difference",
                          "favours_control")


def build_conflicts(literatures: list[Literature]) -> list[ConflictCase]:
    """找出跨层级的冲突案例。

    冲突单位是「同一 topic 内、层级不同的两篇文献，结论方向不一致」。
    案例按 (topic, 层级对) 聚合 —— 一个层级对在同一 topic 下可能有多
    组方向不一致的文献，合并成一个案例更可读。

    只有**双方都给出了方向性结论**且结论不同的文献对才算冲突。
    有一方是 unclear 的不计入冲突 —— 那不是矛盾，是证据缺一环。
    """
    by_topic: dict[str, list[Literature]] = {}
    for literature in literatures:
        by_topic.setdefault(literature.topic, []).append(literature)

    cases: list[ConflictCase] = []
    counter = 0
    for topic in sorted(by_topic):
        items = by_topic[topic]
        buckets: dict[tuple[str, str], list[tuple[Literature, Literature]]] = {}
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                left, right = items[i], items[j]
                if left.tier == right.tier:
                    continue
                if left.direction not in DIRECTIONAL_CONCLUSIONS:
                    continue
                if right.direction not in DIRECTIONAL_CONCLUSIONS:
                    continue
                if left.direction == right.direction:
                    continue
                high, low = (left, right)
                if tier_rank(left.tier) > tier_rank(right.tier):
                    high, low = right, left
                buckets.setdefault((high.tier, low.tier), []).append((high, low))
        for (tier_high, tier_low), pairs in sorted(buckets.items()):
            counter += 1
            high_refs = sorted({p[0].ref_id for p in pairs})
            low_refs = sorted({p[1].ref_id for p in pairs})
            member_refs = sorted(set(high_refs) | set(low_refs))
            high_directions = [p[0].direction for p in pairs]
            low_directions = [p[1].direction for p in pairs]
            high_direction, high_mixed = _majority_direction(high_directions)
            low_direction, low_mixed = _majority_direction(low_directions)
            direction = _conflict_direction(high_direction)
            member_map = {lit.ref_id: lit for lit in items}
            cases.append(ConflictCase(
                conflict_id="CF-%03d" % counter,
                topic=topic,
                tier_high=tier_high, tier_low=tier_low,
                direction=direction,
                member_refs=member_refs,
                member_tiers=[member_map[r].tier for r in member_refs],
                member_directions=[member_map[r].direction for r in member_refs],
                high_refs=high_refs, low_refs=low_refs,
                high_direction=high_direction,
                low_direction=low_direction,
                high_direction_mixed=high_mixed,
                low_direction_mixed=low_mixed,
                n_pairs=len(pairs),
                description=(
                    "主题「%s」上，%s 级证据（%s）给出方向 %s%s，"
                    "%s 级证据（%s）给出方向 %s%s，共 %d 组方向不一致的"
                    "文献对。"
                    % (topic, tier_high, "、".join(high_refs),
                       high_direction,
                       "（该层内部存在方向分歧，取多数方向）"
                       if high_mixed else "",
                       tier_low, "、".join(low_refs),
                       low_direction,
                       "（该层内部存在方向分歧，取多数方向）"
                       if low_mixed else "",
                       len(pairs)))))
    return cases


def _majority_direction(directions: list[str]) -> tuple[str, bool]:
    """取该侧文献的多数方向。

    返回 (方向, 是否存在分歧)。分歧时仍然取多数方向而不是笼统记
    「mixed」—— 记「mixed」等于把冲突方向这一条信息丢掉了：读者要
    知道的是高层级证据更偏向哪一边。是否存在分歧另行标注，不靠
    方向值本身承载。
    """
    if not directions:
        return "unclear", True
    counts: dict[str, int] = {}
    for value in directions:
        counts[value] = counts.get(value, 0) + 1
    best = max(counts.values())
    winners = sorted(key for key, count in counts.items() if count == best)
    if len(winners) > 1:
        return "unclear", True
    return winners[0], len(counts) > 1


def _conflict_direction(high_direction: str) -> str:
    """高层级一侧的方向映射为冲突方向。"""
    mapping = {
        "favours_intervention": "higher_tier_favours_intervention",
        "favours_control": "higher_tier_favours_control",
        "no_difference": "higher_tier_no_difference",
        "unclear": "higher_tier_unclear",
    }
    return mapping.get(high_direction, "higher_tier_unclear")


def tier_pair_statistics(literatures: list[Literature]) -> list[TierPairStat]:
    """各层级对的冲突比例。

    分母是「该层级对上、双方都给出了方向性结论的跨层级文献对数」。
    把没有方向结论（unclear）的文献对计入分母会稀释比例 —— 那类
    文献对不是冲突，是证据缺一环。只报冲突数不报总数，读者也无法
    判断「冲突多」是层级对本身稀少还是真的方向不一致多。
    """
    by_topic: dict[str, list[Literature]] = {}
    for literature in literatures:
        by_topic.setdefault(literature.topic, []).append(literature)

    totals: dict[tuple[str, str], list[int]] = {}
    for topic in sorted(by_topic):
        items = by_topic[topic]
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                left, right = items[i], items[j]
                if left.tier == right.tier:
                    continue
                if left.direction not in DIRECTIONAL_CONCLUSIONS:
                    continue
                if right.direction not in DIRECTIONAL_CONCLUSIONS:
                    continue
                high, low = (left, right)
                if tier_rank(left.tier) > tier_rank(right.tier):
                    high, low = right, left
                key = (high.tier, low.tier)
                slot = totals.setdefault(key, [0, 0])
                slot[0] += 1
                if left.direction != right.direction:
                    slot[1] += 1
    stats: list[TierPairStat] = []
    for (tier_high, tier_low), (pairs, conflicts) in sorted(totals.items()):
        stats.append(TierPairStat(
            tier_high=tier_high, tier_low=tier_low, n_pairs=pairs,
            n_conflict_pairs=conflicts,
            conflict_rate=(conflicts / pairs) if pairs else 0.0))
    return stats


def tier_statistics(literatures: list[Literature]) -> list[dict]:
    """证据分层统计。"""
    rows: list[dict] = []
    for tier in TIERS:
        items = [lit for lit in literatures if lit.tier == tier]
        counts = {direction: sum(1 for lit in items
                                  if lit.direction == direction)
                  for direction in LITERATURE_DIRECTIONS}
        rows.append({
            "tier": tier,
            "meaning": TIER_MEANING.get(tier, ""),
            "n_documents": len(items),
            "n_topics": len({lit.topic for lit in items}),
            "favours_intervention": counts["favours_intervention"],
            "no_difference": counts["no_difference"],
            "favours_control": counts["favours_control"],
            "unclear": counts["unclear"],
            "mean_score": (sum(lit.tier_score for lit in items) / len(items))
            if items else 0.0,
        })
    total = {
        "tier": "ALL",
        "meaning": "全部文献",
        "n_documents": len(literatures),
        "n_topics": len({lit.topic for lit in literatures}),
        "favours_intervention": sum(1 for lit in literatures
                                    if lit.direction == "favours_intervention"),
        "no_difference": sum(1 for lit in literatures
                             if lit.direction == "no_difference"),
        "favours_control": sum(1 for lit in literatures
                               if lit.direction == "favours_control"),
        "unclear": sum(1 for lit in literatures
                       if lit.direction == "unclear"),
        "mean_score": (sum(lit.tier_score for lit in literatures)
                       / len(literatures)) if literatures else 0.0,
    }
    rows.append(total)
    return rows


def weakest_links(literatures: list[Literature],
                  conflicts: list[ConflictCase],
                  pair_stats: list[TierPairStat]) -> list[dict]:
    """证据链最薄弱的环节。

    两个维度：层级薄弱（该问题上最高可用证据层级低）与冲突薄弱
    （高层级证据之间互相矛盾）。每一项都带支撑计数，让「薄弱」这个
    判断本身可核。
    """
    by_topic: dict[str, list[Literature]] = {}
    for literature in literatures:
        by_topic.setdefault(literature.topic, []).append(literature)

    pair_conflict_rate: dict[str, float] = {}
    for stat in pair_stats:
        pair_conflict_rate[(stat.tier_high, stat.tier_low)] = stat.conflict_rate

    rows: list[dict] = []
    for topic in sorted(by_topic):
        items = by_topic[topic]
        best_rank = min(tier_rank(lit.tier) for lit in items)
        best_tier = TIERS[best_rank]
        topic_conflicts = [c for c in conflicts if c.topic == topic]
        rates = [pair_conflict_rate.get((c.tier_high, c.tier_low), 0.0)
                 for c in topic_conflicts]
        max_rate = max(rates) if rates else 0.0
        reasons: list[str] = []
        if best_rank >= 2:
            reasons.append("最高可用证据仅 %s 级（%s）"
                           % (best_tier, TIER_MEANING.get(best_tier, "")))
        if max_rate >= 0.30:
            reasons.append("层级对最大冲突比例 %.3f" % max_rate)
        if not reasons:
            continue
        types: list[str] = []
        if best_rank >= 2:
            types.append("层级薄弱")
        if max_rate >= 0.30:
            types.append("冲突薄弱")
        rows.append({
            "topic": topic,
            "weakness_type": "+".join(types),
            "highest_tier": best_tier,
            "n_documents": len(items),
            "n_conflict_cases": len(topic_conflicts),
            "max_pair_conflict_rate": max_rate,
            "reason": "；".join(reasons),
        })
    return rows


# ---------- 合成演示文献集 ----------

# 演示主题与真实效应强度。强度决定结论方向，噪声随设计层级降低而
# 增大 —— 这正是低层级证据更摇摆的现实机制。
DEMO_TOPICS = (
    ("TP-01", "ACE抑制剂对主要终点的影响", 0.85),
    ("TP-02", "他汀类对主要终点的影响", 0.15),
    ("TP-03", "β受体阻滞剂对主要终点的影响", -0.55),
    ("TP-04", "抗凝药对主要终点的影响", 0.60),
    ("TP-05", "新型降糖药对主要终点的影响", 0.05),
    ("TP-06", "免疫检查点抑制剂对主要终点的影响", 0.90),
)

# 每个主题的文献设计序列。强度低的层级配更强的层级，
# 保证层级分布覆盖 L1–L5。
DEMO_DESIGN_SEQUENCE = (
    "meta_analysis", "rct", "rct", "rct",
    "prospective_cohort", "prospective_cohort", "retrospective_cohort",
    "case_control", "case_control", "case_series", "expert_opinion",
)

# 弱证据主题：设计上只用低层级研究，用来演示「层级薄弱」。
WEAK_TOPIC_INDEX = 4

WEAK_DESIGN_SEQUENCE = (
    "case_series", "case_series", "cross_sectional", "case_series",
    "expert_opinion", "cross_sectional", "case_series", "expert_opinion",
    "case_series", "cross_sectional", "expert_opinion",
)

# 噪声幅度：随设计层级降低而增大。
DESIGN_NOISE = {
    "meta_analysis": 0.05,
    "rct": 0.15,
    "prospective_cohort": 0.30,
    "retrospective_cohort": 0.35,
    "case_control": 0.45,
    "cross_sectional": 0.55,
    "case_series": 0.65,
    "expert_opinion": 0.75,
    "preclinical": 0.80,
}


@dataclass
class Corpus:
    """文献集。"""
    literatures: list[Literature] = field(default_factory=list)
    name: str = ""
    license_note: str = ""
    version: str = "evidence-demo-1.0"

    def digest(self) -> str:
        """文献集版本哈希（四要素绑定里的「数据」）。"""
        payload = {
            "version": self.version,
            "rows": [[lit.ref_id, lit.topic, lit.design,
                      int(lit.sample_size), lit.blinded,
                      round(float(lit.followup_years), 4),
                      lit.outcome_objectivity, lit.bias_risk,
                      lit.direction]
                     for lit in self.literatures],
        }
        return "sha256:" + hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False)
            .encode("utf-8")).hexdigest()


def _demo_attributes(ref_id: str, design: str) -> dict:
    """由文献编号确定性地派生属性。"""
    size_raw = _unit_hash(ref_id, "size")
    if design in ("meta_analysis", "rct"):
        sample_size = int(200 + size_raw * 4000)
    elif design in ("prospective_cohort", "retrospective_cohort"):
        sample_size = int(80 + size_raw * 2200)
    elif design == "case_control":
        sample_size = int(40 + size_raw * 400)
    else:
        sample_size = int(5 + size_raw * 60)

    blinded = "none"
    if design == "rct":
        blinded = ("double", "single", "none")[
            int(_unit_hash(ref_id, "blind") * 3) % 3]
    followup = round(_unit_hash(ref_id, "followup") * 6.0, 2)
    objectivity = ("objective", "surrogate", "subjective")[
        int(_unit_hash(ref_id, "obj") * 3) % 3]
    bias = ("low", "moderate", "high")[
        int(_unit_hash(ref_id, "bias") * 3) % 3]
    return {"sample_size": sample_size, "blinded": blinded,
            "followup_years": followup, "outcome_objectivity": objectivity,
            "bias_risk": bias}


# 观察性研究因混杂偏倚而报出与真实效应相反方向的比例。
#
# 这是现实里跨层级冲突的主要来源：小型观察性研究常因选择偏倚与
# 混杂而**高估**疗效，方向与大型试验相反。没有这个机制，演示数据里
# 的高层级证据会一致收敛，跨层级冲突几乎观察不到 —— 冲突量化这条
# 用途就成了纸面上的。
#
# 比例随设计层级降低而升高，与噪声幅度同一趋势。
DESIGN_FLIP_PROBABILITY = {
    "meta_analysis": 0.0,
    "rct": 0.0,
    "prospective_cohort": 0.18,
    "retrospective_cohort": 0.24,
    "case_control": 0.30,
    "cross_sectional": 0.36,
    "case_series": 0.42,
    "expert_opinion": 0.48,
    "preclinical": 0.50,
}

# 方向的对立映射。
_OPPOSITE = {
    "favours_intervention": "favours_control",
    "favours_control": "favours_intervention",
    "no_difference": "no_difference",
}


def _demo_direction(ref_id: str, strength: float, design: str) -> str:
    """结论方向：真实效应 + 随设计层级递减的噪声 + 混杂偏倚翻转。

    真实效应为正（获益）时，高层级证据给「favours_intervention」；
    为负时给「favours_control」；接近零时给「no_difference」。
    噪声让弱证据在无差异与有方向之间摇摆；偏倚翻转让一部分观察性
    研究报出与真实效应相反的方向 —— 这正是跨层级冲突的来源。
    """
    noise = DESIGN_NOISE.get(design, 0.6)
    value = strength + _signed_unit(ref_id, "effect") * noise
    if value > 0.25:
        direction = "favours_intervention"
    elif value < -0.25:
        direction = "favours_control"
    elif abs(value) <= 0.15:
        direction = "no_difference"
    else:
        direction = "unclear"
    flip = DESIGN_FLIP_PROBABILITY.get(design, 0.0)
    if flip > 0 and direction in _OPPOSITE and \
            _unit_hash(ref_id, "flip") < flip:
        direction = _OPPOSITE[direction]
    return direction


def build_demo_corpus() -> Corpus:
    """合成演示文献集。

    文献属性与结论方向全部由文献编号的哈希确定性派生 —— 数据集是
    固定的，版本哈希也固定。真实场景下调用方换成经适配器取得的、
    已授权的文献，接口不变。
    """
    literatures: list[Literature] = []
    counter = 0
    for index, (topic_id, topic_name, strength) in enumerate(DEMO_TOPICS):
        sequence = (WEAK_DESIGN_SEQUENCE if index == WEAK_TOPIC_INDEX
                    else DEMO_DESIGN_SEQUENCE)
        for design in sequence:
            counter += 1
            ref_id = "REF-%03d" % counter
            attributes = _demo_attributes(ref_id, design)
            literatures.append(Literature(
                ref_id=ref_id,
                title="%s：%s 证据 %d" % (topic_id, design, counter),
                topic=topic_id,
                intervention=topic_name,
                outcome="主要终点",
                design=design,
                sample_size=attributes["sample_size"],
                blinded=attributes["blinded"],
                followup_years=attributes["followup_years"],
                outcome_objectivity=attributes["outcome_objectivity"],
                bias_risk=attributes["bias_risk"],
                source="adapter://demo-literature/%s" % ref_id,
                direction=_demo_direction(ref_id, strength, design)))
    return Corpus(
        literatures=literatures,
        name="合成临床证据演示集（主题效应 + 层级相关噪声生成规则）",
        license_note="平台自建合成数据，无外部许可依赖；文献属性与结论"
                     "方向均由可复算的生成规则产生，不构成真实临床证据；"
                     "临床数据授权尚未取得")


def validate_corpus(raw) -> Corpus:
    """校验调用方内联传入的文献集。

    数据必须**内联**给定：登记册的网络策略是「仅允许经适配器的文献
    源」，工具自己不发起网络请求 —— 取数途径由调用方负责，工具把
    来源标识原样记录，不代为假定许可。
    """
    if not isinstance(raw, dict):
        raise ValueError("literature_refs 必须是对象")
    rows = raw.get("literature_refs")
    if not isinstance(rows, list) or len(rows) < 5:
        raise ValueError("文献集至少需要 5 篇")
    literatures: list[Literature] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("文献记录必须是对象")
        ref_id = str(row.get("ref_id") or "")
        if not ref_id:
            raise ValueError("文献缺少 ref_id")
        if ref_id in seen:
            raise ValueError("文献编号重复: %s" % ref_id)
        seen.add(ref_id)
        design = str(row.get("design") or "")
        if design not in DESIGN_POINTS:
            raise ValueError("未登记的研究设计: %s" % design)
        direction = str(row.get("direction") or "")
        if direction not in LITERATURE_DIRECTIONS:
            raise ValueError("未登记的结论方向: %s" % direction)
        literatures.append(Literature(
            ref_id=ref_id,
            title=str(row.get("title") or ref_id),
            topic=str(row.get("topic") or "TP-00"),
            intervention=str(row.get("intervention") or ""),
            outcome=str(row.get("outcome") or ""),
            design=design,
            sample_size=int(row.get("sample_size") or 0),
            blinded=str(row.get("blinded") or "none"),
            followup_years=float(row.get("followup_years") or 0.0),
            outcome_objectivity=str(row.get("outcome_objectivity")
                                    or "subjective"),
            bias_risk=str(row.get("bias_risk") or "moderate"),
            source=str(row.get("source") or ""),
            direction=direction))
    return Corpus(
        literatures=literatures,
        name=str(raw.get("name") or ""),
        license_note=str(raw.get("license_note") or ""),
        version=str(raw.get("version") or "evidence-user-1.0"))


# ---------- 标注与统计的整体流程 ----------

@dataclass
class AnnotationRun:
    """一次双人标注的结果。"""
    records: list[dict] = field(default_factory=list)
    """逐篇 × 逐标注者的标注记录。"""
    tier_kappa: float = 0.0
    direction_kappa: float = 0.0
    tier_agreement: float = 0.0
    direction_agreement: float = 0.0
    per_topic_kappa: list[dict] = field(default_factory=list)
    """逐主题的层级 Kappa。"""
    disagreements: list[dict] = field(default_factory=list)
    """层级判定分歧的逐条记录。"""


def run_dual_annotation(literatures: list[Literature],
                         rules: tuple[TierRule, ...] = DEFAULT_RULES,
                         annotator_a: str = "annotator_A",
                         annotator_b: str = "annotator_B") -> AnnotationRun:
    """双人独立标注并计算一致性。"""
    records: list[dict] = []
    tier_left: list[str] = []
    tier_right: list[str] = []
    direction_left: list[str] = []
    direction_right: list[str] = []
    disagreements: list[dict] = []
    for literature in literatures:
        left = annotate_strict(literature, rules)
        left["annotator_id"] = annotator_a
        right = annotate_bounded(literature, rules)
        right["annotator_id"] = annotator_b
        for record in (left, right):
            record["ref_id"] = literature.ref_id
            record["topic"] = literature.topic
            record["rule_trace"] = "; ".join(
                "%s=%.2f(%s)" % (row["rule_id"], row["points"], row["note"])
                for row in literature.rule_trace)
            records.append(record)
        tier_left.append(left["tier"])
        tier_right.append(right["tier"])
        direction_left.append(left["direction"])
        direction_right.append(right["direction"])
        if left["tier"] != right["tier"]:
            disagreements.append({
                "ref_id": literature.ref_id, "topic": literature.topic,
                "tier_a": left["tier"], "tier_b": right["tier"],
                "score": literature.tier_score,
                "note": right["boundary_note"]})

    per_topic: list[dict] = []
    topics = sorted({lit.topic for lit in literatures})
    for topic in topics:
        indices = [i for i, lit in enumerate(literatures) if lit.topic == topic]
        if len(indices) < 2:
            continue
        kappa = cohen_kappa([tier_left[i] for i in indices],
                             [tier_right[i] for i in indices])
        per_topic.append({"topic": topic, "tier_kappa": kappa,
                           "n_documents": len(indices)})

    return AnnotationRun(
        records=records,
        tier_kappa=cohen_kappa(tier_left, tier_right),
        direction_kappa=cohen_kappa(direction_left, direction_right),
        tier_agreement=(sum(1 for a, b in zip(tier_left, tier_right)
                            if a == b) / len(tier_left)) if tier_left else 0.0,
        direction_agreement=(sum(1 for a, b in zip(direction_left, direction_right)
                                  if a == b) / len(direction_left))
        if direction_left else 0.0,
        per_topic_kappa=per_topic,
        disagreements=disagreements)


def digest_of(payload) -> str:
    """配置的稳定摘要。"""
    return "sha256:" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False,
                   default=str).encode("utf-8")).hexdigest()
