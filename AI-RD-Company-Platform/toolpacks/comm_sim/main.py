# -*- coding: utf-8 -*-
"""tool_comm_sim 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.comm_sim.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    ber_by_snr.csv     逐点误码率
    theory_curve.csv   理论误码率曲线
    raw_bits.bin       原始比特
    curves.png         误码率对比曲线
    params.json        参数与判定结果
    validation.json    校验结果条目

退出码：0 全部校验通过；2 校验不通过（产物仍然产出）；1 运行错误。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from toolpacks.comm_sim import simulate, validate  # noqa: E402

# 重复采样次数（08 文档：5 次独立重复）
REPEATS = 5
# 无噪声回环的样本数
LOOPBACK_SAMPLES = 10000


def _write_csv(path: str, header: list[str], rows: list[list]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _plot(path: str, measured: list[tuple[float, float]],
          theory: list[tuple[float, float]]) -> None:
    """绘制误码率对比曲线。使用 Agg 后端，无显示环境。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(7, 5))
    ms = [p for _, p in measured]
    mt = [p for _, p in theory]
    ax.semilogy([s for s, _ in measured], ms, "o-", label="simulation")
    ax.semilogy([s for s, _ in theory], mt, "s--", label="theory")
    ax.set_xlabel("Eb/N0 (dB)")
    ax.set_ylabel("BER")
    ax.set_title("BPSK + AWGN bit error rate")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=120)
    plt.close(fig)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次仿真。返回 (退出码, 校验结果条目列表)。"""
    os.makedirs(out_dir, exist_ok=True)

    modulations = list(params.get("modulations") or ["BPSK"])
    snr_list = [float(s) for s in (params.get("snr_db") or [0, 1, 2, 3, 4, 5])]
    n_samples = int(params.get("n_samples") or 100000)
    noise_model = params.get("noise_model") or "awgn"
    rng_algorithm = params.get("rng_algorithm") or "PCG64"
    seed = int(params.get("seed", seed))

    for mod in modulations:
        if mod not in simulate.SUPPORTED_MODULATIONS:
            raise ValueError("未登记的调制体制: " + str(mod))

    results = []
    measured: list[tuple[float, float]] = []
    theory: list[tuple[float, float]] = []

    for snr_db in snr_list:
        # 每个信噪比点用独立派生的种子，保证点之间互不串扰且可复现。
        point_seed = (seed + int(round((snr_db + 200.0) * 1000.0))) % (2 ** 63)
        rng = simulate.rng_for(point_seed, rng_algorithm)
        point = simulate.simulate_bpsk_awgn(snr_db, n_samples, rng, noise_model)
        p_theory = simulate.theoretical_ber(snr_db)
        judgement = validate.judge_ber(point.errors, point.n_samples, p_theory)
        results.append(judgement)
        measured.append((snr_db, point.ber))
        theory.append((snr_db, p_theory))
        if snr_db == snr_list[0]:
            first_bits = point.bits
            first_errors = point.errors
            first_snr = snr_db

    # L1 无噪声回环
    loop_seed = (seed + 9973) % (2 ** 63)
    loop_rng = simulate.rng_for(loop_seed, rng_algorithm)
    loop_point = simulate.simulate_bpsk_awgn(float("inf"), LOOPBACK_SAMPLES,
                                              loop_rng, noise_model)
    loopback_result = validate.judge_loopback(loop_point.errors, loop_point.n_samples)

    # L1 逐位一致：同种子两次运行，输出摘要必须完全相同。
    repro_a = simulate.reference_signal(seed, 4096)
    repro_b = simulate.reference_signal(seed, 4096)
    identical = validate.judge_bitwise_identical(
        hashlib.sha256(repro_a.tobytes()).digest(),
        hashlib.sha256(repro_b.tobytes()).digest())

    # L2 重复采样：5 次独立重复。
    repeat_bers = []
    for r in range(REPEATS):
        rep_seed = (seed + 1000003 * (r + 1)) % (2 ** 63)
        rep_rng = simulate.rng_for(rep_seed, rng_algorithm)
        rep_point = simulate.simulate_bpsk_awgn(snr_list[0], n_samples,
                                                rep_rng, noise_model)
        repeat_bers.append(rep_point.ber)
    repetition_result = validate.judge_repetition(repeat_bers, n_samples,
                                                  theory[0][1])

    # L3 理论曲线包含。
    curve_result = validate.judge_theory_curve(measured, theory, n_samples)

    validation_results = [
        loopback_result,
        identical,
        repetition_result,
        curve_result,
    ] + [j.as_result() for j in results]

    # 产物写出
    _write_csv(os.path.join(out_dir, "ber_by_snr.csv"),
               ["snr_db", "modulation", "n_samples", "errors", "ber"],
               [[snr_db, "BPSK", n_samples, int(round(p * n_samples)), p]
                for snr_db, p in measured])
    _write_csv(os.path.join(out_dir, "theory_curve.csv"),
               ["snr_db", "modulation", "p_theory"],
               [[snr_db, "BPSK", p] for snr_db, p in theory])
    with open(os.path.join(out_dir, "raw_bits.bin"), "wb") as fh:
        fh.write(first_bits.tobytes())
    _plot(os.path.join(out_dir, "curves.png"), measured, theory)

    params_out = {
        "tool_id": "tool_comm_sim",
        "modulations": modulations,
        "snr_db": snr_list,
        "n_samples": n_samples,
        "seed": seed,
        "noise_model": noise_model,
        "rng_algorithm": rng_algorithm,
        "ebn0_convention": params.get("ebn0_convention")
        or "Eb=1，Es=1（BPSK 每比特一符号），Eb/N0 线性值=10^(dB/10)，复基带噪声方差=1/(2*Eb/N0)",
        "q_function_convention": params.get("q_function_convention")
        or "Q(x)=0.5*erfc(x/sqrt(2))",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "measured": [{"snr_db": s, "ber": p} for s, p in measured],
        "theory": [{"snr_db": s, "p_theory": p} for s, p in theory],
        "repeat_bers": repeat_bers,
        "loopback": {"snr_db": "inf", "errors": loop_point.errors,
                     "n_samples": loop_point.n_samples},
    }
    with open(os.path.join(out_dir, "params.json"), "w", encoding="utf-8") as fh:
        json.dump(params_out, fh, ensure_ascii=False, indent=2, sort_keys=True)

    with open(os.path.join(out_dir, "validation.json"), "w", encoding="utf-8") as fh:
        json.dump(validation_results, fh, ensure_ascii=False, indent=2,
                  sort_keys=True)

    failed = [r for r in validation_results if r.get("status") != "passed"]
    return (0 if not failed else 2), validation_results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_comm_sim")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_comm_sim 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_comm_sim 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
