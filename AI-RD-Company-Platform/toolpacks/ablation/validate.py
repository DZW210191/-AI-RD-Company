# -*- coding: utf-8 -*-
"""特征组与模型族消融评估的校验判据。

照 12 号登记册 tool_ablation 的四条校验规则落地：

1. 多折交叉验证加多种子重复；
2. 效应量与显著性检验同时报告；
3. 数据版本与结果绑定；
4. 划分无泄漏。

**判据里为什么没有「效应量是否足够大」**：登记册没有登记质量门槛 ——
效应量多大算显著是研究结论，不是缺陷。把它写进判据会让平台去判
「这个特征重要不重要」，那是研究判断，不是验收判断。所以判据只判
**事实**：重复的折数与种子数够不够、效应量与显著性检验是否都报了出来、
数据版本是否与结果绑定、划分是否真的无泄漏。

**为什么 `p_hat` 都是自洽性比率**：阶段 7 的独立复核链路拿「同参数、
换种子」的两轮结果比对 `p_hat`。效应量与 p 值本身随种子变化 ——
折的划分变了，成对差值就变了，那是设计使然而非缺陷。把它们放进
`p_hat` 会让复核侧把抽样涨落判成失配。这里只把**同一轮内两处独立
实现算出同一结果**的一致度放进 `p_hat`：那类量在换种子后仍然一致，
而真实的效应量与 p 值照常写进产物的明细列里，供人看，不参与比对。
"""
from __future__ import annotations

import math

from toolpacks._common import judge_binary, judge_ratio

from . import simulate

# 自洽性判据的容差。
CONSISTENCY_RELATIVE = 0.02
CONSISTENCY_ABS_FLOOR = 1e-3


def judge_repetition_design(result) -> dict:
    """多折交叉验证加多种子重复（登记册第一条）。

    三条：折数不少于 5、种子数不少于 5、重复次数等于
    折数 × 种子数 × 模型族数 × 特征组数 —— 少一条说明有单元没跑满。
    """
    problems: list[str] = []
    if result.n_folds < simulate.MIN_FOLDS:
        problems.append("折数 %d 少于 %d" % (result.n_folds, simulate.MIN_FOLDS))
    if result.n_seeds < simulate.MIN_SEEDS:
        problems.append("种子数 %d 少于 %d" % (result.n_seeds,
                                             simulate.MIN_SEEDS))
    expected = (result.n_folds * result.n_seeds
                * len(result.model_families) * len(result.feature_groups))
    if len(result.repeats) != expected:
        problems.append("重复次数 %d 与预期 %d 不一致"
                        % (len(result.repeats), expected))
    # 每条重复的折内训练集与测试集都必须非空。
    empty = [r for r in result.repeats if r.n_train <= 0 or r.n_test <= 0]
    if empty:
        problems.append("存在训练集或测试集为空的重复：%d 条" % len(empty))

    ok = not problems
    return judge_binary(
        "cross_validated_repeated_design", "L2", ok,
        "；".join(problems),
        detail={"n_folds": result.n_folds, "n_seeds": result.n_seeds,
                "n_model_families": len(result.model_families),
                "n_feature_groups": len(result.feature_groups),
                "n_repeats": len(result.repeats),
                "expected_repeats": expected,
                "problems": problems})


def judge_effect_and_significance_reported(result) -> dict:
    """效应量与显著性检验同时报告（登记册第二条）。

    每个单元都要同时有效应量、t 统计量与 p 值。缺一个都不算「同时
    报告」—— 只报效应量无法判断是否只是噪声，只报显著性无法判断
    效应是否值得在意。
    """
    problems: list[str] = []
    for cell in result.cells:
        if not math.isfinite(cell.effect_size):
            problems.append("单元 %s/%s 的效应量非有限值"
                            % (cell.model_family, cell.feature_group))
        if not (0.0 <= cell.p_value <= 1.0):
            problems.append("单元 %s/%s 的 p 值越界"
                            % (cell.model_family, cell.feature_group))
        if cell.n_pairs < simulate.MIN_FOLDS * simulate.MIN_SEEDS:
            problems.append("单元 %s/%s 的配对样本数 %d 少于 %d"
                            % (cell.model_family, cell.feature_group,
                               cell.n_pairs,
                               simulate.MIN_FOLDS * simulate.MIN_SEEDS))
    ok = not problems
    return judge_binary(
        "effect_size_and_significance_reported", "L2", ok,
        "；".join(problems[:10]),
        detail={"n_cells": len(result.cells),
                "alpha": simulate.ALPHA,
                "n_significant": sum(1 for c in result.cells if c.significant),
                "problems": problems[:20]})


def judge_dataset_version_bound(result, dataset_digest: str) -> dict:
    """数据版本与结果绑定（登记册第三条）。

    结果里绑定的数据版本哈希必须等于当前数据集文件的哈希。数据换了
    而结论没跟着换，是这条要拦的事。
    """
    ok = bool(result.dataset_digest) and result.dataset_digest == dataset_digest
    return judge_binary(
        "dataset_version_bound_to_result", "L1", ok,
        "结果绑定的数据版本与当前数据集不一致",
        detail={"bound_digest": result.dataset_digest,
                "current_digest": dataset_digest,
                "dataset_path": result.dataset_path})


def judge_no_leakage(result, labels: list[int], seed: int) -> dict:
    """划分无泄漏（登记册第四条）。"""
    report = simulate.check_split_no_leakage(
        labels, result.n_folds, result.n_seeds, seed, result.split_strategy)
    ok = bool(report["ok"])
    return judge_binary(
        "split_no_leakage", "L1", ok,
        "；".join(report["problems"][:10]),
        detail={"n_samples": report["n_samples"],
                "n_folds": report["n_folds"],
                "n_seeds": report["n_seeds"],
                "split_strategy": result.split_strategy,
                "problems": report["problems"][:20]})


def judge_cell_means_recomputation(result) -> dict:
    """各单元消融差值均值与独立复算一致。

    `run_ablation` 按单元累加差值，`recompute_cell_means` 从逐次重复
    重新分组求均值。两处独立实现应当给出一致的数 —— 不一致说明分组
    逻辑分叉了，那些数就都不可信。

    实测量是「一致度」= 1 − 最大相对偏差，期望 1。
    """
    recomputed = simulate.recompute_cell_means(result)
    deviations: list[float] = []
    for cell in result.cells:
        key = "%s|%s" % (cell.model_family, cell.feature_group)
        a = float(cell.mean_delta)
        b = float(recomputed.get(key, 0.0))
        if abs(a) < 1e-12 and abs(b) < 1e-12:
            continue
        deviations.append(abs(a - b) / max(abs(a), 1e-12))
    max_dev = max(deviations) if deviations else 0.0
    agreement = 1.0 - min(1.0, max_dev)
    return judge_ratio(
        "cell_means_recomputation_agreement", "L2", agreement, 1.0,
        relative=CONSISTENCY_RELATIVE, abs_floor=CONSISTENCY_ABS_FLOOR,
        reason_text=("单元均值与独立复算不一致，最大相对偏差 %.6g" % max_dev),
        extra_actual={"max_relative_deviation": max_dev,
                      "n_cells_checked": len(result.cells)})


def judge_significance_conclusion_stable(result) -> dict:
    """显著性结论与 p 值一致。

    `significant` 标记必须与 p 值和显著性水平一致。两者由不同的代码
    路径得出（一个由 p 值算出，一个单独置位），不一致就是有人只改
    了一边。
    """
    problems: list[str] = []
    for cell in result.cells:
        expected = cell.p_value < simulate.ALPHA
        if bool(cell.significant) != bool(expected):
            problems.append("单元 %s/%s 的显著性标记与 p 值 %g 不一致"
                            % (cell.model_family, cell.feature_group,
                               cell.p_value))
    ok = not problems
    return judge_binary(
        "significance_conclusion_consistent", "L2", ok,
        "；".join(problems[:10]),
        detail={"alpha": simulate.ALPHA,
                "n_cells": len(result.cells),
                "problems": problems[:20]})


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同种子两次运行的消融结果摘要必须完全相同（L1 逐位一致）。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同种子两次运行的消融结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
