# -*- coding: utf-8 -*-
"""定点前端的校验判据。

照 12 号登记册 tool_fixed_point_frontend 的三条校验规则落地：

1. 各级误差贡献之和与总误差闭合；
2. 与理论 ENBW 及量化噪声功率公式在登记容差内一致；
3. 定点模型与目标位宽一致。

第 1 条是自洽性判据 —— 不是「与某个数一致」，而是「分解出来的和等于
总量」。这一条不是恒真的：各级贡献是各自实测方差按后续增益折算，
总量是末级输出与理想输出的实测差，两者独立算出。

第 2 条里的量化噪声功率是解析式，与实测方差之比应当为 1。ENBW 是
数值积分值与解析值之比，应当为 1。

判据的 `actual` 里放比率型测量（`p_hat`），让阶段 7 的独立复核链路
能抽到并比对 —— 这是阶段 7 结论第 2 条的延续：计数型不参与比对。
"""
from __future__ import annotations

import math

from toolpacks._common import judge_binary, judge_ratio

# 误差闭合的相对容差。分解应当闭合到数值精度级别。
CLOSURE_RELATIVE = 0.05
# 闭合的绝对下限，防止总量本身极小时相对容差塌成 0。
CLOSURE_ABS_FLOOR = 1e-6


def judge_closure(result) -> dict:
    """各级误差贡献之和与总误差闭合。"""
    total = result.total_error_power
    if total <= 0:
        # 没有误差就没有闭合问题 —— 但要有信号可判。
        ok = result.signal_power > 0
        return judge_binary(
            "error_contribution_closure", "L2", ok,
            "总误差为零而信号功率也为零，级联没有实际工作",
            detail={"sum_stage_error": result.contribution_sum,
                    "total_error": total, "closure_ratio": 0.0})
    ratio = result.contribution_sum / total
    return judge_ratio(
        "error_contribution_closure", "L2", ratio, 1.0,
        relative=CLOSURE_RELATIVE, abs_floor=CLOSURE_ABS_FLOOR,
        reason_text=("各级误差贡献之和与总误差不闭合："
                     "各级之和 %.6g，总误差 %.6g"
                     % (result.contribution_sum, total)),
        extra_actual={"sum_stage_error": result.contribution_sum,
                      "total_error": total})


def judge_quantization_noise(result) -> dict:
    """量化噪声功率与解析式一致。

    比值取「实测方差之和 / 解析方差之和」。舍入模式的解析式是 Δ²/12，
    截断是 Δ²/4 + Δ²/12。
    """
    measured = sum(s.error_power for s in result.stages
                   if s.stage_type == "quantizer")
    analytic = sum(s.analytic_error_power for s in result.stages
                   if s.stage_type == "quantizer")
    if analytic <= 0:
        ok = measured <= 0
        return judge_binary(
            "quantization_noise_matches_formula", "L2", ok,
            "级联中没有量化级，量化噪声判据不适用",
            detail={"analytic": analytic, "measured": measured, "ratio": 0.0})
    ratio = measured / analytic
    return judge_ratio(
        "quantization_noise_matches_formula", "L2", ratio, 1.0,
        relative=0.15, abs_floor=1e-3,
        reason_text=("量化噪声功率与解析式不一致："
                     "实测 %.6g，解析 %.6g" % (measured, analytic)),
        extra_actual={"analytic_noise_power": analytic,
                      "measured_noise_power": measured})


def judge_enbw(result, analytic_enbw: float) -> dict:
    """等效噪声带宽与解析值一致。

    数值积分的 ENBW 与滤波器系数算出的解析值之比应当为 1。
    """
    if analytic_enbw <= 0:
        return judge_binary("effective_noise_bandwidth", "L2", False,
                            "等效噪声带宽的解析值为零，滤波器设计有误",
                            detail={"analytic_enbw": analytic_enbw,
                                    "measured_enbw": result.enbw,
                                    "ratio": 0.0})
    ratio = result.enbw / analytic_enbw
    return judge_ratio(
        "effective_noise_bandwidth", "L2", ratio, 1.0,
        relative=0.05, abs_floor=1e-3,
        reason_text=("等效噪声带宽与解析值不一致："
                     "数值 %.6g，解析 %.6g" % (result.enbw, analytic_enbw)),
        extra_actual={"analytic_enbw": analytic_enbw,
                      "measured_enbw": result.enbw})


def judge_bit_width_consistency(result, bit_width: int) -> dict:
    """定点模型与目标位宽一致。

    每级的位宽不得超过目标位宽 —— 超过目标位宽的实现不是目标器件的
    实现。这是离散条件，用布尔判据表达（走 compare_binary_results）。
    """
    ok = all(s.bit_width <= int(bit_width) for s in result.stages)
    return judge_binary(
        "fixed_point_width_consistency", "L1", ok,
        "存在级别位宽超过目标位宽的实现",
        detail={"target_bit_width": int(bit_width),
                "stage_bit_widths": [s.bit_width for s in result.stages]})


def judge_snr_monotonic(result) -> dict:
    """信噪比随级数递减。

    每加一级都只增加误差、不增加信号功率，因此信噪比必须单调不增。
    这是级联定义自洽性的硬约束 —— 不满足说明级联定义有问题。
    """
    snrs = [s.snr_db for s in result.stages if math.isfinite(s.snr_db)]
    ok = all(b <= a + 1e-9 for a, b in zip(snrs, snrs[1:]))
    return judge_binary(
        "snr_degrades_along_cascade", "L2", ok,
        "信噪比沿级联未单调不增",
        detail={"snr_by_stage_db": snrs})


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同种子两次运行的输出摘要必须完全相同（L1 逐位一致）。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同种子两次运行的输出不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
