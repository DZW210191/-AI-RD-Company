# -*- coding: utf-8 -*-
"""tool_fixed_point_frontend 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.fixed_point.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    error_breakdown.csv  各级误差贡献分解
    spectrum.csv         输出信号功率谱
    snr_curve.csv        位宽 — 信噪比曲线
    config.json          参数与判定结果
    validation.json      校验结果条目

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
from toolpacks.fixed_point import simulate, validate  # noqa: E402

# 复算用的样本量下限。低于这个量级误差功率的估计噪声过大，
# 闭合判据会在边界上抖动。
MIN_SAMPLES = 65536


def _write_csv(path: str, header, rows) -> None:
    _common.write_csv(path, header, rows)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次定点前端仿真。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    stages_raw = params.get("stages") or []
    stages = simulate.validate_stages(stages_raw)
    bit_width = int(params.get("bit_width") or 16)
    scaling = str(params.get("scaling_scheme") or "power_of_two").lower()
    test_signal = str(params.get("test_signal") or "uniform_random").lower()
    n_samples = int(params.get("n_samples") or MIN_SAMPLES)
    seed = int(params.get("seed", seed))

    if n_samples < MIN_SAMPLES:
        raise ValueError("n_samples 不得低于 %d" % MIN_SAMPLES)
    if scaling not in simulate.SCALING_SCHEMES:
        raise ValueError("未登记的缩放方案: " + scaling)
    if test_signal not in simulate.TEST_SIGNALS:
        raise ValueError("未登记的测试信号: " + test_signal)

    result = simulate.simulate_cascade(stages, bit_width, scaling,
                                       test_signal, n_samples, seed)

    # 解析 ENBW：各级抽取滤波器的 ENBW 之积。
    analytic_enbw = 1.0
    for stage in stages:
        if stage["type"] == "decimator":
            h = simulate.decimation_filter(stage["order"], stage["decimation"])
            analytic_enbw *= simulate.enbw_of(h)

    # 位宽扫描曲线。
    curve = simulate.snr_vs_bit_width(stages, scaling, test_signal,
                                       n_samples, seed)

    # L1 逐位一致：同种子两次运行。
    repeat = simulate.simulate_cascade(stages, bit_width, scaling,
                                       test_signal, n_samples, seed)

    # 输出信号的功率谱。
    rng = simulate.rng_for(seed)
    x = simulate.make_signal(test_signal, n_samples, rng)
    spectrum = simulate.power_spectrum(x)

    results = [
        validate.judge_closure(result),
        validate.judge_quantization_noise(result),
        validate.judge_enbw(result, analytic_enbw),
        validate.judge_bit_width_consistency(result, bit_width),
        validate.judge_snr_monotonic(result),
        validate.judge_reproducibility(result.digest, repeat.digest),
    ]

    # ---- 产物写出 ----
    _write_csv(os.path.join(out_dir, "error_breakdown.csv"),
               ["stage_index", "stage_type", "bit_width", "scaling",
                "rounding", "error_power", "analytic_error_power",
                "error_bias", "snr_db"],
               [[s.index, s.stage_type, s.bit_width, s.scaling, s.rounding,
                 s.error_power, s.analytic_error_power, s.error_bias, s.snr_db]
                for s in result.stages])

    _write_csv(os.path.join(out_dir, "spectrum.csv"),
               ["normalized_freq", "power_density"],
               [[f, p] for f, p in spectrum])

    _write_csv(os.path.join(out_dir, "snr_curve.csv"),
               ["bit_width", "snr_db"],
               [[w, snr] for w, snr in curve])

    config = {
        "tool_id": "tool_fixed_point_frontend",
        "stages": stages,
        "bit_width": bit_width,
        "scaling_scheme": scaling,
        "test_signal": test_signal,
        "n_samples": n_samples,
        "seed": seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "signal_power": result.signal_power,
        "total_error_power": result.total_error_power,
        "contribution_sum": result.contribution_sum,
        "analytic_total": result.analytic_total,
        "snr_db": result.snr_db,
        "enbw": result.enbw,
        "analytic_enbw": analytic_enbw,
        "output_digest": result.digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_fixed_point_frontend")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_fixed_point_frontend 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_fixed_point_frontend 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
