# -*- coding: utf-8 -*-
"""tool_fem_solver 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.fem_solver.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    convergence.csv        空间收敛研究
    mesh_scan.csv          网格与时间步扫描结果
    field.csv              场分布数据
    solver_src.py          求解器源码
    field.png              场分布图
    report.docx            分析报告
    config.json            参数与判定结果
    validation.json        校验结果条目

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

import numpy as np

from toolpacks import _common  # noqa: E402
from toolpacks.fem_solver import simulate, validate  # noqa: E402

# 缺省的网格族（网格点数递增，步长 h 递减）。
DEFAULT_MESH_FAMILY = [64, 128, 256]

# 缺省的时间步族（时间步数递增，Δt 递减）。
DEFAULT_STEP_FAMILY = [100, 200, 400]


def _solver_source_text() -> str:
    """求解器源码。

    登记册把「求解器源码」列为产出物。这里把工具实际使用的数值格式
    以源码形式落盘 —— 交付出去就能独立复核，而不是拿一份报告说
    「这是算出来的」。
    """
    return '''# -*- coding: utf-8 -*-
"""一维热传导的网格与时间步无关性求解器（独立可运行）。

问题：
    ∂u/∂t = α·∂²u/∂x²,  0 < x < L
    u(x,0) = sin(mπx/L),  u(0,t) = u(L,t) = 0
    精确解：u(x,t) = sin(mπx/L)·exp(−α·(mπ/L)²·t)

空间格式：二阶中心差分 / 四阶中心差分（循环边界）。
时间格式：θ 法（θ=1 隐式欧拉，θ=1/2 Crank-Nicolson）。

注意 m 必须是偶数：奇数模态的周期延拓在缝合处斜率跳变，会把四阶
格式的收敛阶压到 2。

用法：
    python solver_src.py --n 256 --steps 2000 --scheme fourth_order \\
        --solver theta_crank_nicolson
"""
from __future__ import annotations

import argparse
import math

import numpy as np


def laplacian_eigenvalues(n_points, dx, scheme):
    """循环拉普拉斯算子的离散特征值。"""
    theta = 2.0 * np.pi * np.arange(n_points, dtype=np.float64) / n_points
    if scheme == "fourth_order":
        return (-2.0 * np.cos(2.0 * theta) + 32.0 * np.cos(theta)
                - 30.0) / (12.0 * dx * dx)
    return -2.0 * (1.0 - np.cos(theta)) / (dx * dx)


def solve(n_points, steps, scheme, solver, length_m, diffusivity,
          final_time_s, mode):
    """θ 法求解。"""
    theta = 1.0 if solver == "theta_implicit" else 0.5
    dx = length_m / n_points
    dt = final_time_s / steps
    x = np.arange(n_points, dtype=np.float64) * dx
    k = mode * math.pi / length_m
    u0 = np.sin(k * x)

    lam = laplacian_eigenvalues(n_points, dx, scheme)
    kappa = diffusivity * dt * lam
    gain = (1.0 + (1.0 - theta) * kappa) / (1.0 - theta * kappa)
    spectrum = np.fft.fft(u0)
    for _ in range(steps):
        spectrum = spectrum * gain
    u = np.real(np.fft.ifft(spectrum))

    exact = np.sin(k * x) * math.exp(-diffusivity * k * k * final_time_s)
    return x, u, exact, dx, dt


def observed_order(err_coarse, err_fine, dx_coarse, dx_fine):
    """观测收敛阶。"""
    return math.log(err_coarse / err_fine) / math.log(dx_coarse / dx_fine)


def main():
    parser = argparse.ArgumentParser(prog="fem_solver")
    parser.add_argument("--n", type=int, default=256)
    parser.add_argument("--steps", type=int, default=2000)
    parser.add_argument("--scheme", default="fourth_order",
                        choices=["second_order", "fourth_order"])
    parser.add_argument("--solver", default="theta_crank_nicolson",
                        choices=["theta_implicit", "theta_crank_nicolson"])
    parser.add_argument("--length-m", type=float, default=1.0)
    parser.add_argument("--diffusivity", type=float, default=0.01)
    parser.add_argument("--final-time-s", type=float, default=0.5)
    parser.add_argument("--mode", type=int, default=2)
    args = parser.parse_args()

    x, u, exact, dx, dt = solve(
        args.n, args.steps, args.scheme, args.solver, args.length_m,
        args.diffusivity, args.final_time_s, args.mode)
    err = float(np.max(np.abs(u - exact)))
    peak = float(np.max(np.abs(exact)))
    print("n=%d steps=%d dx=%.6g dt=%.6g" % (args.n, args.steps, dx, dt))
    print("max |error| = %.6g, relative = %.6g"
          % (err, err / peak if peak > 0 else float("nan")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _write_field_png(path: str, result, exact_field, spec) -> None:
    """场分布图。"""
    def draw(ax):
        ax.plot(result.x, exact_field, color="#bbbbbb", linewidth=1.4,
                label="解析解", zorder=2)
        ax.plot(result.x, result.u, color="#2c6fbb", linewidth=1.2,
                linestyle="--", label="数值解", zorder=3)
        ax.axvline(result.refinement_region_x, color="#c0392b",
                   linewidth=1.0, linestyle=":", label="陡峭区中心",
                   zorder=4)
        ax.set_xlabel("x")
        ax.set_ylabel("u")
        ax.set_title("一维热传导场分布（m=%d，四阶格式，%s）"
                     % (spec.mode, result.scheme))
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def _write_order_png(path: str, rows: list[dict], theoretical: int) -> None:
    """收敛阶图。"""
    def draw(ax):
        import numpy as np
        dxs = [r["dx"] for r in rows]
        errors = [max(r["error"], 1e-18) for r in rows]
        ax.loglog(dxs, errors, color="#2c6fbb", linewidth=1.6, marker="o",
                  markersize=6, label="数值误差", zorder=3)
        reference = errors[0] * (np.asarray(dxs) / dxs[0]) ** theoretical
        ax.loglog(dxs, reference, color="#888888", linewidth=1.2,
                  linestyle="--", label="%d 阶参考线" % theoretical, zorder=2)
        ax.set_xlabel("网格步长 dx")
        ax.set_ylabel("观测点绝对误差")
        ax.set_title("空间收敛研究（观测阶 %.3f，理论阶 %d）"
                     % (rows[-1]["order_observed"], theoretical))
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次收敛研究。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    spec = simulate.validate_problem(params.get("problem"))
    mesh_family = simulate.validate_mesh_family(
        params.get("mesh_family") or DEFAULT_MESH_FAMILY)
    step_family = simulate.validate_step_family(
        params.get("time_step_family") or DEFAULT_STEP_FAMILY)
    scheme = simulate.validate_scheme(params.get("scheme") or "fourth_order")
    solver = simulate.validate_solver(
        params.get("solver") or "theta_crank_nicolson")
    seed = int(params.get("seed", seed))

    theoretical_space = simulate.THEORICAL_ORDER[scheme]
    theoretical_time = simulate.TIME_ORDER[solver]

    # ---- 空间收敛研究 ----
    rows = simulate.convergence_study(spec, mesh_family, scheme, solver)

    # ---- Richardson 外推 ----
    # 外推的是**空间误差**，所以被外推的量是时间精确推进的结果。
    values = []
    dxs = []
    for n, row in zip(mesh_family, rows):
        values.append(float(simulate.solve_time_exact(spec, n, scheme)[
            int(round(spec.observation_x / row["dx"])) % n]))
        dxs.append(row["dx"])
    extrap_value = simulate.richardson_extrapolation(values, dxs,
                                                    theoretical_space)
    exact_at_observation = rows[-1]["exact"]
    extrap_error = abs(extrap_value - exact_at_observation)
    fine_error = float(rows[-1]["error"])

    # ---- 时间步扫描 ----
    time_rows = simulate.time_step_scan(spec, mesh_family[-1], scheme,
                                        solver, step_family)

    # ---- 最细网格的场与解析解 ----
    fine = simulate.solve(spec, mesh_family[-1], scheme, solver)
    exact_field = simulate.exact_solution(fine.x, spec)

    # ---- 两条求解路径的交叉校验 ----
    fft_result = simulate.solve(spec, mesh_family[-1], scheme, solver,
                                 method="fft")
    max_difference = float(np.max(np.abs(
        np.asarray(fine.u, dtype=np.float64)
        - np.asarray(fft_result.u, dtype=np.float64))))
    field_peak = float(np.max(np.abs(exact_field)))

    # ---- 稳定性区间 ----
    stability = simulate.stability_interval(scheme, solver, spec,
                                            mesh_family[-1])

    # ---- 复现性 ----
    payload = {"problem": {"length_m": spec.length_m,
                           "diffusivity": spec.diffusivity,
                           "final_time_s": spec.final_time_s,
                           "n_time_steps": spec.n_time_steps,
                           "observation_x": spec.observation_x,
                           "mode": spec.mode},
               "mesh_family": mesh_family, "step_family": step_family,
               "scheme": scheme, "solver": solver, "seed": seed,
               "rows": rows, "time_rows": time_rows,
               "extrap_value": extrap_value}
    digest = simulate.digest_of(payload)
    repeat_payload = dict(payload)
    repeat_payload["rows"] = simulate.convergence_study(
        spec, mesh_family, scheme, solver)
    repeat_payload["time_rows"] = simulate.time_step_scan(
        spec, mesh_family[-1], scheme, solver, step_family)
    repeat_digest = simulate.digest_of(repeat_payload)

    results = [
        validate.judge_observed_order_matches_theory(rows, theoretical_space),
        validate.judge_mesh_refinement_change_below_threshold(rows),
        validate.judge_analytic_solution_agreement(fine, exact_field),
        validate.judge_richardson_extrapolation_effective(
            extrap_value, extrap_error, fine_error, theoretical_space),
        validate.judge_time_step_independence(time_rows, theoretical_time),
        validate.judge_stability_interval_confirmed(stability),
        validate.judge_cross_path_agreement(max_difference, field_peak),
        validate.judge_reproducibility(digest, repeat_digest),
    ]

    # ---- 产物写出 ----
    _common.write_csv(os.path.join(out_dir, "convergence.csv"),
                      ["n_points", "dx", "dt", "value", "exact", "error",
                       "error_vs_exact", "max_field_error", "order_observed",
                       "refinement_region_x", "grid_points_per_scale"],
                      [[r["n_points"], r["dx"], r["dt"], r["value"], r["exact"],
                        r["error"], r["error_vs_exact"],
                        r["max_field_error"],
                        r["order_observed"], r["refinement_region_x"],
                        r["grid_points_per_scale"]] for r in rows])

    _common.write_csv(os.path.join(out_dir, "mesh_scan.csv"),
                      ["n_points", "n_time_steps", "dt", "value",
                       "reference", "time_error", "order_observed"],
                      [[r["n_points"], r["n_time_steps"], r["dt"], r["value"],
                        r["reference"], r["time_error"],
                        r["order_observed"]] for r in time_rows])

    _common.write_csv(os.path.join(out_dir, "field.csv"),
                      ["x", "u_numeric", "u_exact", "abs_error"],
                      [[float(fine.x[i]), float(fine.u[i]),
                        float(exact_field[i]),
                        abs(float(fine.u[i]) - float(exact_field[i]))]
                       for i in range(fine.n_points)])

    with open(os.path.join(out_dir, "solver_src.py"), "w",
              encoding="utf-8") as fh:
        fh.write(_solver_source_text())

    _write_field_png(os.path.join(out_dir, "field.png"), fine, exact_field,
                     spec)
    _write_order_png(os.path.join(out_dir, "convergence.png"), rows,
                     theoretical_space)

    config = {
        "tool_id": "tool_fem_solver",
        "problem": {
            "name": spec.name,
            "length_m": spec.length_m,
            "diffusivity": spec.diffusivity,
            "final_time_s": spec.final_time_s,
            "n_time_steps": spec.n_time_steps,
            "observation_x": spec.observation_x,
            "mode": spec.mode,
        },
        "mesh_family": mesh_family,
        "time_step_family": step_family,
        "scheme": scheme,
        "solver": solver,
        "theta": simulate.theta_of(solver),
        "theoretical_space_order": theoretical_space,
        "theoretical_time_order": theoretical_time,
        "observed_space_order": rows[-1]["order_observed"],
        "observed_time_order": time_rows[-1]["order_observed"],
        "richardson_extrap_value": extrap_value,
        "richardson_extrap_error": extrap_error,
        "refinement_region_x": fine.refinement_region_x,
        "grid_points_per_scale": fine.grid_points_per_scale,
        "stability": stability,
        "seed": seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "output_digest": digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "网格与时间步无关性数值求解报告",
        [
            ("问题设定", [
                "一维热传导：∂u/∂t = α·∂²u/∂x²，0 < x < L。",
                "区域长度 %.6g m，扩散率 %.6g m²/s，终止时间 %.6g s。"
                % (spec.length_m, spec.diffusivity, spec.final_time_s),
                "初始条件 sin(mπx/L)，m = %d（偶数模态，周期延拓光滑）。"
                % spec.mode,
                "观测点 x = %.6g m（陡峭区中心）。" % spec.observation_x,
            ]),
            ("收敛研究", [
                "空间格式 %s（理论阶 %d），时间格式 %s（理论阶 %d）。"
                % (scheme, theoretical_space, solver, theoretical_time),
                "网格族 %s，最细一级的观测空间收敛阶 %.4f。"
                % (mesh_family, rows[-1]["order_observed"]),
                "空间误差以时间精确推进 e^{αL_hT}u₀ 与解析解之差衡量，"
                "不含时间离散误差。",
                "Richardson 外推值 %.10f，外推误差 %.6g，"
                "最细网格空间误差 %.6g。"
                % (extrap_value, extrap_error, fine_error),
                "加密后关键量相对变化 %.6g（登记阈值 %.4g）。"
                % (abs(rows[-1]["value"] - rows[-2]["value"])
                   / max(abs(rows[-2]["value"]), abs(rows[-1]["value"])),
                   validate.REFINEMENT_CHANGE_THRESHOLD),
                "交付解（含时间离散）与解析解的全场相对偏差 %.4g。"
                % (rows[-1]["error_vs_exact"]
                   / max(1e-300, float(np.max(np.abs(
                       simulate.exact_solution(
                           np.arange(rows[-1]["n_points"]) * rows[-1]["dx"],
                           spec)))))),
            ]),
            ("时间步无关性", [
                "时间步族 %s，最细一级的观测时间收敛阶 %.4f。"
                % (step_family, time_rows[-1]["order_observed"]),
                "参照为半离散方程的精确解 e^{αL_hT}u₀，不含时间离散误差。",
            ]),
            ("数值稳定性", [
                "谱半径缩放值 ρ = %.6g（λ_max = ρ/dx²）。"
                % stability["spectral_radius_scaled"],
                "全谱放大因子最大值 %.10f（≤ 1 即无条件稳定）。"
                % stability["max_amplification"],
                "显式推进作为对照的极限 r ≤ %.6g。"
                % stability["explicit_r_limit"],
            ]),
            ("陡峭区与加密判据", [
                "陡峭区（曲率最大处）位置 x = %.6g m。"
                % fine.refinement_region_x,
                "该处特征长度 1/k 上有 %.4f 个网格点。"
                % fine.grid_points_per_scale,
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        images=[
            (os.path.join(out_dir, "field.png"),
             "图 1　最细网格上的数值解与解析解对比（观测点位于陡峭区中心）。"),
            (os.path.join(out_dir, "convergence.png"),
             "图 2　空间收敛研究：观测误差与理论阶参考线。"),
        ])

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_fem_solver")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_fem_solver 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_fem_solver 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
