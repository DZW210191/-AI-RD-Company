# -*- coding: utf-8 -*-
"""综合布局布线多工艺角扫描的校验判据。

照 12 号登记册 tool_eda_flow 的三条规则落地：

1. 综合报告与布局布线结果一致；
2. 时序违例数与报告相符；
3. 同一 PDK 版本下 L1 复现。

第 1 条核对的是**层次关系**：布局布线在综合结果之上叠加布线面积与
布线延时，所以 PNR 的面积必须不小于综合面积、时序必须不优于综合时序；
反过来，若两者相等，说明布线开销根本没被算进去 —— 实现漏了这一步。

第 2 条走**报告文本**：工具会写出一份可读的时序报告文本，判据从文
本里把违例数解析出来，与结构化结果里的违例数比对。这条独立于产生
这两个数字的代码路径 —— 文本是给人看的，报告里写着 3 个违例而结论表
里是 5 个，是交付出去就会被人发现的错。

第 3 条之外还加了帕累托前沿的自洽检查与 PDK 版本绑定 —— 登记册的
复现绑定要求「四要素绑定并额外锁定 PDK 版本」，PDK 版本不落到产物
里就没法核对。
"""
from __future__ import annotations

import re

from toolpacks._common import judge_binary, judge_ratio

# 面积与延时的一致性容差。布局布线是叠加关系，允许浮点误差，
# 不允许反向。
CONSISTENCY_RELATIVE = 1e-9
CONSISTENCY_ABS_FLOOR = 1e-9

# 违例数比对的一致度阈值。
VIOLATION_AGREEMENT_FLOOR = 0.99

# 违例数比对的相对容差。
VIOLATION_RELATIVE = 0.0
VIOLATION_ABS_FLOOR = 1e-9

# 报告文本里违例数的正则。文本由本工具生成，格式固定。
VIOLATION_PATTERN = re.compile(r"违例路径数\s*[:：]\s*(\d+)")


def judge_synthesis_pnr_consistency(rows: list[dict]) -> dict:
    """综合报告与布局布线结果一致。

    每行是一个工艺角 × 综合策略的结果，含综合面积/综合时序与 PNR
    面积/PNR 时序。要求：PNR 面积 ≥ 综合面积，PNR 时序 ≥ 综合时序
    （布线只会让两者变差），且布线开销确实为正 —— 若完全相等，说明
    布线开销没有被计入。
    """
    problems: list[str] = []
    checked = 0
    for row in rows:
        name = "%s/%s" % (row["corner"], row["strategy"])
        if row["pnr_area_um2"] < row["synth_area_um2"]:
            problems.append("%s：PNR 面积 %.6g 小于综合面积 %.6g"
                            % (name, row["pnr_area_um2"],
                               row["synth_area_um2"]))
        if row["pnr_worst_delay_ns"] < row["synth_worst_delay_ns"]:
            problems.append("%s：PNR 时序 %.6g 优于综合时序 %.6g"
                            % (name, row["pnr_worst_delay_ns"],
                               row["synth_worst_delay_ns"]))
        if row["pnr_area_um2"] == row["synth_area_um2"]:
            problems.append("%s：布线面积为零，布线开销未计入" % name)
        if row["pnr_worst_delay_ns"] == row["synth_worst_delay_ns"]:
            problems.append("%s：布线延时为零，布线延时未计入" % name)
        checked += 1
    if checked == 0:
        problems.append("没有可比较的工艺角结果")
    ok = not problems
    return judge_binary(
        "synthesis_pnr_consistency", "L1", ok, "；".join(problems),
        detail={"problems": problems, "n_points": checked})


def judge_violation_count_matches_report(rows: list[dict],
                                         report_text: str) -> dict:
    """时序违例数与报告相符。

    违例数从**报告文本**里解析出来，与结构化结果里的违例数比对。
    两条路径彼此独立：文本是给人看的，结构化结果是给下游用的。
    """
    parsed = []
    for match in VIOLATION_PATTERN.finditer(report_text or ""):
        parsed.append(int(match.group(1)))
    if not parsed:
        return judge_binary(
            "violation_count_matches_report", "L2", False,
            "时序报告里没有可解析的违例路径数",
            detail={"parsed": [], "n_rows": len(rows)})

    reported = sum(row["violation_count"] for row in rows)
    from_report = sum(parsed)
    if reported == 0 and from_report == 0:
        measured = 1.0
    else:
        measured = min(reported, from_report) / max(reported, from_report)
    return judge_ratio(
        "violation_count_matches_report", "L2", measured, 1.0,
        relative=VIOLATION_RELATIVE, abs_floor=VIOLATION_ABS_FLOOR,
        reason_text=("时序报告里的违例路径数与结构化结果不符："
                     "报告 %d，结果 %d" % (from_report, reported)),
        extra_actual={"reported_violations": reported,
                      "text_violations": from_report,
                      "parsed_values": parsed,
                      "n_rows": len(rows)})


def judge_power_report_consistency(rows: list[dict]) -> dict:
    """功耗报告与结构化结果一致。

    功耗由面积与时钟频率算出。复算一路独立的公式（动态 + 泄漏），
    与结构化结果里的功耗比对。
    """
    from toolpacks.eda_flow.simulate import (ACTIVITY_FACTOR,
                                             DYNAMIC_MW_PER_UM2_GHZ,
                                             LEAKAGE_MW_PER_UM2)

    ratios = []
    for row in rows:
        f_ghz = 1.0 / row["clock_period_ns"]
        expected = row["pnr_area_um2"] * DYNAMIC_MW_PER_UM2_GHZ * f_ghz \
            * ACTIVITY_FACTOR * row["corner_power_scale"] \
            + row["pnr_area_um2"] * LEAKAGE_MW_PER_UM2 \
            * row["corner_power_scale"]
        actual = row["total_power_mw"]
        if expected <= 0:
            continue
        ratios.append(actual / expected)
    if not ratios:
        return judge_binary("power_report_consistency", "L2", False,
                            "没有可复算的功耗结果",
                            detail={"n_rows": len(rows)})
    measured = min(ratios)
    return judge_ratio(
        "power_report_consistency", "L2", measured, 1.0,
        relative=0.01, abs_floor=1e-9,
        reason_text=("功耗报告与结构化结果不一致：复算比值最小 %.6g"
                     % measured),
        extra_actual={"n_checked": len(ratios),
                      "min_ratio": measured,
                      "max_ratio": max(ratios)})


def judge_pareto_frontier_nondominated(front: list[dict],
                                       candidates: list[dict]) -> dict:
    """帕累托前沿上的点不被任何候选配置支配。

    前沿的定义是「面积更小且最差角延时更短」的支配关系下的非受控
    集。如果前沿上还有被支配的点，说明前沿算错了 —— 那条配置其实
    被另一个配置全面压过，不该被列进前沿。
    """
    problems: list[str] = []
    for row in front:
        for other in candidates:
            if other is row:
                continue
            if (other["area_um2"] <= row["area_um2"]
                    and other["worst_delay_ns"] <= row["worst_delay_ns"]
                    and (other["area_um2"] < row["area_um2"]
                         or other["worst_delay_ns"] < row["worst_delay_ns"])):
                problems.append(
                    "前沿上的 %s 被 %s 支配（面积 %.6g / %.6g，"
                    "最差延时 %.6g / %.6g）"
                    % (row["strategy"], other["strategy"],
                       row["area_um2"], other["area_um2"],
                       row["worst_delay_ns"], other["worst_delay_ns"]))
    if not front:
        problems.append("帕累托前沿为空")
    ok = not problems
    return judge_binary(
        "pareto_frontier_nondominated", "L1", ok, "；".join(problems),
        detail={"problems": problems, "n_front": len(front),
                "n_candidates": len(candidates)})


def judge_critical_path_identified(rows: list[dict],
                                   critical: dict) -> dict:
    """关键路径识别正确。

    关键路径 = 延迟最长的那条通路。判据独立复算各行里的最大路径
    延迟，并核对给出的关键路径确实对应其中一行、且是全局最长的。
    """
    if not rows:
        return judge_binary("critical_path_identified", "L2", False,
                            "没有工艺角结果",
                            detail={"n_rows": 0})
    global_worst = max(row["pnr_worst_delay_ns"] for row in rows)
    named = critical.get("worst_delay_ns")
    if named is None:
        return judge_binary("critical_path_identified", "L2", False,
                            "未给出关键路径",
                            detail={"critical": critical})
    ratio = float(named) / global_worst if global_worst > 0 else 0.0
    return judge_ratio(
        "critical_path_identified", "L2", ratio, 1.0,
        relative=0.01, abs_floor=1e-9,
        reason_text=("关键路径的延迟与全局最差路径不符："
                     "给出 %.6g，全局最差 %.6g" % (named, global_worst)),
        extra_actual={"critical": critical,
                      "global_worst_delay_ns": global_worst})


def judge_pdk_version_bound(pdk_id: str, pdk_version: str,
                            digest_payload: dict) -> dict:
    """PDK 版本与结果绑定。

    登记册的复现绑定是「四要素绑定并额外锁定 PDK 版本」。PDK 版本若
    不进结果摘要，同一版本与换版本算出来的结果就无法区分 —— 那不叫
    锁定。
    """
    problems: list[str] = []
    if not pdk_id.strip():
        problems.append("pdk_id 为空")
    if not pdk_version.strip():
        problems.append("pdk_version 为空")
    if digest_payload.get("pdk_id") != pdk_id:
        problems.append("结果摘要里的 pdk_id 与输入不一致")
    if digest_payload.get("pdk_version") != pdk_version:
        problems.append("结果摘要里的 pdk_version 与输入不一致")
    ok = not problems
    return judge_binary(
        "pdk_version_bound_to_result", "L2", ok, "；".join(problems),
        detail={"problems": problems, "pdk_id": pdk_id,
                "pdk_version": pdk_version,
                "digest_pdk_version": digest_payload.get("pdk_version")})


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同一 PDK 版本下两次运行结果一致（L1 逐位一致）。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同一 PDK 版本下两次运行结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
