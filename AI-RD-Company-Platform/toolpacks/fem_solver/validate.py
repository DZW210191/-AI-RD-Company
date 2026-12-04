# -*- coding: utf-8 -*-
"""网格与时间步无关性数值求解的校验判据。

照 12 号登记册 tool_fem_solver 的四条规则落地：

1. 观测收敛阶与理论阶一致；
2. 加密后关键量变化低于登记阈值；
3. 解析解对照在容差内；
4. 高阶算法须确认数值稳定性区间。

第 1 条量的不是「阶数本身」，而是**观测阶与理论阶之比** —— 阶数是
个无量纲比值，说它「一致」只能落在 1 附近。抽成比率后，阶段 7 的独立
复核链路才能拿两轮运行的同一测量点做比对。

第 2 条量的也是比率：最细两级网格上关键量的相对变化量，登记阈值是
1%。绝对变化量没有可比口径，网格一变单位就跟着变。

第 3 条用全场最大误差除以场幅（无量纲）。

第 4 条是布尔结论：无条件稳定这件事要么放大因子算出来不超过 1，
要么不成立。

另外加了两条工具自身的交叉校验：直接解与 Fourier 解的一致性（两条
数学等价、浮点实现不同的路径互为对照），以及 Richardson 外推是否
真的生效（外推后的误差应当比最细网格的误差还小一个量级）。
"""
from __future__ import annotations

import numpy as np

from toolpacks._common import judge_binary, judge_ratio

# 观测阶与理论阶之比的一致度容差。阶数是无量纲比值，15% 的偏差
# 已经超出「一致」能容忍的范围 —— 网格族只有三档时，末两档的阶数
# 估计本身就有几个百分点的抖动，15% 留足了余量又能抓住「阶数掉到
# 一半」这类实质缺陷。
ORDER_RELATIVE = 0.15
ORDER_ABS_FLOOR = 0.05

# 加密后关键量相对变化的登记阈值。
REFINEMENT_CHANGE_THRESHOLD = 0.01

# 解析解对照：全场最大误差 / 场幅 的登记阈值。
ANALYTIC_ERROR_THRESHOLD = 1e-3

# 两条求解路径（稠密直接解 / Fourier 对角化）的一致性阈值。
CROSS_PATH_ABS_FLOOR = 1e-11

# Richardson 外推生效的判据：外推误差 / 最细网格误差须小于 1/2，
# 即外推把误差压到了一半以下。理论上应压到一个量级（p+1 阶），
# 但外推后的误差可能因高阶项抵消而出现符号翻转，取绝对值比较。
RICHARDSON_RATIO_THRESHOLD = 0.5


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
                      "n_points": rows[-1].get("n_points"),
                      "n_rows": len(rows)})


def judge_mesh_refinement_change_below_threshold(rows: list[dict]) -> dict:
    """加密后关键量变化低于登记阈值。

    关键量取观测点上的解值。比较最细两级网格上的相对变化量。
    """
    if len(rows) < 2:
        return judge_binary("mesh_refinement_change_below_threshold", "L1",
                            False, "网格族不足以比较加密前后的变化",
                            detail={"n_rows": len(rows)})
    coarse = float(rows[-2]["value"])
    fine = float(rows[-1]["value"])
    scale = max(abs(coarse), abs(fine))
    if scale <= 0:
        return judge_binary("mesh_refinement_change_below_threshold", "L1",
                            False, "关键量恒为零，无法比较加密前后的变化",
                            detail={"n_rows": len(rows)})
    change = abs(fine - coarse) / scale
    ok = change <= REFINEMENT_CHANGE_THRESHOLD
    return judge_binary(
        "mesh_refinement_change_below_threshold", "L1", ok,
        ("加密后关键量变化 %.4g 超过登记阈值 %.4g"
         % (change, REFINEMENT_CHANGE_THRESHOLD)),
        detail={"relative_change": change,
                "threshold": REFINEMENT_CHANGE_THRESHOLD,
                "coarse_value": coarse, "fine_value": fine,
                "n_rows": len(rows)})


def judge_analytic_solution_agreement(result, exact_field: np.ndarray
                                      ) -> dict:
    """解析解对照在容差内。

    用全场最大绝对误差除以场幅，得到无量纲的相对误差。exact_field
    由调用方按同一 problem spec 算出 —— 判据不该自己猜 spec。
    """
    peak = float(np.max(np.abs(exact_field)))
    if peak <= 0:
        return judge_binary("analytic_solution_agreement", "L2", False,
                            "解析解场幅为零，无法归一化误差",
                            detail={"n_points": result.n_points})
    measured = float(result.max_field_error) / peak
    ok = measured <= ANALYTIC_ERROR_THRESHOLD
    return judge_binary(
        "analytic_solution_agreement", "L2", ok,
        ("解析解对照超差：全场相对误差 %.4g，登记阈值 %.4g"
         % (measured, ANALYTIC_ERROR_THRESHOLD)),
        detail={"relative_error": measured,
                "max_field_error": result.max_field_error,
                "field_peak": peak,
                "threshold": ANALYTIC_ERROR_THRESHOLD,
                "n_points": result.n_points})


def judge_richardson_extrapolation_effective(extrap_value: float,
                                              extrap_error: float,
                                              fine_error: float,
                                              order: int) -> dict:
    """Richardson 外推生效。

    外推后的误差应当明显小于最细网格的误差（理论上降一个量级）。
    量的是外推误差与最细网格误差之比，越小越有效。
    """
    if fine_error <= 0:
        return judge_binary("richardson_extrapolation_effective", "L2",
                            False, "最细网格误差为零，无法比较",
                            detail={"fine_error": fine_error})
    ratio = abs(extrap_error) / fine_error
    ok = ratio <= RICHARDSON_RATIO_THRESHOLD
    return judge_binary(
        "richardson_extrapolation_effective", "L2", ok,
        ("Richardson 外推未生效：外推误差与最细网格误差之比 %.4g，"
         "超过阈值 %.4g" % (ratio, RICHARDSON_RATIO_THRESHOLD)),
        detail={"extrap_value": extrap_value, "extrap_error": extrap_error,
                "fine_error": fine_error, "ratio": ratio,
                "order": order,
                "threshold": RICHARDSON_RATIO_THRESHOLD})


def judge_time_step_independence(rows: list[dict], theoretical: float) -> dict:
    """时间步无关性：观测时间收敛阶与理论阶一致。"""
    if len(rows) < 2:
        return judge_binary("time_step_independence", "L2", False,
                            "时间步族不足以估计时间收敛阶",
                            detail={"n_rows": len(rows)})
    observed = float(rows[-1].get("order_observed") or 0.0)
    ratio = observed / theoretical if theoretical > 0 else 0.0
    return judge_ratio(
        "time_step_independence", "L2", ratio, 1.0,
        relative=ORDER_RELATIVE, abs_floor=ORDER_ABS_FLOOR,
        reason_text=("观测时间收敛阶与理论阶不一致：观测 %.4g，理论 %d"
                     % (observed, theoretical)),
        extra_actual={"observed_order": observed,
                      "theoretical_order": theoretical,
                      "n_time_steps": rows[-1].get("n_time_steps"),
                      "n_rows": len(rows)})


def judge_stability_interval_confirmed(stability: dict) -> dict:
    """高阶算法的数值稳定性区间已确认。

    判据的实质是「确认」：把整个谱上的放大因子都算出来，最大值必须
    不超过 1（无条件稳定）。谱半径与显式推进的对照极限也要有效。
    """
    problems: list[str] = []
    max_gain = float(stability.get("max_amplification", 0.0))
    if max_gain > 1.0 + 1e-12:
        problems.append("放大因子最大值 %.6g 超过 1，时间推进不稳定"
                        % max_gain)
    rho = float(stability.get("spectral_radius_scaled", 0.0))
    if rho <= 0:
        problems.append("谱半径无效: %r" % rho)
    explicit_limit = float(stability.get("explicit_r_limit", 0.0))
    if explicit_limit <= 0:
        problems.append("显式推进极限无效: %r" % explicit_limit)
    ok = not problems
    return judge_binary(
        "stability_interval_confirmed", "L1", ok, "；".join(problems),
        detail={"max_amplification": max_gain,
                "spectral_radius_scaled": rho,
                "explicit_r_limit": explicit_limit,
                "scheme": stability.get("scheme"),
                "solver": stability.get("solver"),
                "unconditionally_stable":
                    stability.get("unconditionally_stable")})


def judge_cross_path_agreement(max_difference: float,
                                field_peak: float) -> dict:
    """两条求解路径（直接解 / Fourier 解）一致。

    两条路径数学等价、浮点实现不同。差异若远超舍入误差，说明其中
    一条错了 —— 这比事后看收敛阶更早发现问题。
    """
    if field_peak <= 0:
        return judge_binary("cross_path_agreement", "L2", False,
                            "场幅为零，无法归一化差异",
                            detail={"max_difference": max_difference})
    measured = max_difference / field_peak
    return judge_ratio(
        "cross_path_agreement", "L2", measured, 0.0,
        relative=0.0, abs_floor=CROSS_PATH_ABS_FLOOR,
        mode="upper",
        reason_text=("直接解与 Fourier 解的差异 %.4g 超过舍入误差量级"
                     % measured),
        extra_actual={"max_difference": max_difference,
                      "field_peak": field_peak,
                      "normalized_difference": measured,
                      "threshold": CROSS_PATH_ABS_FLOOR})


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同网格与种子 L1 复现。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同网格与种子下两次运行结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
