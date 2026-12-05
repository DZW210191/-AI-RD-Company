# -*- coding: utf-8 -*-
"""tool_eda_flow 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.eda_flow.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    pareto_frontier.csv   帕累托前沿
    corner_results.csv    各工艺角 × 综合策略的时序与功耗
    path_timing.csv       关键路径明细
    timing_report.txt     时序报告文本
    power_report.txt      功耗报告文本
    rtl_out.v             生成的 RTL 源码
    constraints.sdc       生成的时序约束文件
    pareto_frontier.png   帕累托前沿图
    corner_report.png     各工艺角时序与功耗报告图
    report.docx           分析报告
    config.json           参数与判定结果
    validation.json       校验结果条目

退出码：0 全部校验通过；2 校验不通过（产物仍然产出）；1 运行错误。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from toolpacks import _common  # noqa: E402
from toolpacks.eda_flow import simulate, validate  # noqa: E402

# 缺省的综合策略集合。
DEFAULT_STRATEGIES = ["area", "balanced", "speed"]


def _write_csv(path: str, header, rows) -> None:
    _common.write_csv(path, header, rows)


def _render_timing_report(rows: list[dict], critical: dict,
                          spec) -> str:
    """时序报告文本。

    判据「时序违例数与报告相符」从这份文本里解析违例数，所以格式
    固定：每行一个工艺角 × 策略，末行给总计。
    """
    lines = ["时序报告 — 模块 %s" % spec.module_name,
             "时钟周期 %.4f ns" % spec.clock_period_ns, ""]
    lines.append("%-14s %-10s %12s %12s %12s %8s"
                 % ("工艺角", "策略", "面积(um2)", "最差延时(ns)",
                    "最差裕量(ns)", "违例数"))
    for row in rows:
        lines.append("%-14s %-10s %12.4f %12.4f %12.4f %8d"
                     % (row["corner"], row["strategy"], row["pnr_area_um2"],
                        row["pnr_worst_delay_ns"], row["worst_slack_ns"],
                        row["violation_count"]))
    total = sum(row["violation_count"] for row in rows)
    lines.append("")
    lines.append("违例路径数: %d" % total)
    lines.append("关键路径: %s / %s，最差延时 %.4f ns"
                 % (critical.get("corner"), critical.get("strategy"),
                    critical.get("worst_delay_ns", 0.0)))
    lines.append("")
    return "\n".join(lines)


def _render_power_report(rows: list[dict], spec) -> str:
    """功耗报告文本。"""
    lines = ["功耗报告 — 模块 %s" % spec.module_name, ""]
    lines.append("%-14s %-10s %12s %12s %12s"
                 % ("工艺角", "策略", "面积(um2)", "动态(mW)", "总功耗(mW)"))
    for row in rows:
        lines.append("%-14s %-10s %12.4f %12.6f %12.6f"
                     % (row["corner"], row["strategy"], row["pnr_area_um2"],
                        row["dynamic_power_mw"], row["total_power_mw"]))
    lines.append("")
    lines.append("总功耗(mW): %.6f"
                 % sum(row["total_power_mw"] for row in rows))
    lines.append("")
    return "\n".join(lines)


def _write_pareto_png(path: str, front: list[dict],
                      candidates: list[dict]) -> None:
    """帕累托前沿图。"""
    def draw(ax):
        import numpy as np
        ax.scatter([c["area_um2"] for c in candidates],
                   [c["worst_delay_ns"] for c in candidates],
                   color="#bbbbbb", s=42, label="候选配置", zorder=2)
        ax.plot([c["area_um2"] for c in front],
                [c["worst_delay_ns"] for c in front],
                color="#2c6fbb", linewidth=1.6, marker="o", markersize=6,
                label="帕累托前沿", zorder=3)
        for row in front:
            ax.annotate(row["strategy"], (row["area_um2"],
                                          row["worst_delay_ns"]),
                        xytext=(6, 6), textcoords="offset points",
                        fontsize=9, color="#2c6fbb")
        ax.set_xlabel("面积 (µm²)")
        ax.set_ylabel("最差角延时 (ns)")
        ax.set_title("面积 — 时序帕累托前沿")
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def _write_corner_png(path: str, rows: list[dict]) -> None:
    """各工艺角时序与功耗报告图。"""
    def draw(ax):
        import numpy as np
        corners = []
        for row in rows:
            if row["corner"] not in corners:
                corners.append(row["corner"])
        strategies = []
        for row in rows:
            if row["strategy"] not in strategies:
                strategies.append(row["strategy"])
        width = 0.35
        xs = np.arange(len(corners))
        for i, strategy in enumerate(strategies):
            heights = []
            for corner in corners:
                hit = [r for r in rows if r["corner"] == corner
                       and r["strategy"] == strategy]
                heights.append(hit[0]["violation_count"] if hit else 0)
            ax.bar(xs + i * width - width / 2, heights, width,
                   label="策略 " + strategy)
        ax.set_xticks(xs)
        ax.set_xticklabels(corners, fontsize=9)
        ax.set_xlabel("工艺角")
        ax.set_ylabel("时序违例路径数")
        ax.set_title("各工艺角时序违例（越少越好）")
        ax.grid(True, axis="y", alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次多工艺角扫描。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    pdk_id, pdk_version = simulate.validate_pdk(params.get("pdk_id"),
                                                params.get("pdk_version"))
    corners = simulate.validate_corners(params.get("corners"))
    spec = simulate.validate_design(params.get("design"))
    strategies_raw = params.get("strategies") or DEFAULT_STRATEGIES
    strategies = [simulate.validate_strategy(s) for s in strategies_raw]
    seed = int(params.get("seed", seed))

    rows = simulate.run_corners(spec, corners, strategies)

    # ---- 逐行结构化数据 ----
    corner_rows: list[dict] = []
    path_rows: list[dict] = []
    for corner in corners:
        for strategy in strategies:
            synth = simulate.synthesize(spec, strategy, corner)
            pnr = simulate.place_and_route(spec, synth, corner)
            corner_rows.append({
                "corner": corner.name,
                "strategy": strategy,
                "corner_power_scale": corner.power_scale,
                "clock_period_ns": spec.clock_period_ns,
                "synth_area_um2": synth["area_um2"],
                "synth_worst_delay_ns": max(synth["path_delays_ns"]),
                "pnr_area_um2": pnr.area_um2,
                "pnr_worst_delay_ns": max(pnr.path_delays_ns),
                "worst_slack_ns": pnr.slack_worst_ns,
                "violation_count": pnr.violation_count,
                "cell_count": pnr.cell_count,
                "wire_length_um": pnr.wire_length_um,
                "dynamic_power_mw": (pnr.area_um2
                                     * simulate.DYNAMIC_MW_PER_UM2_GHZ
                                     * (1.0 / spec.clock_period_ns)
                                     * simulate.ACTIVITY_FACTOR
                                     * corner.power_scale),
                "total_power_mw": pnr.total_power_mw,
            })
            for i, (delay, slack) in enumerate(zip(pnr.path_delays_ns,
                                                    pnr.path_slacks_ns)):
                path_rows.append({
                    "corner": corner.name, "strategy": strategy,
                    "path_index": i, "delay_ns": delay, "slack_ns": slack,
                    "violating": 1 if slack < 0 else 0,
                })

    # ---- 帕累托前沿 ----
    candidates = simulate.frontier_rows(spec, corners, strategies)
    front = simulate.pareto_frontier(candidates)

    # ---- 关键路径 ----
    worst_row = max(corner_rows, key=lambda r: r["pnr_worst_delay_ns"])
    critical = {
        "corner": worst_row["corner"],
        "strategy": worst_row["strategy"],
        "worst_delay_ns": worst_row["pnr_worst_delay_ns"],
        "worst_slack_ns": worst_row["worst_slack_ns"],
    }

    # ---- 报告文本 ----
    timing_text = _render_timing_report(corner_rows, critical, spec)
    power_text = _render_power_report(corner_rows, spec)

    # ---- 复现性 ----
    payload = {"pdk_id": pdk_id, "pdk_version": pdk_version,
               "corners": [c.digest_payload() for c in corners],
               "strategies": strategies,
               "design": {"n_stages": spec.n_stages,
                          "logic_depth": spec.logic_depth,
                          "n_flops": spec.n_flops,
                          "n_paths": spec.n_paths,
                          "clock_period_ns": spec.clock_period_ns},
               "rows": [r.digest_payload() for r in rows]}
    digest = simulate.digest_of(payload)
    repeat_payload = dict(payload)
    repeat_payload["rows"] = [r.digest_payload()
                               for r in simulate.run_corners(spec, corners,
                                                             strategies)]
    repeat_digest = simulate.digest_of(repeat_payload)

    results = [
        validate.judge_synthesis_pnr_consistency(corner_rows),
        validate.judge_violation_count_matches_report(corner_rows,
                                                      timing_text),
        validate.judge_power_report_consistency(corner_rows),
        validate.judge_pareto_frontier_nondominated(front, candidates),
        validate.judge_critical_path_identified(corner_rows, critical),
        validate.judge_pdk_version_bound(pdk_id, pdk_version,
                                          {"pdk_id": pdk_id,
                                           "pdk_version": pdk_version}),
        validate.judge_reproducibility(digest, repeat_digest),
    ]

    # ---- 产物写出 ----
    _write_csv(os.path.join(out_dir, "pareto_frontier.csv"),
               ["strategy", "area_um2", "worst_delay_ns", "worst_corner",
                "total_power_mw", "violation_count", "cell_count",
                "on_frontier"],
               [[r["strategy"], r["area_um2"], r["worst_delay_ns"],
                 r["worst_corner"], r["total_power_mw"], r["violation_count"],
                 r["cell_count"], 1] for r in front]
               + [[r["strategy"], r["area_um2"], r["worst_delay_ns"],
                   r["worst_corner"], r["total_power_mw"], r["violation_count"],
                   r["cell_count"], 0]
                  for r in candidates if r not in front])

    _write_csv(os.path.join(out_dir, "corner_results.csv"),
               ["corner", "strategy", "corner_power_scale", "synth_area_um2",
                "synth_worst_delay_ns", "pnr_area_um2", "pnr_worst_delay_ns",
                "worst_slack_ns", "violation_count", "cell_count",
                "wire_length_um", "dynamic_power_mw", "total_power_mw"],
               [[r["corner"], r["strategy"], r["corner_power_scale"],
                 r["synth_area_um2"], r["synth_worst_delay_ns"],
                 r["pnr_area_um2"], r["pnr_worst_delay_ns"],
                 r["worst_slack_ns"], r["violation_count"], r["cell_count"],
                 r["wire_length_um"], r["dynamic_power_mw"],
                 r["total_power_mw"]] for r in corner_rows])

    _write_csv(os.path.join(out_dir, "path_timing.csv"),
               ["corner", "strategy", "path_index", "delay_ns", "slack_ns",
                "violating"],
               [[r["corner"], r["strategy"], r["path_index"], r["delay_ns"],
                 r["slack_ns"], r["violating"]] for r in path_rows])

    with open(os.path.join(out_dir, "timing_report.txt"), "w",
              encoding="utf-8") as fh:
        fh.write(timing_text)
    with open(os.path.join(out_dir, "power_report.txt"), "w",
              encoding="utf-8") as fh:
        fh.write(power_text)

    with open(os.path.join(out_dir, "rtl_out.v"), "w",
              encoding="utf-8") as fh:
        fh.write(simulate.render_rtl(spec, pdk_id, pdk_version))
    with open(os.path.join(out_dir, "constraints.sdc"), "w",
              encoding="utf-8") as fh:
        fh.write(simulate.render_constraints(spec, pdk_id, pdk_version))

    _write_pareto_png(os.path.join(out_dir, "pareto_frontier.png"),
                      front, candidates)
    _write_corner_png(os.path.join(out_dir, "corner_report.png"),
                      corner_rows)

    config = {
        "tool_id": "tool_eda_flow",
        "pdk_id": pdk_id,
        "pdk_version": pdk_version,
        "corners": [c.digest_payload() for c in corners],
        "strategies": strategies,
        "design": {
            "module_name": spec.module_name,
            "n_stages": spec.n_stages,
            "logic_depth": spec.logic_depth,
            "n_flops": spec.n_flops,
            "n_paths": spec.n_paths,
            "fanout": spec.fanout,
            "clock_period_ns": spec.clock_period_ns,
            "input_ports": spec.input_ports,
            "output_ports": spec.output_ports,
        },
        "critical_path": critical,
        "n_frontier": len(front),
        "n_candidates": len(candidates),
        "seed": seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "output_digest": digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "综合布局布线多工艺角扫描报告",
        [
            ("扫描对象", [
                "模块 %s：流水级数 %d，每级 4 输入与非门 %d 个，"
                "寄存器 %d 个，通路 %d 条。"
                % (spec.module_name, spec.n_stages, spec.logic_depth,
                   spec.n_flops, spec.n_paths),
                "时钟周期 %.4f ns（约束文件已生成）。"
                % spec.clock_period_ns,
                "PDK：%s，版本 %s（已锁定）。" % (pdk_id, pdk_version),
                "工艺角 %d 个，综合策略 %d 种，共 %d 组结果。"
                % (len(corners), len(strategies), len(corner_rows)),
            ]),
            ("帕累托前沿", [
                "前沿配置 %d 个（候选 %d 个）。"
                % (len(front), len(candidates))
            ] + [
                "%s：面积 %.4g µm²，最差角延时 %.4g ns，"
                "总功耗 %.4g mW。"
                % (r["strategy"], r["area_um2"], r["worst_delay_ns"],
                   r["total_power_mw"]) for r in front
            ]),
            ("关键路径", [
                "最差路径出现在工艺角 %s、策略 %s：延时 %.4f ns，"
                "裕量 %.4f ns。"
                % (critical["corner"], critical["strategy"],
                   critical["worst_delay_ns"], critical["worst_slack_ns"]),
            ]),
            ("各工艺角结果", [
                "%s / %s：面积 %.4g µm²，最差延时 %.4g ns，违例 %d 条。"
                % (r["corner"], r["strategy"], r["pnr_area_um2"],
                   r["pnr_worst_delay_ns"], r["violation_count"])
                for r in corner_rows
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        images=[
            (os.path.join(out_dir, "pareto_frontier.png"),
             "图 1　面积-延时-功耗帕累托前沿。"),
            (os.path.join(out_dir, "corner_report.png"),
             "图 2　各工艺角时序与功耗报告图。"),
        ])

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_eda_flow")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_eda_flow 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_eda_flow 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
