# -*- coding: utf-8 -*-
"""可微分数值场求解与粒子输运的校验判据。

照 12 号登记册 tool_taichi_numerics 的三条规则落地：

1. 观测收敛阶与理论阶一致；
2. 数值解与解析解偏差在容差内；
3. 同参数与种子两次运行的场与粒子轨迹逐位一致。

## 第 1 条量的不是「阶数本身」而是比值

阶数是无量纲比值，说它「一致」只能落在 1 附近。抽成
「观测阶 / 理论阶」后，阶段 7 的独立复核链路才能拿两轮运行的同一
测量点做比对。

## 第 2 条用的也是比率

解析解偏差是有量纲的（J/m³ 之类），换个问题就换了单位。量的是
全场最大绝对误差除以解析解场幅，无量纲且跨运行可比。

## 第 3 条是布尔结论

逐位一致要么成立要么不成立。
"""
from __future__ import annotations

from toolpacks._common import judge_binary, judge_ratio

# 观测阶与理论阶之比的一致度容差。网格族只有四档时，末两档的阶数
# 估计本身就有几个百分点的抖动，15% 留足余量又能抓住「阶数掉到
# 一半」这类实质缺陷。
ORDER_RELATIVE = 0.15
ORDER_ABS_FLOOR = 0.05

# 解析解对照：全场最大误差 / 场幅 的登记阈值。
ANALYTIC_ERROR_THRESHOLD = 5e-2

# 粒子稳态位置方差与理论值之比的登记区间。
#
# 经验方差是随机量，粒子数有限时会偏离理论值。4000 粒子、80 秒
# 平衡时间下实测比值约 1.00，登记区间取 [0.9, 1.1] 既能容纳统计
# 涨落，又能抓住「噪声尺度错了」「没有真正达到平衡」这类缺陷。
VARIANCE_RATIO_LOWER = 0.9
VARIANCE_RATIO_UPPER = 1.1


def judge_observed_order_matches_theory(rows: list[dict], theoretical: float
                                        ) -> dict:
    """观测收敛阶与理论阶一致。

    取网格族末两档的观测阶（最细的那一档是收敛阶估计里最可信的）。
    """
    if len(rows) < 2:
        return judge_binary("observed_order_matches_theory", "L2", False,
                            "网格族不足以估计收敛阶",
                            detail={"n_rows": len(rows)})
    observed = float(rows[-1].get("order_observed") or 0.0)
    ratio = observed / theoretical if theoretical > 0 else 0.0
    return judge_ratio(
        "observed_order_matches_theory", "L2", ratio, 1.0,
        relative=ORDER_RELATIVE, abs_floor=ORDER_ABS_FLOOR,
        reason_text=("观测收敛阶与理论阶不一致：观测 %.4g，理论 %d"
                     % (observed, theoretical)),
        extra_actual={"observed_order": observed,
                      "theoretical_order": theoretical,
                      "grid_points": rows[-1].get("grid_points"),
                      "n_rows": len(rows)})


def judge_analytic_solution_agreement(result) -> dict:
    """数值解与解析解偏差在容差内。

    用全场最大绝对误差除以解析解场幅，得到无量纲的相对误差。
    """
    peak = float(result.exact_peak)
    if peak <= 0:
        return judge_binary("analytic_solution_agreement", "L2", False,
                            "解析解场幅为零，无法归一化误差",
                            detail={"grid_points": result.grid_points})
    measured = float(result.relative_error)
    ok = measured <= ANALYTIC_ERROR_THRESHOLD
    return judge_ratio(
        "analytic_solution_agreement", "L2", measured, 0.0,
        relative=0.0, abs_floor=ANALYTIC_ERROR_THRESHOLD, mode="upper",
        reason_text=("数值解与解析解的相对偏差 %.4g 超过登记阈值 %.4g"
                     % (measured, ANALYTIC_ERROR_THRESHOLD)),
        extra_actual={"max_error": result.max_error,
                      "exact_peak": peak,
                      "threshold": ANALYTIC_ERROR_THRESHOLD,
                      "grid_points": result.grid_points})


def judge_particle_stationarity(measured: float, theory: float,
                                 tolerance: float = 0.05) -> dict:
    """粒子稳态位置方差与理论值一致。

    量的是经验方差与理论方差之比，落在登记区间内即通过。
    """
    if theory <= 0:
        return judge_binary("particle_stationarity", "L2", False,
                            "理论方差非正，无法比较",
                            detail={"theory": theory})
    ratio = float(measured) / float(theory)
    ok = (VARIANCE_RATIO_LOWER - tolerance) <= ratio <= \
        (VARIANCE_RATIO_UPPER + tolerance)
    return judge_ratio(
        "particle_stationarity", "L2", ratio, 1.0,
        relative=tolerance, abs_floor=tolerance,
        reason_text=("粒子稳态位置方差与理论值之比 %.6f 超出登记区间 "
                     "[%.3f, %.3f]" % (ratio, VARIANCE_RATIO_LOWER,
                                      VARIANCE_RATIO_UPPER)),
        extra_actual={"variance_measured": measured,
                      "variance_theory": theory,
                      "interval": [VARIANCE_RATIO_LOWER,
                                   VARIANCE_RATIO_UPPER]})


def judge_reproducible_run(first_digest: str, second_digest: str) -> dict:
    """同参数与种子两次运行的场与粒子轨迹逐位一致。"""
    ok = first_digest == second_digest
    return judge_binary(
        "reproducible_run", "L1", ok,
        "同参数与种子下两次运行结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
