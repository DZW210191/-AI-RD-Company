# -*- coding: utf-8 -*-
"""分子性质预测与适用域刻画的校验判据。

照 12 号登记册 tool_mol_property 的三条规则落地：

1. 按结构相似度分箱后的误差单调趋势可复核；
2. 适用域内外的误差差异显著且可重复；
3. 模型权重哈希与配置绑定。

登记册这一条工具的等级是 **L2**，所以全部判据按 L2 处理。

## 判据的度量口径

第 1 条量的不是「误差」本身，而是**分箱后的误差与相似度之间的秩
相关**。秩相关是无量纲比值，取值落在 [−1, 1]，用「相似度越高误差
越小」的方向约定后，一个负的秩相关就是我们要的趋势。登记册说的是
「单调趋势可复核」，所以判据同时看两件事：

- **强度**：合并多种子的样本池上，秩相关须达到登记下界；
- **稳定性**：每一个种子单独算的秩相关也都得是负的。

只看合并池会掩盖「某个种子完全没有趋势」；只看单种子会因为每箱
只剩三五个样本而抖动。两者都要。

第 2 条量的也是比率：域外平均误差除以域内平均误差。登记册要求「差异
显著且可重复」，「显著」用秩和检验（Mann–Whitney U，单侧）的 p 值
表达，「可重复」用**每个种子单独的方向一致**表达。

这里不用「取绝对值」把判据糊弄过去：域外误差必须**大于**域内误差。
方向反了说明阈值定错了或者描述符族选错了 —— 那本身就是需要报告的
发现，不能靠取绝对值判成通过。

第 3 条是布尔结论：模型权重哈希必须与配置绑定。哈希覆盖对偶系数、
核参数、正则强度与描述符版本，换任何一个哈希就变。判据同时要求
**换种子不改变权重**（种子的作用是划分，不是训练）—— 这条把
「哈希绑定配置」和「哈希绑定种子」区分开：如果哈希随种子变，那
它绑定的其实是划分而不是模型配置。

另外加了两条工具自身的检查：可预测性质的预测误差必须真的有意义
（不能是恒等式），以及确定性复现。
"""
from __future__ import annotations

import math

import numpy as np
from scipy import stats

from toolpacks._common import judge_binary

# 分箱单调趋势：合并池上的秩相关下界。
#
# 秩相关落在 [−1, 1]。这里要求 ≤ −0.6，即「相似度越高、误差越小」
# 的趋势足够强，能压过一次划分随机性造成的抖动。取 −0.6 而不是
# 更严的 −0.8：分箱是有限样本，箱均值本身带噪，−0.8 会被单个
# 异常箱卡住。
MONOTONIC_RHO_THRESHOLD = -0.6

# 单种子秩相关的方向要求：每一个种子都必须是负的（严格小于 0）。
# 强度由合并池保证，方向一致性由单种子保证。
MONOTONIC_PER_SEED_MAX = 0.0

# 适用域内外误差比的下界。域外平均误差至少要比域内高这么多倍。
DOMAIN_ERROR_RATIO_FLOOR = 1.5

# 秩和检验的显著性水平。
DOMAIN_SIGNIFICANCE_ALPHA = 0.01

# 预测误差的上限（相对性质值标准差）。模型若只是把训练集均值复制
# 出来（恒等预测），相对误差约等于 1，超过这个上限就说明模型没有
# 真正学到东西。
PREDICTION_ERROR_FLOOR = 0.98


def judge_binned_error_trend(summary, edges: list[float]) -> dict:
    """按结构相似度分箱后的误差单调趋势可复核。

    summary 是 simulate.run_multi_seed 的结果。
    """
    usable = [row for row in summary.bin_rows
               if row["count"] >= 5]
    if len(usable) < 3:
        return judge_binary("binned_error_trend_monotonic", "L2", False,
                            "样本数足够的分箱不足 3 个，无法复核单调趋势",
                            detail={"n_usable_bins": len(usable),
                                    "edges": edges})

    rho = float(summary.pooled_rho)
    per_seed = [float(v) for v in summary.per_seed_rho]
    wrong_direction = [seed for seed, value
                       in zip(summary.seeds, per_seed)
                       if not value < MONOTONIC_PER_SEED_MAX]

    # 秩相关越负趋势越强，换算成「强度」以便和下界比较：
    # strength = −rho，落在 [0, 1]，1 表示完全单调。
    strength = -rho
    threshold_strength = -MONOTONIC_RHO_THRESHOLD

    reasons: list[str] = []
    if rho > MONOTONIC_RHO_THRESHOLD:
        reasons.append("合并样本池上的分箱秩相关 %.4f 未达登记下界 %.4f"
                       % (rho, MONOTONIC_RHO_THRESHOLD))
    if wrong_direction:
        reasons.append("种子 %s 的分箱秩相关方向非负，单调趋势不可重复"
                       % wrong_direction)

    ok = not reasons
    return {
        "criterion": "binned_error_trend_monotonic",
        "level": "L2",
        "expected": {"p_hat": threshold_strength, "mode": "lower"},
        "actual": {
            "p_hat": strength,
            "pooled_rho": rho,
            "per_seed_rho": per_seed,
            "n_usable_bins": len(usable),
            "bin_rows": usable,
        },
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"abs_floor": 0.0, "relative": 0.0,
                              "effective": 0.0},
        "verdict": "accepted" if ok else "rework",
        "reasons": reasons,
    }


def judge_domain_error_separation(summary, tau: float) -> dict:
    """适用域内外的误差差异显著且可重复。

    强度量：域外平均误差 / 域内平均误差。方向必须是「域外更大」。
    显著性量：Mann–Whitney U 单侧检验的 p 值。
    可重复量：每个种子单独看，域外误差都必须大于域内误差。
    """
    if summary.in_domain_count <= 0 or summary.out_domain_count <= 0:
        return judge_binary("domain_error_separation_significant", "L2",
                            False,
                            "适用域内或域外没有样本，无法比较误差",
                            detail={"tau": tau,
                                    "in_domain_count": summary.in_domain_count,
                                    "out_domain_count": summary.out_domain_count})

    in_errors: list[float] = []
    out_errors: list[float] = []
    for split in summary.splits:
        for error, similarity in zip(split.absolute_error,
                                     split.nearest_similarity):
            if similarity >= tau:
                in_errors.append(float(error))
            else:
                out_errors.append(float(error))

    in_mean = float(np.mean(in_errors))
    out_mean = float(np.mean(out_errors))
    ratio = out_mean / in_mean if in_mean > 0 else float("inf")

    _, p_value = stats.mannwhitneyu(out_errors, in_errors,
                                    alternative="greater")
    significant = p_value < DOMAIN_SIGNIFICANCE_ALPHA

    wrong_direction = [split.seed for split in summary.splits
                       if split.out_domain_count > 0
                       and split.out_domain_error <= split.in_domain_error]

    reasons: list[str] = []
    if not math.isfinite(ratio) or ratio < DOMAIN_ERROR_RATIO_FLOOR:
        reasons.append("域外/域内平均误差比 %.4f 未达登记下界 %.4f"
                       % (ratio, DOMAIN_ERROR_RATIO_FLOOR))
    if not significant:
        reasons.append("域内外误差差异的秩和检验 p = %.4g 未达显著性水平 %.4g"
                       % (p_value, DOMAIN_SIGNIFICANCE_ALPHA))
    if wrong_direction:
        reasons.append("种子 %s 上域外误差未大于域内误差，差异不可重复"
                       % wrong_direction)

    ok = not reasons
    return {
        "criterion": "domain_error_separation_significant",
        "level": "L2",
        "expected": {"p_hat": DOMAIN_ERROR_RATIO_FLOOR, "mode": "lower"},
        "actual": {
            "p_hat": ratio,
            "in_domain_error": in_mean,
            "out_domain_error": out_mean,
            "difference": out_mean - in_mean,
            "in_domain_count": len(in_errors),
            "out_domain_count": len(out_errors),
            "p_value": float(p_value),
            "significant": bool(significant),
            "tau": tau,
            "per_seed": [{"seed": s.seed,
                          "in_domain_error": s.in_domain_error,
                          "out_domain_error": s.out_domain_error,
                          "in_domain_count": s.in_domain_count,
                          "out_domain_count": s.out_domain_count}
                         for s in summary.splits],
        },
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"abs_floor": 0.0, "relative": 0.0,
                              "effective": 0.0},
        "verdict": "accepted" if ok else "rework",
        "reasons": reasons,
    }


def judge_weight_hash_bound_to_config(model_digest: dict,
                                       config_payload: dict,
                                       config_digest: str,
                                       mutated_digest: str) -> dict:
    """模型权重哈希与配置绑定。

    「绑定」不能理解成「摘要里含有哈希」—— 摘要就是哈希的产物，
    它不可能包含自己。真正的绑定含义是：**配置里任何影响模型的项
    变了，配置摘要就变**。所以判据做两件事：

    1. 配置里记录的权重哈希与模型算出的哈希一致；
    2. 主动篡改配置中影响模型的一项（这里是正则强度 λ），重新计算
       摘要 —— 摘要必须改变。摘要不变就说明该项没被绑定。
    """
    weight_hash = str(model_digest.get("weight_hash") or "")
    problems: list[str] = []
    if not weight_hash:
        problems.append("模型没有权重哈希")
    else:
        recorded = str((config_payload.get("model") or {}).get(
            "weight_hash") or "")
        if recorded != weight_hash:
            problems.append("配置里记录的权重哈希与模型算出的哈希不一致")
    if model_digest.get("n_train", 0) <= 0:
        problems.append("模型训练样本数为零")
    if not model_digest.get("descriptor_version"):
        problems.append("模型没有记录描述符版本")
    if mutated_digest == config_digest:
        problems.append("改变正则强度后配置摘要未变，配置未与模型绑定")
    ok = not problems
    return judge_binary(
        "model_weight_hash_bound_to_config", "L2", ok, "；".join(problems),
        detail={"weight_hash": weight_hash,
                "recorded_hash": (config_payload.get("model") or {}).get(
                    "weight_hash"),
                "config_digest_prefix": config_digest[:16],
                "mutated_digest_prefix": mutated_digest[:16],
                "kernel_power": model_digest.get("kernel_power"),
                "alpha": model_digest.get("alpha"),
                "descriptor_version":
                    model_digest.get("descriptor_version"),
                "n_train": model_digest.get("n_train")})


def judge_weight_hash_seed_independent(hash_by_seed: dict) -> dict:
    """模型权重不随数据划分种子改变。"""
    hashes = sorted(set(hash_by_seed.values()))
    ok = len(hashes) == 1
    return judge_binary(
        "model_weight_hash_seed_independent", "L2", ok,
        "模型权重哈希随种子改变（%d 个不同取值）" % len(hashes),
        detail={"hashes_by_seed": hash_by_seed,
                "n_distinct_hashes": len(hashes)})


def judge_prediction_error_meaningful(mae: float,
                                       target_std: float) -> dict:
    """预测误差有意义（模型不是恒等复制）。

    相对误差 = MAE / 性质值标准差。恒等预测（输出训练集均值）时
    相对误差约等于 1；真正学到结构的模型应当明显小于 1。

    判据用上限型：相对误差不得超过登记阈值。这里不套 judge_ratio
    的 expected 语义 —— 上限型判据的 expected 就是阈值本身，
    tolerance 给边界留余量；把 expected 设成 0 会让判据恒真。
    """
    if target_std <= 0:
        return judge_binary("prediction_error_meaningful", "L2", False,
                            "性质值标准差为零，无法归一化误差",
                            detail={"mae": mae, "target_std": target_std})
    relative = mae / target_std
    tolerance = max(0.0, 0.0 * abs(PREDICTION_ERROR_FLOOR))
    ok = relative <= PREDICTION_ERROR_FLOOR + tolerance
    reasons = [] if ok else [
        "预测相对误差 %.4f 未低于 %.4f，模型未真正学到结构关系"
        % (relative, PREDICTION_ERROR_FLOOR)]
    return {
        "criterion": "prediction_error_meaningful",
        "level": "L2",
        "expected": {"p_hat": PREDICTION_ERROR_FLOOR, "mode": "upper"},
        "actual": {"p_hat": relative, "mae": mae,
                   "target_std": target_std, "relative_error": relative,
                   "threshold": PREDICTION_ERROR_FLOOR},
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"abs_floor": tolerance, "relative": 0.0,
                              "effective": tolerance},
        "verdict": "accepted" if ok else "rework",
        "reasons": reasons,
    }


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同数据与种子 L1 复现。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同数据与种子下两次运行结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
