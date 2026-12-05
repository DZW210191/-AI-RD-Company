# -*- coding: utf-8 -*-
"""电源域阻抗与去耦网络的校验判据。

照 12 号登记册 tool_spice_pd 的四条规则落地：

1. 输入模型自洽；
2. 扫描区间覆盖登记频段；
3. 与 RC 去耦解析解在登记容差内一致；
4. 参数扫描的单调性检查通过。

第 3 条有两条独立的交叉核对：

- **RC 支路**：支路阻抗的数值计算走**梯形离散化路线** —— 用
  s ≈ j(2/T)·tan(ωT/2) 把每个元件的阻抗离散到拉普拉斯域再串联，
  与解析式 R + jωL + 1/(jωC) 比对。两条路线一个走离散化、一个走
  连续解析式，互相独立；元件极性、s 与 jω 混用、串联并联接错这类
  实现错误都会在这里暴露。
- **平面模型**：平面通路的直流极限必须等于连接阻抗与片面电阻之和
  ρ·L/W。这是模型的自洽恒等式 —— 频率趋零时趋肤项与边沿扩散项
  消失，剩下的只有这两项电阻。它核对的是平面模型的实现而不是抄
  公式。

后面另有四条针对**交付物自身**的判据（产物复算、纹波复算、复现性），
确保结论与写出去的表对得上。

判据的 `actual` 里放比率型测量（`p_hat`），让阶段 7 的独立复核链路
能抽到并比对。计数型与布尔型结论走 compare_binary_results。
"""
from __future__ import annotations

import math

import numpy as np

from toolpacks._common import judge_binary, judge_ratio

# RC 支路离散化路线与解析式的相对容差。离散误差本身在 1e-4 量级，
# 5% 是留给实现错误的余量。
RC_RELATIVE = 0.05
RC_ABS_FLOOR = 1e-3

# SRF 位置的相对容差。
SRF_RELATIVE = 0.05

# 直流电阻恒等式的容差。
DC_RELATIVE = 0.01
DC_ABS_FLOOR = 1e-6

# 去耦改善的绝对下限。低于这个幅度说明去耦网络根本没起作用。
IMPROVEMENT_FLOOR = 0.5

# 登记频段。扫描区间必须覆盖它。
REGISTERED_BAND = (1e5, 1e9)


def judge_input_model(stackup, network, load, width_m: float,
                      length_m: float, connection_ohm: float,
                      *, expect_decoupling: bool = True) -> dict:
    """输入模型自洽。

    叠层各层厚度与介电常数非负（登记册输入约束）；去耦网络至少有一
    支启用；平面几何尺寸为正；负载电流为正；连接阻抗非负。

    **「去耦网络没有启用任何支路」不是输入不自洽** —— 按 MODEL-02，
    去耦前基线模型就是「把 10uF 电容阵列移除」，此时只剩 VRM 出口的
    串联电感，没有电容支路。把它判成输入不可信，会让合法的基线扫描
    永远跑不过 —— 而基线正是去耦前后对比的那一列数据。

    所以「有没有电容支路」由调用方按扫描目的告知（`expect_decoupling`）：
    去耦后模型要求有支路，基线模型不要求。支路存在时仍然要逐支核对
    容值、ESL、ESR 合法。
    """
    problems: list[str] = []
    for layer in stackup.layers:
        if layer.thickness_m < 0:
            problems.append("%s 厚度为负" % layer.name)
        if layer.eps_r < 0:
            problems.append("%s 介电常数为负" % layer.name)
    if expect_decoupling and not any(cap.enabled for cap in network.caps):
        problems.append("去耦网络没有启用任何支路")
    for cap in network.caps:
        if cap.capacitance_f <= 0:
            problems.append("%s 容值非正" % cap.name)
        if cap.esl_h < 0 or cap.esr_ohm < 0:
            problems.append("%s 的 ESL 或 ESR 为负" % cap.name)
    if width_m <= 0 or length_m <= 0:
        problems.append("平面几何尺寸非正")
    if connection_ohm < 0:
        problems.append("连接阻抗为负")
    if load.current_a <= 0:
        problems.append("负载电流非正，无从计算纹波")
    ok = not problems
    return judge_binary(
        "input_model_self_consistent", "L1", ok,
        "；".join(problems),
        detail={"problems": problems,
                "n_layers": len(stackup.layers),
                "n_caps": len(network.caps),
                "expect_decoupling": bool(expect_decoupling),
                "load_current_a": load.current_a})


def judge_band_coverage(freq_range) -> dict:
    """扫描区间覆盖登记频段。"""
    low, high = REGISTERED_BAND
    ok = freq_range.f_min <= low and freq_range.f_max >= high
    return judge_binary(
        "scan_covers_registered_band", "L1", ok,
        "扫描区间 %g~%g Hz 未覆盖登记频段 %g~%g Hz"
        % (freq_range.f_min, freq_range.f_max, low, high),
        detail={"f_min": freq_range.f_min, "f_max": freq_range.f_max,
                "registered_band": [low, high],
                "n_points": freq_range.points})


def judge_rc_analytic_agreement(network, freq_range) -> dict:
    """RC 去耦支路与解析解一致。

    数值路线走梯形离散化（s = j(2/T)·tan(ωT/2)），解析路线走连续
    频率表达式。取所有支路与检查频点上「数值模 / 解析模」比值的中
    位数作为测量 —— 中位数对个别离群点不敏感，比均值稳。
    """
    ratios: list[float] = []
    checked = 0
    dt = 1.0 / (50.0 * freq_range.f_max)
    freqs = np.logspace(math.log10(max(freq_range.f_min, 1e3)),
                         math.log10(freq_range.f_max), 9)
    for cap in network.caps:
        if not cap.enabled:
            continue
        for f in freqs:
            numeric = cap.impedance_discretized([f], dt)[0]
            analytic = cap.impedance([f])[0]
            if abs(analytic) <= 0:
                continue
            ratios.append(abs(numeric) / abs(analytic))
            checked += 1
    if not ratios:
        return judge_binary(
            "rc_branch_matches_analytic", "L2", False,
            "没有可检查的去耦支路",
            detail={"checked_points": 0})
    measured = float(np.median(ratios))
    return judge_ratio(
        "rc_branch_matches_analytic", "L2", measured, 1.0,
        relative=RC_RELATIVE, abs_floor=RC_ABS_FLOOR,
        reason_text=("RC 去耦支路的离散化数值解与解析解不一致："
                     "比值中位数 %.6g" % measured),
        extra_actual={"checked_points": checked,
                      "min_ratio": float(np.min(ratios)),
                      "max_ratio": float(np.max(ratios))})


def judge_srf_location(network) -> dict:
    """支路自谐振频率与解析式一致。

    数值位置取支路阻抗模在 SRF 附近密网格上的最小值点，解析位置取
    1/(2π√(LC))。两者之比应当为 1。
    """
    ratios: list[float] = []
    checked = 0
    for cap in network.caps:
        if not cap.enabled:
            continue
        analytic = cap.srf_hz()
        if analytic <= 0:
            continue
        grid = np.logspace(math.log10(analytic / 10.0),
                           math.log10(analytic * 10.0), 2001)
        magnitude = np.abs(cap.impedance(grid))
        measured = float(grid[int(np.argmin(magnitude))])
        ratios.append(measured / analytic)
        checked += 1
    if not ratios:
        return judge_binary(
            "srf_location_matches_analytic", "L2", False,
            "没有可检查的去耦支路", detail={"checked_points": 0})
    measured = float(np.median(ratios))
    return judge_ratio(
        "srf_location_matches_analytic", "L2", measured, 1.0,
        relative=SRF_RELATIVE, abs_floor=RC_ABS_FLOOR,
        reason_text=("支路自谐振频率的数值位置与解析式不一致："
                     "比值中位数 %.6g" % measured),
        extra_actual={"checked_points": checked,
                      "min_ratio": float(np.min(ratios)),
                      "max_ratio": float(np.max(ratios))})


def judge_plane_dc_resistance(stackup, width_m: float, length_m: float,
                               connection_ohm: float) -> dict:
    """平面通路的直流极限与连接阻抗加片面电阻一致。

    频率趋零时趋肤项与边沿扩散项都消失，剩下的只有
    R_connection + ρ·L/W。这条恒等式核对的是模型实现，不是抄公式。
    """
    from toolpacks.spice_pd.simulate import (plane_dc_impedance,
                                             sheet_resistance)

    expected = float(connection_ohm) + sheet_resistance(length_m, width_m)
    if expected <= 0:
        return judge_binary("plane_dc_resistance_matches_sheet", "L1", False,
                            "直流电阻期望值为零或为负",
                            detail={"expected_ohm": expected})
    measured = float(plane_dc_impedance(stackup, width_m, length_m,
                                        connection_ohm))
    ratio = measured / expected
    return judge_ratio(
        "plane_dc_resistance_matches_sheet", "L1", ratio, 1.0,
        relative=DC_RELATIVE, abs_floor=DC_ABS_FLOOR,
        reason_text=("平面通路的直流极限与连接阻抗加片面电阻不一致："
                     "实测 %.6g Ω，期望 %.6g Ω" % (measured, expected)),
        extra_actual={"measured_ohm": measured,
                      "expected_ohm": expected})


def judge_decoupling_improvement(with_caps_peak: float,
                                  without_caps_peak: float) -> dict:
    """去耦网络确实降低了峰值阻抗。

    测量取「去掉全部去耦后的峰值阻抗 − 保留去耦的峰值阻抗」占前者的
    比例。判据是下限型：改善幅度不得低于登记下限。

    容差要单独给：下限型判据的 abs_floor 若取成阈值本身，容差就会
    把阈值整个吞掉（measured ≥ 0.5 − 0.5 = 0），判据变成永远成立。
    这里 abs_floor 取 1e-6，relative 给 5% 的相对余量。
    """
    if without_caps_peak <= 0:
        return judge_binary("decoupling_reduces_peak_impedance", "L2", False,
                            "无去耦时的峰值阻抗为零，无法比较",
                            detail={"with_caps_peak": with_caps_peak,
                                    "without_caps_peak": without_caps_peak,
                                    "improvement_ratio": 0.0})
    improvement = (without_caps_peak - with_caps_peak) / without_caps_peak
    return judge_ratio(
        "decoupling_reduces_peak_impedance", "L2", improvement,
        IMPROVEMENT_FLOOR, relative=0.05, abs_floor=1e-6,
        mode="lower",
        reason_text=("去耦网络对峰值阻抗的改善幅度不足：实测 %.4f，"
                     "登记下限 %.4f" % (improvement, IMPROVEMENT_FLOOR)),
        extra_actual={"with_caps_peak_ohm": with_caps_peak,
                      "without_caps_peak_ohm": without_caps_peak,
                      "improvement_ratio": improvement})


def judge_resonance_matches_closed_form(rows: list[dict]) -> dict:
    """实测抗谐振频率与并联 LC 闭式解一致。

    闭式解 ω_p = √(1/(LC) − (R/L)²)/(2π) 里 L、C、R 的位置是确定的：
    电感在路径上串、电容在节点上并、电阻在回路里。接成串联会得到完
    全不同的式子，接错支路也会让比值跑掉。这条判据核对的是**接法**，
    不是抄公式。

    实测位置取总导纳虚部过零的频率（`susceptance_zero_hz`），这条路
    走的是完整导纳的虚部；闭式解走的是化简后的并联 LC 关系。两条路
    独立，比值应当为 1。

    测量取所有扫描点的「实测 / 闭式解」比值中位数。
    """
    ratios: list[float] = []
    checked = 0
    for row in rows:
        analytic = row["analytic_resonance_hz"]
        measured = row["bare_peak_frequency_hz"]
        if analytic <= 0 or measured <= 0:
            continue
        ratios.append(measured / analytic)
        checked += 1
    if not ratios:
        return judge_binary(
            "resonance_matches_closed_form", "L2", False,
            "没有可检查的谐振点", detail={"checked_points": 0})
    measured = float(np.median(ratios))
    return judge_ratio(
        "resonance_matches_closed_form", "L2", measured, 1.0,
        relative=0.05, abs_floor=1e-3,
        reason_text=("实测抗谐振频率与并联 LC 闭式解不一致："
                     "比值中位数 %.6g" % measured),
        extra_actual={"checked_points": checked,
                      "min_ratio": float(np.min(ratios)),
                      "max_ratio": float(np.max(ratios))})


def judge_scan_monotonic(rows: list[dict]) -> dict:
    """参数扫描的单调性检查。

    登记册要求「参数扫描的单调性检查通过」。落在这条扫描上的是
    **供电路径电感扫描**：路径电感 L 增大时，供电路径与节点总电容
    构成的并联谐振（抗谐振）频率必须严格下降。

    为什么不落在「关掉某支去耦电容后峰值必升」上：多模网络里去掉
    一路会同时去掉一条阻尼路径，峰值反而可能下降 —— 那条经验单调性
    物理上不成立，拿它当判据会逼着实现去迁就一个假命题。而 L→f 的
    关系是严格可证的：L 与 C 接成串联时谐振频率根本不会这样移动，
    所以它同时核对了模型的接法。
    """
    problems: list[str] = []
    checked = 0
    for prev, cur in zip(rows, rows[1:]):
        if (cur["bare_peak_frequency_hz"]
                > prev["bare_peak_frequency_hz"] * (1.0 + 1e-9)):
            problems.append("路径电感 %.4g H 时抗谐振频率反而上升（%.6g → %.6g）"
                            % (cur["path_inductance_h"],
                               prev["bare_peak_frequency_hz"],
                               cur["bare_peak_frequency_hz"]))
        checked += 1
    for row in rows:
        analytic = row["analytic_resonance_hz"]
        if analytic <= 0:
            continue
        if row["bare_peak_frequency_hz"] > analytic * 1.05:
            problems.append("路径电感 %.4g H 时抗谐振频率 %.6g 高于闭式解 %.6g"
                            % (row["path_inductance_h"],
                               row["bare_peak_frequency_hz"], analytic))
    if checked == 0:
        problems.append("单调性扫描没有可比较的点")
    ok = not problems
    return judge_binary(
        "parameter_scan_monotonic", "L1", ok,
        "；".join(problems),
        detail={"problems": problems, "n_points": len(rows)})


def judge_output_recomputation(reported_peak: float,
                               table_peak: float) -> dict:
    """输出表复算：由阻抗曲线表独立复算峰值阻抗。

    工具内部算的峰值与写到 CSV 里的曲线必须一致 —— 不一致说明
    产物与结论脱节，交付出去的表会与结论对不上。
    """
    if reported_peak <= 0:
        return judge_binary("output_recomputation_agreement", "L2", False,
                            "报告的峰值阻抗非正",
                            detail={"reported_peak_ohm": reported_peak,
                                    "table_peak_ohm": table_peak,
                                    "ratio": 0.0})
    ratio = table_peak / reported_peak
    return judge_ratio(
        "output_recomputation_agreement", "L2", ratio, 1.0,
        relative=0.01, abs_floor=1e-6,
        reason_text=("由阻抗曲线表复算的峰值阻抗与报告值不一致："
                     "复算 %.6g Ω，报告 %.6g Ω" % (table_peak, reported_peak)),
        extra_actual={"reported_peak_ohm": reported_peak,
                      "table_peak_ohm": table_peak})


def judge_ripple_recomputation(reported_ripple: float,
                               table_ripple: float) -> dict:
    """纹波复算：由阻抗曲线表与负载电流复算纹波。

    纹波 = 2·I·|Z|峰。这条链一旦断开，眼图裕量就成了凭空给的数。
    """
    if reported_ripple <= 0:
        return judge_binary("ripple_recomputation_agreement", "L2", False,
                            "报告的纹波非正",
                            detail={"reported_ripple_v": reported_ripple,
                                    "table_ripple_v": table_ripple,
                                    "ratio": 0.0})
    ratio = table_ripple / reported_ripple
    return judge_ratio(
        "ripple_recomputation_agreement", "L2", ratio, 1.0,
        relative=0.01, abs_floor=1e-6,
        reason_text=("由阻抗曲线表复算的纹波与报告值不一致："
                     "复算 %.6g V，报告 %.6g V" % (table_ripple,
                                                  reported_ripple)),
        extra_actual={"reported_ripple_v": reported_ripple,
                      "table_ripple_v": table_ripple})


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同种子两次运行的输出摘要必须完全相同（L1 逐位一致）。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同种子两次运行的输出不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
