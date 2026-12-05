# -*- coding: utf-8 -*-
"""tool_taichi_numerics 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.taichi_numerics.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    field.csv            场分布：数值解、解析解与逐点误差
    convergence.csv      网格加密研究与观测收敛阶
    particles.csv        粒子输运抽样与统计量
    profile.png          场剖面图
    convergence.png      收敛研究图
    report.docx          分析报告
    config.json          参数与判定结果
    validation.json      校验结果条目

退出码：0 全部校验通过；2 校验不通过（产物仍然产出）；1 运行错误。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from toolpacks import _common  # noqa: E402
from toolpacks.taichi_numerics import simulate, validate  # noqa: E402

TOOL_ID = "tool_taichi_numerics"


def _write_profile_png(path: str, result) -> None:
    """场剖面图。"""
    def draw(ax):
        ax.plot(result.x, result.u_exact, color="#bbbbbb", linewidth=1.4,
                label="解析解", zorder=2)
        ax.plot(result.x, result.u_numeric, color="#2c6fbb", linewidth=1.2,
                linestyle="--", label="数值解", zorder=3)
        ax.set_xlabel("x")
        ax.set_ylabel("u")
        ax.set_title("一维对流扩散场剖面（N=%d，最大相对误差 %.3g）"
                     % (result.grid_points, result.relative_error))
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def _write_convergence_png(path: str, rows: list[dict], theoretical: int) -> None:
    """收敛研究图。"""
    def draw(ax):
        import numpy as np
        dxs = [r["dx"] for r in rows]
        errors = [max(r["max_error"], 1e-18) for r in rows]
        ax.loglog(dxs, errors, color="#2c6fbb", linewidth=1.6, marker="o",
                  markersize=6, label="数值误差", zorder=3)
        reference = errors[0] * (np.asarray(dxs) / dxs[0]) ** theoretical
        ax.loglog(dxs, reference, color="#888888", linewidth=1.2,
                  linestyle="--", label="%d 阶参考线" % theoretical, zorder=2)
        ax.set_xlabel("网格步长 dx")
        ax.set_ylabel("全场最大绝对误差")
        ax.set_title("空间收敛研究（观测阶 %.3f，理论阶 %d）"
                     % (rows[-1]["order_observed"], theoretical))
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次可微分数值场求解与粒子输运。返回 (退出码, 校验条目)。"""
    _common.ensure_dir(out_dir)

    spec = simulate.validate_params(params)
    if params.get("seed") is None:
        spec.seed = int(seed)

    # Taichi 的内核缓存放在系统临时目录，**不放输出目录** ——
    # 输出目录的清单是登记过的，多一个目录就是「产出了但没登记」。
    # offline_cache=False 下 Taichi 本来也不写缓存，这里只是把
    # TI_CACHE_DIR 的落点定死，避免它写到用户主目录去。
    cache_dir = tempfile.mkdtemp(prefix="ti_cache_")
    try:
        return _run_with_cache(spec, params, out_dir, seed, cache_dir)
    finally:
        shutil.rmtree(cache_dir, ignore_errors=True)


def _run_with_cache(spec, params: dict, out_dir: str, seed: int,
                    cache_dir: str) -> tuple[int, list[dict]]:
    # ---- 主算例：场求解 ----
    field = simulate.solve_field(spec, cache_dir)

    # ---- 收敛阶研究 ----
    rows = simulate.convergence_study(spec, cache_dir)

    # ---- 复现核对：同参数同种子再跑一遍 ----
    repeat_field = simulate.solve_field(spec, cache_dir)

    # ---- 粒子输运 ----
    particles = simulate.run_particle_transport(spec)
    repeat_particles = simulate.run_particle_transport(spec)

    results = [
        validate.judge_observed_order_matches_theory(
            [r.__dict__ for r in rows], simulate.THEORETICAL_ORDER),
        validate.judge_analytic_solution_agreement(field),
        validate.judge_particle_stationarity(particles.variance_measured,
                                             particles.variance_theory),
        validate.judge_reproducible_run(field.digest, repeat_field.digest),
        validate.judge_reproducible_run(particles.digest,
                                        repeat_particles.digest),
    ]

    # ---- 产物写出 ----
    _common.write_csv(
        os.path.join(out_dir, "field.csv"),
        ["x", "u_numeric", "u_exact", "abs_error"],
        [[("%.12g" % field.x[i]), ("%.12g" % field.u_numeric[i]),
          ("%.12g" % field.u_exact[i]), ("%.12g" % field.abs_error[i])]
         for i in range(len(field.x))])

    _common.write_csv(
        os.path.join(out_dir, "convergence.csv"),
        ["grid_points", "dx", "dt", "n_steps", "max_error", "order_observed"],
        [[r.grid_points, "%.12g" % r.dx, "%.12g" % r.dt, r.n_steps,
          "%.12g" % r.max_error, "%.12g" % r.order_observed]
         for r in rows])

    _common.write_csv(
        os.path.join(out_dir, "particles.csv"),
        ["quantity", "value", "unit", "reference"],
        [
            ["variance_measured", "%.12g" % particles.variance_measured,
             "m^2", "%.12g" % particles.variance_theory],
            ["variance_theory", "%.12g" % particles.variance_theory, "m^2",
             "kT/k"],
            ["variance_ratio", "%.12g" % particles.variance_ratio, "ratio",
             "1"],
            ["mean_position", "%.12g" % particles.mean_position, "m", "0"],
            ["n_particles", particles.n_particles, "count", ""],
            ["n_steps", particles.n_steps, "count", ""],
            ["dt", "%.12g" % particles.dt, "s", ""],
            ["final_time", "%.12g" % particles.final_time_s, "s", ""],
        ] + [["sample_x_%d" % s["particle"], "%.12g" % s["x"], "m", ""]
             for s in particles.samples]
        + [["sample_v_%d" % s["particle"], "%.12g" % s["v"], "m/s", ""]
           for s in particles.samples])

    profile_png = os.path.join(out_dir, "profile.png")
    convergence_png = os.path.join(out_dir, "convergence.png")
    _write_profile_png(profile_png, field)
    _write_convergence_png(convergence_png, [r.__dict__ for r in rows],
                           simulate.THEORETICAL_ORDER)

    config = {
        "tool_id": TOOL_ID,
        "problem": spec.problem,
        "grid_points": spec.grid_points,
        "n_steps": spec.n_steps,
        "diffusivity": spec.diffusivity,
        "velocity": spec.velocity,
        "seed": spec.seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "engine": "taichi 1.7.4 (arch=cpu)",
        "arch": "cpu",
        "theoretical_order": simulate.THEORETICAL_ORDER,
        "observed_order": rows[-1].order_observed,
        "convergence_final_time_s": simulate.CONVERGENCE_FINAL_TIME_S,
        "max_error": field.max_error,
        "exact_peak": field.exact_peak,
        "relative_error": field.relative_error,
        "particle_variance_measured": particles.variance_measured,
        "particle_variance_theory": particles.variance_theory,
        "particle_variance_ratio": particles.variance_ratio,
        "output_digest": field.digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "可微分数值场求解与粒子输运报告",
        [
            ("问题设定", [
                "一维线性对流扩散：∂u/∂t + v·∂u/∂x = α·∂²u/∂x²，"
                "周期边界，初始条件 sin(kx)。",
                "参数 v = %.6g m/s，α = %.6g m²/s，网格 %d 点，"
                "推进步数 %d。" % (spec.velocity, spec.diffusivity,
                                   spec.grid_points, spec.n_steps),
                "精确解 sin(k(x−vt))·exp(−αk²t)。",
                "空间二阶中心差分 + 时间二阶 Heun（显式梯形）。",
                "引擎 taichi 1.7.4，显式限定 CPU 架构 —— GPU 路径下"
                "浮点归约顺序不受控，逐位一致无法保证。",
            ]),
            ("收敛研究", [
                "网格族 %s，各网格终止时间统一为 %.6g s。"
                % (list(simulate.GRID_FAMILY),
                   simulate.CONVERGENCE_FINAL_TIME_S),
                "末两档观测收敛阶 %.4f，理论阶 %d。"
                % (rows[-1].order_observed, simulate.THEORETICAL_ORDER),
                "时间格式必须是二阶 —— 显式欧拉在这个格式下量出的是"
                "数值耗散底噪而不是收敛阶。",
            ]),
            ("解析解对照", [
                "交付解与解析解的全场最大绝对误差 %.6g，场幅 %.6g，"
                "相对偏差 %.6g（登记阈值 %.6g）。"
                % (field.max_error, field.exact_peak, field.relative_error,
                   validate.ANALYTIC_ERROR_THRESHOLD),
            ]),
            ("粒子输运", [
                "谐振子势阱 Langevin 输运，%d 粒子、%d 步、步长 %.6g s。"
                % (particles.n_particles, particles.n_steps,
                   particles.dt),
                "稳态位置方差实测 %.6g m²，理论 kT/k = %.6g m²，"
                "比值 %.6f。" % (particles.variance_measured,
                                particles.variance_theory,
                                particles.variance_ratio),
            ]),
            ("复现性", [
                "同参数同种子两次运行的场摘要：%s。" % field.digest[:32],
                "粒子输运摘要：%s。" % particles.digest[:32],
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        images=[
            (profile_png, "图 1　交付网格上的数值解与解析解对比。"),
            (convergence_png, "图 2　空间收敛研究与理论阶参考线。"),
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
