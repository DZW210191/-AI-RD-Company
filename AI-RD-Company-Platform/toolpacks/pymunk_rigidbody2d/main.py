# -*- coding: utf-8 -*-
"""tool_pymunk_rigidbody2d 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.pymunk_rigidbody2d.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    trajectory.csv        逐步轨迹：位置与速度
    bounce_events.csv     落地事件表：撞击前后速度与段高
    restitution_fit.csv   等效恢复系数拟合表
    bounce.png            高度—时间曲线与反弹高度衰减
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
from toolpacks.pymunk_rigidbody2d import simulate, validate  # noqa: E402

TOOL_ID = "tool_pymunk_rigidbody2d"


def _write_bounce_png(path: str, result) -> None:
    """高度—时间曲线与反弹高度衰减图。"""
    def draw(ax):
        import numpy as np
        times = [row["time_s"] for row in result.trajectory]
        heights = [row["y_m"] - (simulate.BALL_RADIUS +
                                 simulate.GROUND_THICKNESS)
                   for row in result.trajectory]
        ax.plot(times, heights, color="#2c6fbb", linewidth=1.2,
                label="小球高度", zorder=3)
        if result.events:
            et = [e.time_s for e in result.events]
            ax.plot(et, [0.0] * len(et), linestyle="none", marker="v",
                    color="#c1522e", markersize=6, label="落地事件", zorder=4)
        ax.set_xlabel("时间 t (s)")
        ax.set_ylabel("高度（自接触面起算，m）")
        ax.set_title("落球反弹过程（%d 次落地，等效恢复系数 %.4f）"
                     % (result.bounce_count,
                        result.restitution_equivalent))
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=9)

        # 右轴：反弹高度衰减的对数图。
        ax2 = ax.twinx()
        idx = [e.index for e in result.events if e.height_ratio > 0]
        vals = [e.height_ratio for e in result.events if e.height_ratio > 0]
        if idx:
            ax2.semilogy(np.asarray(idx, dtype=float),
                         np.asarray(vals, dtype=float), color="#5a8f5a",
                         linewidth=1.4, marker="o", markersize=4,
                         label="高度比", zorder=2)
        ax2.set_ylabel("等效恢复系数（高度比）", color="#5a8f5a")
        ax2.tick_params(axis="y", labelcolor="#5a8f5a")
        ax2.set_ylim(0.5, 1.0)
    _common.write_png(path, draw)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次二维刚体碰撞与接触动力学仿真。返回 (退出码, 校验条目)。"""
    _common.ensure_dir(out_dir)

    spec = simulate.validate_params(params)
    if params.get("seed") is None:
        spec.seed = int(seed)

    # ---- 主算例 ----
    result = simulate.simulate(spec)

    # ---- 复现核对：同参数同种子再跑一遍 ----
    repeat = simulate.simulate(spec)

    results = [
        validate.judge_restitution_within_registered_range(
            result.restitution_equivalent,
            sample_count=len(result.height_ratios)),
        validate.judge_no_energy_gain_on_bounce(result.max_energy_ratio),
        validate.judge_reproducible_run(result.digest, repeat.digest),
    ]

    # ---- 产物写出 ----
    _common.write_csv(
        os.path.join(out_dir, "trajectory.csv"),
        ["step", "time_s", "x_m", "y_m", "vx_m_s", "vy_m_s"],
        [[row["step"], "%.12g" % row["time_s"], "%.12g" % row["x_m"],
          "%.12g" % row["y_m"], "%.12g" % row["vx_ms"],
          "%.12g" % row["vy_ms"]] for row in result.trajectory])

    _common.write_csv(
        os.path.join(out_dir, "bounce_events.csv"),
        ["index", "time_s", "x_m", "vy_in_m_s", "vy_out_m_s",
         "velocity_ratio", "height_before_m", "height_after_m",
         "height_ratio"],
        [[e.index, "%.12g" % e.time_s, "%.12g" % e.x_m,
          "%.12g" % e.vy_in, "%.12g" % e.vy_out,
          "%.12g" % e.velocity_ratio, "%.12g" % e.height_before_m,
          "%.12g" % e.height_after_m, "%.12g" % e.height_ratio]
         for e in result.events])

    _common.write_csv(
        os.path.join(out_dir, "restitution_fit.csv"),
        ["quantity", "value", "unit", "reference"],
        [
            ["restitution_equivalent_height", "%.12g"
             % result.restitution_equivalent, "ratio",
             "[%.3f, %.3f]" % (simulate.RESTITUTION_LOWER,
                              simulate.RESTITUTION_UPPER)],
            ["restitution_equivalent_velocity", "%.12g"
             % result.restitution_velocity_equivalent, "ratio",
             "%.12g" % spec.restitution],
            ["registered_restitution", "%.12g" % spec.restitution, "ratio",
             "输入参数"],
            ["bounce_count", result.bounce_count, "count", ""],
            ["height_ratio_samples", len(result.height_ratios), "count", ""],
            ["max_energy_ratio_after_before", "%.12g" % result.max_energy_ratio,
             "ratio", "1"],
            ["min_impact_speed", simulate.MIN_IMPACT_SPEED_M, "m/s",
             "静止抖动门限"],
            ["timestep", "%.12g" % result.timestep, "s", ""],
        ])

    bounce_png = os.path.join(out_dir, "bounce.png")
    _write_bounce_png(bounce_png, result)

    config = {
        "tool_id": TOOL_ID,
        "engine": "pymunk 7.4.0 (chipmunk)",
        "drop_height_m": spec.drop_height_m,
        "ball_mass_kg": spec.ball_mass_kg,
        "restitution": spec.restitution,
        "gravity": spec.gravity,
        "n_steps": spec.n_steps,
        "timestep": result.timestep,
        "seed": spec.seed,
        "rng_algorithm": "none (deterministic solver)",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "bounce_count": result.bounce_count,
        "restitution_equivalent_height": result.restitution_equivalent,
        "restitution_equivalent_velocity":
            result.restitution_velocity_equivalent,
        "max_energy_ratio_after_before": result.max_energy_ratio,
        "final_position": result.final_position,
        "output_digest": result.digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "二维刚体碰撞与接触动力学仿真报告",
        [
            ("问题设定", [
                "小球自 %.4g m 高处自由下落，落地反弹，地面静止、"
                "无摩擦。" % spec.drop_height_m,
                "球质量 %.4g kg，重力加速度 %.4g m/s²，"
                "登记恢复系数 %.4g。"
                % (spec.ball_mass_kg, spec.gravity, spec.restitution),
                "积分步长 %.6g s，推进 %d 步。"
                % (result.timestep, spec.n_steps),
                "引擎 pymunk 7.4.0（Chipmunk 绑定）。",
            ]),
            ("反弹与恢复系数", [
                "共判出 %d 次真实落地事件（撞击速度门限 %.4g m/s，"
                "用于剔除接触求解器的静止抖动）。"
                % (result.bounce_count, simulate.MIN_IMPACT_SPEED_M),
                "由反弹高度反推的等效恢复系数均值 %.6f，"
                "登记区间 [%.3f, %.3f]，高度比样本 %d 个。"
                % (result.restitution_equivalent,
                   simulate.RESTITUTION_LOWER, simulate.RESTITUTION_UPPER,
                   len(result.height_ratios)),
                "对照口径：法向速度比均值 %.6f。"
                % result.restitution_velocity_equivalent,
                "Chipmunk 的实际接触恢复系数是**两个形状弹性系数之积**，"
                "本仿真把地面弹性固定为 1.0，弹性全部由球侧承担，"
                "登记的恢复系数才是真正的接触恢复系数。",
            ]),
            ("能量", [
                "碰撞后动能与碰撞前之比的最大值 %.6f。"
                "该比值 ≤ 1 表示碰撞没有凭空产生能量。"
                % result.max_energy_ratio,
            ]),
            ("复现性", [
                "同参数同种子两次运行的轨迹摘要：%s。" % result.digest[:32],
                "摘要覆盖整条轨迹而不只是末态 —— 接触求解在末态上可能"
                "给出相同的舍入结果，但中间轨迹已经不同。",
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        images=[
            (bounce_png, "图 1　落球反弹过程与等效恢复系数衰减。"),
        ],
        tables=[
            ("表 1　反弹事件与等效恢复系数拟合",
             ["指标", "数值", "参考"],
             [["落地次数", result.bounce_count, "—"],
              ["等效恢复系数（高度比）",
               "%.6f" % result.restitution_equivalent,
               "[%.3f, %.3f]" % (simulate.RESTITUTION_LOWER,
                                simulate.RESTITUTION_UPPER)],
              ["等效恢复系数（速度比）",
               "%.6f" % result.restitution_velocity_equivalent,
               "%.4g" % spec.restitution],
              ["碰撞后/前动能比（最大）",
               "%.6f" % result.max_energy_ratio, "≤ 1"],
              ["末位置 (x, y)", "(%.6g, %.6g)" % tuple(result.final_position),
               "—"]]),
        ])

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=TOOL_ID)
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("%s 执行失败: %s\n" % (TOOL_ID, exc))
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("%s 完成，校验条目 %d，未通过 %d\n"
                     % (TOOL_ID, len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
