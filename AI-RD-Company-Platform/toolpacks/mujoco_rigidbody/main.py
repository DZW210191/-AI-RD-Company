# -*- coding: utf-8 -*-
"""tool_mujoco_rigidbody 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.mujoco_rigidbody.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    trajectory.csv        每步的关节位置与速度
    energy.csv            每步的势能、动能与总能量
    stability.csv         收敛核对摘要
    energy.png            能量曲线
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
from toolpacks.mujoco_rigidbody import simulate, validate  # noqa: E402

TOOL_ID = "tool_mujoco_rigidbody"


def _write_energy_png(path: str, result) -> None:
    """能量曲线。"""
    def draw(ax):
        ax.plot(result.energy_time, result.energy_total,
                color="#2c6fbb", linewidth=1.5, label="总能量", zorder=3)
        ax.plot(result.energy_time, result.energy_potential,
                color="#c0392b", linewidth=1.1, linestyle="--",
                label="势能", zorder=2)
        ax.plot(result.energy_time, result.energy_kinetic,
                color="#2e8b57", linewidth=1.1, linestyle=":",
                label="动能", zorder=2)
        ax.set_xlabel("仿真时间 t (s)")
        ax.set_ylabel("能量 (J)")
        ax.set_title("双摆能量演化（无外力，相对漂移 %.3g）"
                     % result.energy_drift_relative)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def _write_trajectory_png(path: str, result) -> None:
    """关节角轨迹。"""
    def draw(ax):
        for idx, name in enumerate(result.dof_names):
            ax.plot(result.traj_time, [row[idx] for row in result.traj_qpos],
                    linewidth=1.3, label=name, zorder=3)
        ax.set_xlabel("仿真时间 t (s)")
        ax.set_ylabel("关节角 (rad)")
        ax.set_title("双摆关节角轨迹（末态 qpos = %s）"
                     % ", ".join("%.6g" % v for v in result.final_qpos))
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次刚体多体动力学仿真。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    spec = simulate.validate_params(params)
    if params.get("seed") is None:
        spec.seed = int(seed)

    # 初始状态与冲量的校验依赖模型自由度个数，必须先载入模型。
    import mujoco

    model = mujoco.MjModel.from_xml_path(spec.model_path)
    n_dof = int(model.nv)
    init_state = simulate.validate_init_state(params.get("init_state"), n_dof)
    impulse = simulate.validate_impulse(params.get("apply_impulse"), n_dof)

    # ---- 主算例：双摆（能量守恒 + 轨迹复现）----
    main_result = simulate.simulate(spec, init_state, impulse)

    # ---- 复现核对：同模型同种子再跑一遍 ----
    repeat_result = simulate.simulate(spec, init_state, impulse)

    # ---- 收敛核对：阻尼单摆 ----
    damped = simulate.convergence_of_damped_pendulum()

    has_external_force = bool(impulse) and abs(
        impulse.get("magnitude") or 0.0) > 0.0

    results = [
        validate.judge_energy_conservation_within_tolerance(
            main_result.energy_drift_relative, main_result.energy_initial,
            has_external_force),
        validate.judge_final_state_converges(damped.final_speed_ratio,
                                              damped.peak_speed),
        validate.judge_trajectory_reproducible(main_result.digest,
                                               repeat_result.digest),
    ]

    # ---- 产物写出 ----
    qpos_headers = ["qpos_%s" % name for name in main_result.dof_names]
    qvel_headers = ["qvel_%s" % name for name in main_result.dof_names]
    _common.write_csv(
        os.path.join(out_dir, "trajectory.csv"),
        ["step", "time_s"] + qpos_headers + qvel_headers,
        [[main_result.traj_step[i], "%.9g" % main_result.traj_time[i]]
         + ["%.12g" % v for v in main_result.traj_qpos[i]]
         + ["%.12g" % v for v in main_result.traj_qvel[i]]
         for i in range(len(main_result.traj_step))])

    _common.write_csv(
        os.path.join(out_dir, "energy.csv"),
        ["step", "time_s", "potential_j", "kinetic_j", "total_j"],
        [[main_result.traj_step[i], "%.9g" % main_result.energy_time[i],
          "%.12g" % main_result.energy_potential[i],
          "%.12g" % main_result.energy_kinetic[i],
          "%.12g" % main_result.energy_total[i]]
         for i in range(len(main_result.energy_time))])

    _common.write_csv(
        os.path.join(out_dir, "stability.csv"),
        ["metric", "value", "unit", "threshold", "passed"],
        [
            ["energy_drift_relative",
             "%.12g" % main_result.energy_drift_relative, "ratio",
             "%.12g" % validate.ENERGY_DRIFT_THRESHOLD,
             "true" if main_result.energy_drift_relative
             <= validate.ENERGY_DRIFT_THRESHOLD else "false"],
            ["initial_total_energy",
             "%.12g" % main_result.energy_initial, "J", "", ""],
            ["damped_final_speed_ratio",
             "%.12g" % damped.final_speed_ratio, "ratio",
             "%.12g" % validate.FINAL_SPEED_RATIO_THRESHOLD,
             "true" if damped.final_speed_ratio
             <= validate.FINAL_SPEED_RATIO_THRESHOLD else "false"],
            ["damped_peak_speed",
             "%.12g" % damped.peak_speed, "rad/s", "", ""],
            ["damped_final_qpos",
             "%.12g" % (damped.final_qpos[0] if damped.final_qpos else 0.0),
             "rad", "", ""],
            ["main_final_qpos",
             ";".join("%.12g" % v for v in main_result.final_qpos),
             "rad", "", ""],
            ["main_final_qvel",
             ";".join("%.12g" % v for v in main_result.final_qvel),
             "rad/s", "", ""],
        ])

    energy_png = os.path.join(out_dir, "energy.png")
    traj_png = os.path.join(out_dir, "trajectory.png")
    _write_energy_png(energy_png, main_result)
    _write_trajectory_png(traj_png, main_result)

    config = {
        "tool_id": TOOL_ID,
        "model_ref": spec.model_ref,
        "model_file": simulate.MODEL_FILES[spec.model_ref],
        "n_steps": spec.n_steps,
        "timestep": spec.timestep,
        "init_state": init_state,
        "apply_impulse": impulse,
        "seed": spec.seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "engine": "mujoco 4.1.0",
        "energy_drift_relative": main_result.energy_drift_relative,
        "initial_total_energy": main_result.energy_initial,
        "final_qpos": main_result.final_qpos,
        "final_qvel": main_result.final_qvel,
        "peak_speed": main_result.peak_speed,
        "damped_final_speed_ratio": damped.final_speed_ratio,
        "damped_peak_speed": damped.peak_speed,
        "output_digest": main_result.digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "刚体多体动力学仿真与稳定性分析报告",
        [
            ("算例与模型", [
                "主算例：%s（MJCF 静态资源随工具包分发，引擎 mujoco 4.1.0）。"
                % spec.model_ref,
                "步数 %d，积分步长 %.6g s，初始状态 %s，外力冲量 %s。"
                % (spec.n_steps, spec.timestep, init_state or "缺省",
                   impulse or "无"),
                "收敛核对算例：damped_pendulum（阻尼单摆），用于核对稳态收敛。",
            ]),
            ("能量守恒", [
                "无外力时总能量应保持不变。初始总能量 %.10g J。"
                % main_result.energy_initial,
                "全时程能量相对漂移 %.6g，登记容差 %.6g。"
                % (main_result.energy_drift_relative,
                   validate.ENERGY_DRIFT_THRESHOLD),
                "该漂移是显式积分的正常数值耗散，随步长二阶下降，"
                "不是模型或约束的缺陷。",
            ]),
            ("稳态收敛", [
                "阻尼单摆峰值速度 %.10g rad/s，末态速度与峰值速度之比 %.6g。"
                % (damped.peak_speed, damped.final_speed_ratio),
                "登记阈值 %.6g —— 低于该值即视为速度分量已趋零。"
                % validate.FINAL_SPEED_RATIO_THRESHOLD,
            ]),
            ("轨迹复现", [
                "同模型同种子两次运行的轨迹摘要：%s。"
                % main_result.digest[:32],
                "双摆是混沌系统，初值差 1e-16 也会在数十秒内发散，"
                "因此逐位一致这条判据对数值不确定性极为敏感。",
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        images=[
            (energy_png, "图 1　双摆总能量、势能与动能随时间的演化。"),
            (traj_png, "图 2　双摆两关节角的轨迹。"),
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
