# -*- coding: utf-8 -*-
"""证据分层、冲突量化与薄弱环节识别的校验判据。

照 12 号登记册 tool_evidence_tier 的三条规则落地：

1. 双人独立标注一致性以 Kappa 报告并达登记阈值；
2. 证据等级判定有明确规则可复核；
3. 冲突方向可追溯到具体文献。

登记册这一条工具的等级是 **L2**，所以全部判据按 L2 处理。

## 三条规则怎么变成可检验的判据

登记册的措辞是研究方法的描述，不是判据。把它变成判据时要找到
**能算的量**。

第 1 条的检验形式是**数值下限**：两位标注者的层级判定必须算出
Cohen Kappa，且不低于登记阈值（默认 0.60）。用一致率代替 Kappa
不行 —— 一致率会被「碰巧一致」抬高，而 Kappa 扣掉了这一部分。判据
要求 Kappa 落在受控值内且是有限数（无定义的 Kappa 不能当作通过）。

第 2 条的检验形式是**重算一致**：把每篇文献的 rule_trace 里的
逐条得分加起来，重新落级，重算结果必须与记录的层级一致；trace 不得
为空，且必须覆盖规则集的每一条规则（少一条规则就等于少判了一次，
重算当然也对得上 —— 所以要检查覆盖，而不只是检查对得上）。

第 3 条的检验形式是**引用完整性**：每个冲突案例必须列出参与的
具体文献编号，这些编号必须真实存在于文献集里；冲突方向必须落在受控
取值内；高层级一侧与低层级一侧都必须非空。只报「有冲突」而不指出
是哪几篇，冲突统计就无法复核。

## 另外加的工具自身检查

- 文献集版本哈希必须绑定在配置上：改文献内容，哈希必须变；
- 规则集版本必须绑定：改规则参数或阈值表，版本必须变；
- 冲突比例必须落在 [0, 1] 内，且分母不得为 0；
- 分层统计必须覆盖全部文献（每篇都要落进某一层）；
- 最薄弱环节必须被识别出来（用途明确要求，识别不出来等于没做）；
- 同参数同种子复现。
"""
from __future__ import annotations

from toolpacks._common import judge_binary, judge_ratio

# 双人标注一致性的登记阈值（Kappa 下限）。
DEFAULT_KAPPA_THRESHOLD = 0.60

# 规则复核时允许的重算得分误差（浮点累加误差）。
RECOMPUTE_EPSILON = 1e-9

# 冲突比例的合法区间。
CONFLICT_RATE_MIN = 0.0
CONFLICT_RATE_MAX = 1.0


def judge_dual_annotation_kappa(annotation, threshold: float) -> dict:
    """双人独立标注一致性以 Kappa 报告并达登记阈值。

    判据量的是**层级判定**的 Kappa —— 证据等级是这套工具的核心
    分歧点，方向标注的一致性另有一条附带检查。
    """
    kappa = float(annotation.tier_kappa)
    if not (kappa == kappa) or kappa in (float("inf"), float("-inf")):
        return judge_binary(
            "dual_annotation_kappa_meets_threshold", "L2", False,
            "Kappa 无定义（两位标注者没有共同类别），无法判定一致性",
            detail={"kappa": None, "threshold": threshold,
                    "tier_agreement": float(annotation.tier_agreement)})
    result = judge_ratio(
        "dual_annotation_kappa_meets_threshold", "L2", kappa, threshold,
        mode="lower", abs_floor=0.0, relative=0.0,
        reason_text="双人独立标注的层级 Kappa %.4f 低于登记阈值 %.4f"
                    % (kappa, threshold),
        extra_actual={"threshold": float(threshold),
                      "tier_agreement": float(annotation.tier_agreement),
                      "direction_kappa": float(annotation.direction_kappa),
                      "n_disagreements": len(annotation.disagreements)})
    return result


def judge_direction_agreement(annotation, threshold: float) -> dict:
    """结论方向标注的一致性（下限型）。

    与层级 Kappa 分开报：方向分歧与层级分歧是两种不同的错误，混在
    一个数里会掩盖问题。
    """
    kappa = float(annotation.direction_kappa)
    result = judge_ratio(
        "annotation_direction_kappa_reported", "L2", kappa, threshold,
        mode="lower", abs_floor=0.0, relative=0.0,
        reason_text="结论方向标注 Kappa %.4f 低于登记阈值 %.4f"
                    % (kappa, threshold),
        extra_actual={"threshold": float(threshold),
                      "direction_agreement":
                          float(annotation.direction_agreement)})
    return result


def judge_tier_rules_reviewable(literatures: list,
                                rule_ids: list[str]) -> dict:
    """证据等级判定有明确规则可复核。

    检查两件事：
    1. 每篇文献的 rule_trace 非空，且**覆盖规则集的每一条规则**；
    2. 把 trace 里的得分相加重新落级，结果必须与记录的层级一致。
    """
    problems: list[str] = []
    expected_ids = set(rule_ids)
    mismatches: list[str] = []
    missing_trace: list[str] = []
    incomplete_trace: list[str] = []
    for literature in literatures:
        trace = list(literature.rule_trace or [])
        if not trace:
            missing_trace.append(literature.ref_id)
            continue
        covered = {row.get("rule_id") for row in trace}
        if covered != expected_ids:
            incomplete_trace.append(literature.ref_id)
        score = sum(float(row.get("points") or 0.0) for row in trace)
        recomputed = _tier_from_score(score)
        if recomputed != literature.tier:
            mismatches.append("%s：记录 %s，重算 %s（分数 %.4f）"
                              % (literature.ref_id, literature.tier,
                                 recomputed, score))
    if missing_trace:
        problems.append("有 %d 篇文献没有规则判定记录（trace 为空）"
                        % len(missing_trace))
    if incomplete_trace:
        problems.append("有 %d 篇文献的规则判定记录未覆盖全部规则"
                        % len(incomplete_trace))
    if mismatches:
        problems.append("有 %d 篇文献的层级与规则重算结果不符" % len(mismatches))
    ok = not problems
    return judge_binary(
        "tier_assignment_rules_reviewable", "L2", ok, "；".join(problems),
        detail={"n_documents": len(literatures),
                "n_rules": len(rule_ids),
                "mismatches": mismatches[:20],
                "missing_trace": missing_trace[:20],
                "incomplete_trace": incomplete_trace[:20]})


def _tier_from_score(score: float) -> str:
    """按层级下限落级（与 simulate.tier_from_score 同一口径）。"""
    from toolpacks.evidence_tier.simulate import TIER_FLOORS

    for tier, floor in TIER_FLOORS:
        if score >= floor:
            return tier
    return "L5"


def judge_conflict_direction_traceable(conflicts: list,
                                       literatures: list,
                                       directions: tuple[str, ...]) -> dict:
    """冲突方向可追溯到具体文献。

    每个冲突案例必须：
    - 列出参与冲突的文献编号，且编号真实存在于文献集；
    - 高层级一侧与低层级一侧都非空；
    - 方向落在受控取值内；
    - 带一段可读的说明。
    """
    known = {lit.ref_id for lit in literatures}
    problems: list[str] = []
    unknown: list[str] = []
    empty_sides: list[str] = []
    bad_direction: list[str] = []
    no_description: list[str] = []
    for case in conflicts:
        refs = list(case.member_refs or [])
        if not refs:
            problems.append("冲突案例 %s 没有列出参与文献" % case.conflict_id)
            continue
        missing = [ref for ref in refs if ref not in known]
        if missing:
            unknown.append("%s 引用了不存在的文献 %s"
                           % (case.conflict_id, "、".join(missing)))
        if not case.high_refs or not case.low_refs:
            empty_sides.append(case.conflict_id)
        if case.direction not in directions:
            bad_direction.append("%s 方向 %s 不在受控集合内"
                                 % (case.conflict_id, case.direction))
        if not case.description:
            no_description.append(case.conflict_id)
    if unknown:
        problems.append("有 %d 个冲突案例引用了不存在的文献" % len(unknown))
    if empty_sides:
        problems.append("有 %d 个冲突案例的高层级或低层级一侧为空"
                        % len(empty_sides))
    if bad_direction:
        problems.append("有 %d 个冲突案例的方向不在受控集合内"
                        % len(bad_direction))
    if no_description:
        problems.append("有 %d 个冲突案例没有说明" % len(no_description))
    ok = not problems
    return judge_binary(
        "conflict_direction_traceable_to_literature", "L2", ok,
        "；".join(problems),
        detail={"n_conflicts": len(conflicts),
                "unknown_refs": unknown[:20],
                "empty_sides": empty_sides[:20],
                "bad_direction": bad_direction[:20],
                "no_description": no_description[:20]})


def judge_conflict_rates_valid(pair_stats: list) -> dict:
    """冲突比例必须落在 [0, 1] 内，且分母非零。

    比例的分母是该层级对上的**全部**跨层级文献对数。只报冲突数不
    报总数，读者无法判断「冲突多」是层级对本身稀少还是真的方向不一
    致多。
    """
    problems: list[str] = []
    bad_rate: list[str] = []
    zero_denominator: list[str] = []
    for stat in pair_stats:
        if stat.n_pairs <= 0:
            zero_denominator.append("%s/%s" % (stat.tier_high, stat.tier_low))
            continue
        if not (CONFLICT_RATE_MIN <= stat.conflict_rate
                <= CONFLICT_RATE_MAX):
            bad_rate.append("%s/%s 比例 %.4f 越界"
                            % (stat.tier_high, stat.tier_low,
                               stat.conflict_rate))
    if zero_denominator:
        problems.append("有 %d 个层级对的文献对数为 0，冲突比例无定义"
                        % len(zero_denominator))
    if bad_rate:
        problems.append("有 %d 个层级对的冲突比例越界" % len(bad_rate))
    ok = not problems
    return judge_binary(
        "conflict_rates_well_defined", "L2", ok, "；".join(problems),
        detail={"n_pairs_stats": len(pair_stats),
                "bad_rate": bad_rate[:20],
                "zero_denominator": zero_denominator[:20]})


def judge_tier_statistics_complete(literatures: list,
                                   tier_rows: list) -> dict:
    """证据分层统计必须覆盖全部文献。

    每篇文献都要落进某一层，且分层统计表里各层文献数之和必须等于
    文献总数 —— 少算的文献就是「分层统计漏了一部分」。
    """
    tiers = {row["tier"]: row for row in tier_rows if row["tier"] != "ALL"}
    problems: list[str] = []
    total_row = next((row for row in tier_rows if row["tier"] == "ALL"), None)
    if total_row is None:
        problems.append("分层统计缺少合计行")
    counted = sum(int(row.get("n_documents") or 0) for row in tiers.values())
    if counted != len(literatures):
        problems.append("分层统计各层文献数之和 %d 与文献总数 %d 不符"
                        % (counted, len(literatures)))
    unassigned = [lit.ref_id for lit in literatures if not lit.tier]
    if unassigned:
        problems.append("有 %d 篇文献没有层级判定" % len(unassigned))
    if total_row is not None and \
            int(total_row.get("n_documents") or 0) != len(literatures):
        problems.append("合计行的文献数与文献总数不符")
    ok = not problems
    return judge_binary(
        "tier_statistics_cover_all_documents", "L2", ok, "；".join(problems),
        detail={"n_documents": len(literatures),
                "counted": counted,
                "tier_counts": {key: int(row.get("n_documents") or 0)
                                for key, row in tiers.items()},
                "unassigned": unassigned[:20]})


def judge_weakest_links_identified(weak_rows: list) -> dict:
    """必须识别出证据链最薄弱的环节。

    登记册用途明写「识别证据链最薄弱的环节」。识别不出来（结果为
    空）意味着这一项交付内容没做。
    """
    problems: list[str] = []
    if not weak_rows:
        problems.append("没有识别出任何薄弱环节，证据链薄弱性分析未产出")
    missing_reason = [row.get("topic") for row in weak_rows
                      if not row.get("reason")]
    if missing_reason:
        problems.append("有 %d 个薄弱环节没有说明原因"
                        % len(missing_reason))
    ok = not problems
    return judge_binary(
        "weakest_evidence_links_identified", "L2", ok, "；".join(problems),
        detail={"n_weak_links": len(weak_rows),
                "types": sorted({row.get("weakness_type", "")
                                 for row in weak_rows}),
                "missing_reason": missing_reason[:20]})


def judge_corpus_digest_bound(corpus_digest: str, config_payload: dict,
                               mutated_digest: str) -> dict:
    """文献集版本哈希与配置绑定。

    和模型权重哈希那条一样，「绑定」不能理解成「摘要里含有哈希」。
    检验形式是：主动篡改文献内容后，重算的摘要必须改变。
    """
    recorded = str((config_payload.get("corpus") or {}).get(
        "version_hash") or "")
    problems: list[str] = []
    if not recorded:
        problems.append("配置里没有记录文献集版本哈希")
    elif recorded != corpus_digest:
        problems.append("配置里记录的文献集版本哈希与实际不一致")
    if mutated_digest == corpus_digest:
        problems.append("改变文献内容后版本哈希未变，文献集未与配置绑定")
    ok = not problems
    return judge_binary(
        "corpus_version_hash_bound_to_config", "L2", ok, "；".join(problems),
        detail={"corpus_hash": corpus_digest[:24],
                "recorded_hash": recorded[:24] if recorded else "",
                "mutated_hash": mutated_digest[:24]})


def judge_ruleset_version_bound(ruleset_version: str,
                                config_payload: dict,
                                mutated_version: str) -> dict:
    """等级判定规则集版本必须绑定。

    登记册明写「标注结果随标注者变化，规则集版本须绑定」—— 规则集
    一改，同一批文献的等级就全变了，历史标注不再可比。所以规则参数
    与阈值表的任何改动都必须让版本号变。
    """
    recorded = str((config_payload.get("ruleset") or {}).get(
        "version") or "")
    problems: list[str] = []
    if not recorded:
        problems.append("配置里没有记录规则集版本")
    elif recorded != ruleset_version:
        problems.append("配置里记录的规则集版本与实际不一致")
    if mutated_version == ruleset_version:
        problems.append("改变规则参数后规则集版本未变，规则集未与配置绑定")
    ok = not problems
    return judge_binary(
        "tier_ruleset_version_bound_to_config", "L2", ok, "；".join(problems),
        detail={"ruleset_version": ruleset_version,
                "recorded_version": recorded,
                "mutated_version": mutated_version})


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同数据与种子 L1 复现。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同数据与种子下两次运行结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
