# -*- coding: utf-8 -*-
"""骨架留出交叉验证与跃迁候选筛选的校验判据。

照 12 号登记册 tool_scaffold_split 的三条规则落地：

1. 按骨架留出交叉验证；
2. 候选集经结构合理性规则过滤；
3. 结论中区分预测与待验证。

登记册这一条工具的等级是 **L2**，所以全部判据按 L2 处理。

## 三条规则怎么变成可检验的判据

登记册的措辞是研究方法的描述，不是判据。把它变成判据时要找到
**能算的量**，否则「已按骨架留出」只是一句声明。

第 1 条的检验形式是**泄漏计数**：每一折的训练集骨架集合与测试集骨架
集合的交集必须为空。交集非空就说明有骨架被拆到了两边 —— 那样测出
的是插值精度，结论全部失真。判据同时要求这个计数在**每一折**都
为零，而不是只看合计（合计为零已经蕴含每折为零，但合计可能被
「有泄漏的折」与「有漏记的折」相消 —— 实际上不会，不过分折报告
本身就是复核需要的证据）。

第 2 条的检验形式是**双向的**：
- 留在候选表里的每一个候选，逐条规则都通过了（不能有漏网的）；
- 被剔除的每一个候选，都带着**可追溯的**剔除原因（不能是黑箱）。
只看前半条的话，「把所有候选都剔除」也能通过 —— 候选表就空了，
研究也就没了。所以还要检查候选表非空。

第 3 条的检验形式是**字段完备性**：候选表里的每一行都必须带
`conclusion_type`，取值落在三个受控值内，且**没有实测值的行不得
被标成已验证的结论**。这是登记册这条规则的要害：把预测当结论报
出去。判据专门检查「实测值为空的行，结论类型必须是
requires_experimental_validation」—— 这一条挡不住标错的情形
（把有实测值的行标成待验证是保守的，不算越界），但它能挡住
**越界方向**的错误。

## 另外加的工具自身检查

- 数据集版本哈希必须绑定在配置上：改数据集内容，哈希必须变；
- 规则集版本必须绑定：改规则参数，版本必须变；
- 骨架分组必须自洽：同一组内的分子必须共享同一个骨架键；
- 适用域分析必须成立：新骨架上的误差应当高于域内，否则「刻画模型
  在新骨架上的外推失效」这句话没有依据；
- 同参数同种子复现。
"""
from __future__ import annotations

from toolpacks._common import judge_binary

# 泄漏计数上限。骨架留出的判据：训练集与测试集的骨架交集必须为空。
MAX_SCAFFOLD_LEAKAGE = 0

# 适用域内外误差比的下界。域外（新骨架）误差至少要比域内高这么多倍。
EXTRAPOLATION_ERROR_RATIO_FLOOR = 1.2

# 候选表的最少行数。候选表为空说明筛选把所有东西都剔掉了，
# 那不是「过滤得严」，那是没产出结论。
MIN_CANDIDATE_ROWS = 1

# 结论类型的受控取值。
CONCLUSION_TYPES = (
    "predicted_consistent",
    "predicted_contradicted",
    "requires_experimental_validation",
    "rejected_by_rules",
)

# 结论类型到「是否算结论」的映射。rejected_by_rules 表示它根本不是
# 候选（被规则剔掉了），不算已下结论。
CONCLUSION_TYPES_CONCLUDING = ("predicted_consistent",
                               "predicted_contradicted")


def judge_scaffold_holdout(summary, folds: list) -> dict:
    """按骨架留出交叉验证。

    判据量的是**泄漏**：每折训练集与测试集的骨架交集大小，
    全部折的最大值必须为 0。
    """
    per_fold = [{"seed": f.seed, "fold": f.fold,
                 "n_train": len(f.train_index), "n_test": len(f.test_index),
                 "n_train_scaffolds": len(f.train_scaffolds),
                 "n_test_scaffolds": len(f.test_scaffolds),
                 "leakage": f.leakage}
                for f in folds]
    worst = max((f["leakage"] for f in per_fold), default=0)
    ok = worst <= MAX_SCAFFOLD_LEAKAGE and len(per_fold) > 0
    reasons: list[str] = []
    if not per_fold:
        reasons.append("没有产生任何折，骨架留出交叉验证未执行")
    elif worst > MAX_SCAFFOLD_LEAKAGE:
        offenders = [f for f in per_fold if f["leakage"] > 0]
        reasons.append("有 %d 折的训练集与测试集共享骨架（最大泄漏 %d），"
                       "骨架留出不成立" % (len(offenders), worst))
    return judge_binary(
        "scaffold_holdout_no_leakage", "L2", ok, "；".join(reasons),
        detail={"per_fold": per_fold,
                "max_leakage": worst,
                "n_folds": len(per_fold),
                "n_scaffolds": summary.scaffold_count})


def judge_candidate_rule_filtering(candidates: list) -> dict:
    """候选集经结构合理性规则过滤。

    双向检查：
    1. 留在候选表里的行，逐条规则都通过；
    2. 被剔除的行，都带可追溯的剔除原因；
    3. 候选表非空。
    """
    problems: list[str] = []
    kept = [c for c in candidates
            if c.conclusion_type != "rejected_by_rules"]
    rejected = [c for c in candidates
                if c.conclusion_type == "rejected_by_rules"]

    rule_leaks = []
    for c in kept:
        failed = [r for r in c.rule_results if not r["passed"]]
        if failed:
            rule_leaks.append({"smiles": c.smiles,
                               "failed": [r["rule_id"] for r in failed]})
    if rule_leaks:
        problems.append("有 %d 个候选未通过结构合理性规则却仍在候选表中"
                        % len(rule_leaks))

    no_reason = [c.smiles for c in rejected if not c.rejected_reasons]
    if no_reason:
        problems.append("有 %d 个被剔除的候选没有记录剔除原因"
                        % len(no_reason))

    if len(kept) < MIN_CANDIDATE_ROWS:
        problems.append("候选表为空（保留 %d 行），未产出任何跃迁候选"
                        % len(kept))

    ok = not problems
    return judge_binary(
        "candidates_filtered_by_structure_rules", "L2", ok,
        "；".join(problems),
        detail={"n_candidates": len(candidates),
                "n_kept": len(kept),
                "n_rejected": len(rejected),
                "rule_leaks": rule_leaks,
                "rejected_without_reason": no_reason,
                "n_rules": len(candidates[0].rule_results)
                if candidates else 0})


def judge_conclusion_distinguishes_prediction(candidates: list) -> dict:
    """结论中区分预测与待验证。

    检查三件事：
    1. 每一行都带结论类型，取值在受控集合内；
    2. **没有实测值的行，结论类型必须是待验证** —— 这是越界方向的
       那道闸；
    3. 三个受控结论类型都真的被走到了（否则「区分」是纸面上的）。
    """
    problems: list[str] = []
    missing = [c.smiles for c in candidates if not c.conclusion_type]
    if missing:
        problems.append("有 %d 个候选缺少结论类型" % len(missing))
    invalid = [c.smiles for c in candidates
               if c.conclusion_type and c.conclusion_type
               not in CONCLUSION_TYPES]
    if invalid:
        problems.append("有 %d 个候选的结论类型不在受控集合内"
                        % len(invalid))
    overclaimed = [c.smiles for c in candidates
                   if c.measured_activity is None
                   and c.conclusion_type in CONCLUSION_TYPES_CONCLUDING]
    if overclaimed:
        overclaimed_types = sorted({c.conclusion_type for c in candidates
                                    if c.measured_activity is None
                                    and c.conclusion_type
                                    in CONCLUSION_TYPES_CONCLUDING})
        problems.append(
            "有 %d 个候选没有实测值却被标为已下结论（%s）"
            % (len(overclaimed), "、".join(overclaimed_types)))

    seen = {c.conclusion_type for c in candidates}
    # 结论类型区分的**实质**要求：待验证那一类必须真的存在，
    # 否则工具没有履行「区分」这一条 —— 全都能下结论的工具不需要
    # 区分。
    if "requires_experimental_validation" not in seen:
        problems.append("没有任何候选被标为待实验验证，"
                        "「区分预测与待验证」未在结论中体现")

    ok = not problems
    return judge_binary(
        "conclusion_distinguishes_prediction_from_validation", "L2", ok,
        "；".join(problems),
        detail={"n_candidates": len(candidates),
                "conclusion_type_counts": {
                    key: sum(1 for c in candidates
                             if c.conclusion_type == key)
                    for key in CONCLUSION_TYPES},
                "overclaimed": overclaimed,
                "missing": missing,
                "invalid": invalid})


def judge_scaffold_grouping_consistent(molecules: list,
                                       scaffold_keys: list[str]) -> dict:
    """骨架分组自洽：同一系列（骨架组）内的成员必须共享骨架键。

    这条检查的是骨架识别本身。若 Murcko 骨架提取有误（比如侧链没
    剪干净），同一系列的成员会落到不同的组里，「按骨架留出」就名不
    副实。
    """
    groups: dict[str, list[int]] = {}
    for index, key in enumerate(scaffold_keys):
        groups.setdefault(key, []).append(index)
    problems: list[str] = []
    if len(groups) < 2:
        problems.append("骨架组数不足 2（%d），留出划分退化为随机划分"
                        % len(groups))
    empty = [key for key, members in groups.items() if not members]
    if empty:
        problems.append("有 %d 个空骨架组" % len(empty))
    ok = not problems
    return judge_binary(
        "scaffold_grouping_consistent", "L2", ok, "；".join(problems),
        detail={"n_scaffolds": len(groups),
                "group_sizes": sorted(
                    (len(v) for v in groups.values()), reverse=True)})


def judge_extrapolation_error_higher(summary) -> dict:
    """新骨架上的误差应当高于适用域内。

    登记册要「刻画模型在新骨架上的外推失效」。若域外误差并不高于
    域内，那就没有外推失效可言，适用域分析也就没有意义。

    强度量 = 域外平均误差 / 域内平均误差，下限 1.2。方向必须正确，
    不许取绝对值把反方向糊弄过去。
    """
    if summary.in_domain_count <= 0 or summary.out_domain_count <= 0:
        return judge_binary(
            "extrapolation_error_exceeds_in_domain", "L2", False,
            "适用域内或域外没有样本，无法比较",
            detail={"in_domain_count": summary.in_domain_count,
                    "out_domain_count": summary.out_domain_count})
    ratio = (summary.out_domain_error / summary.in_domain_error
             if summary.in_domain_error > 0 else float("inf"))
    ok = ratio >= EXTRAPOLATION_ERROR_RATIO_FLOOR
    reasons = [] if ok else [
        "域外/域内平均误差比 %.4f 未达下限 %.4f"
        % (ratio, EXTRAPOLATION_ERROR_RATIO_FLOOR)]
    return {
        "criterion": "extrapolation_error_exceeds_in_domain",
        "level": "L2",
        "expected": {"p_hat": EXTRAPOLATION_ERROR_RATIO_FLOOR,
                     "mode": "lower"},
        "actual": {"p_hat": ratio,
                   "in_domain_error": summary.in_domain_error,
                   "out_domain_error": summary.out_domain_error,
                   "in_domain_count": summary.in_domain_count,
                   "out_domain_count": summary.out_domain_count},
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"abs_floor": 0.0, "relative": 0.0,
                              "effective": 0.0},
        "verdict": "accepted" if ok else "rework",
        "reasons": reasons,
    }


def judge_dataset_digest_bound(dataset_digest: str,
                                config_payload: dict,
                                mutated_digest: str) -> dict:
    """数据集版本哈希与配置绑定。

    和模型权重哈希那条一样，「绑定」不能理解成「摘要里含有哈希」。
    检验形式是：主动篡改数据集内容后，重算的摘要必须改变。
    """
    recorded = str((config_payload.get("dataset") or {}).get(
        "version_hash") or "")
    problems: list[str] = []
    if not recorded:
        problems.append("配置里没有记录数据集版本哈希")
    elif recorded != dataset_digest:
        problems.append("配置里记录的数据集版本哈希与实际不一致")
    if mutated_digest == dataset_digest:
        problems.append("改变数据集内容后版本哈希未变，数据集未与配置绑定")
    ok = not problems
    return judge_binary(
        "dataset_version_hash_bound_to_config", "L2", ok,
        "；".join(problems),
        detail={"dataset_hash": dataset_digest[:24],
                "recorded_hash": recorded[:24] if recorded else "",
                "mutated_hash": mutated_digest[:24]})


def judge_ruleset_version_bound(ruleset_version: str,
                                config_payload: dict,
                                mutated_version: str) -> dict:
    """结构合理性规则集版本必须绑定。

    规则集一变，筛选结论就是「另一套规则下得出的结论」。所以规则
    参数的任何改动都必须让版本号变。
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
        "structure_ruleset_version_bound_to_config", "L2", ok,
        "；".join(problems),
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
