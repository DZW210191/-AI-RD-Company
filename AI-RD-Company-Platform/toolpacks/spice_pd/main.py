# -*- coding: utf-8 -*-
"""tool_spice_pd 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.spice_pd.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    impedance_curve.csv    频率 — 阻抗曲线（平面 / 去耦 / 总阻抗）
    eye_margin.csv         纹波、眼图裕量与目标阻抗达标率
    sensitivity_rank.csv   去耦支路灵敏度排序
    loop_sweep.csv         平面回路电感扫描（单调性判据的物理依据）
    capacitance_sweep.csv  去耦总容值扫描（给出容值区间结论）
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

from toolpacks import _common  # noqa: E402
from toolpacks.spice_pd import simulate, validate  # noqa: E402

# 缺省的电源域几何：100 mm × 100 mm 的电源平面。
DEFAULT_WIDTH_M = 0.1
DEFAULT_LENGTH_M = 0.1

# 缺省的连接阻抗（封装焊盘与过孔到平面的连接）。
DEFAULT_CONNECTION_OHM = 0.01

# 缺省的平面回路电感（供电路径：平面 + 过孔 + 焊盘）。
DEFAULT_PLANE_LOOP_H = 5e-9

# 缺省的允许纹波上限（峰峰值）。
DEFAULT_RIPPLE_LIMIT_V = 0.05

# 缺省扫描点数。
DEFAULT_POINTS = 1024


def _write_csv(path: str, header, rows) -> None:
    _common.write_csv(path, header, rows)


def _write_impedance_png(path: str, result, bare) -> None:
    """阻抗曲线图。登记册要求「阻抗与眼图 PNG」。"""
    def draw(ax):
        import numpy as np
        freq = np.asarray(result.freq_hz, dtype=np.float64)
        bare_freq = np.asarray(bare.freq_hz, dtype=np.float64)
        ax.loglog(freq, np.abs(result.path_only),
                  label="供电路径阻抗", linewidth=1.4)
        ax.loglog(freq, np.abs(result.impedance),
                  label="总传递阻抗（含去耦）", linewidth=1.8)
        ax.loglog(bare_freq, np.abs(bare.impedance),
                  label="总传递阻抗（无去耦）", linewidth=1.4, linestyle="--")
        ax.axvline(result.peak_frequency(), color="#c0392b",
                   linestyle=":", linewidth=1.2)
        ax.annotate("峰值 %.4g Ω @ %.4g Hz"
                    % (result.peak_magnitude(), result.peak_frequency()),
                    xy=(result.peak_frequency(), result.peak_magnitude()),
                    xytext=(8, 10), textcoords="offset points",
                    fontsize=9, color="#c0392b")
        ax.set_xlabel("频率 (Hz)")
        ax.set_ylabel("阻抗模 (Ω)")
        ax.set_title("电源域阻抗曲线")
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def _write_eye_png(path: str, waveform, margin, limit_v: float) -> None:
    """眼图（纹波波形）图。"""
    def draw(ax):
        import numpy as np
        wave = np.asarray(waveform, dtype=np.float64)
        if wave.size:
            peak = float(np.max(np.abs(wave)))
            scale = margin.ripple_v if peak > 0 else 1.0
            wave = wave / peak * scale
            ax.plot(np.arange(wave.size), wave, linewidth=0.7,
                    color="#2c6fbb")
        ax.axhline(limit_v / 2.0, color="#c0392b", linestyle="--",
                   linewidth=1.0)
        ax.axhline(-limit_v / 2.0, color="#c0392b", linestyle="--",
                   linewidth=1.0)
        ax.set_xlabel("采样点")
        ax.set_ylabel("纹波 (V)")
        ax.set_title("供电纹波波形与纹波上限 ±%.4g V" % (limit_v / 2.0))
        ax.grid(True, alpha=0.3)
    _common.write_png(path, draw)


def _write_system_diagram(path: str, network, width_m: float,
                          length_m: float, plane_loop_h: float,
                          connection_ohm: float) -> None:
    """可编辑系统图（SVG）。

    登记册把「可编辑系统图」列为产出产物类型。SVG 是矢量可编辑
    格式 —— 用文本写出来，不依赖绘图库，任何编辑器都能改。
    """
    caps = [c for c in network.caps if c.enabled]
    box_w = 260
    row_h = 46
    width = 720
    height = 200 + row_h * max(len(caps), 1)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
        'viewBox="0 0 %d %d">' % (width, height, width, height),
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<text x="24" y="34" font-family="Microsoft YaHei, sans-serif" '
        'font-size="18" fill="#1a1a1a">电源域等效系统图</text>',
        '<text x="24" y="58" font-family="Microsoft YaHei, sans-serif" '
        'font-size="12" fill="#555555">平面 %.0f mm × %.0f mm，'
        '连接阻抗 %.4g Ω，平面回路电感 %.4g H</text>'
        % (width_m * 1000, length_m * 1000, connection_ohm, plane_loop_h),
    ]

    # 电源节点
    parts.append('<rect x="24" y="96" width="150" height="56" rx="6" '
                 'fill="#e8f0fe" stroke="#2c6fbb" stroke-width="1.4"/>')
    parts.append('<text x="99" y="120" text-anchor="middle" '
                 'font-family="Microsoft YaHei, sans-serif" font-size="13" '
                 'fill="#1a1a1a">供电路径</text>')
    parts.append('<text x="99" y="140" text-anchor="middle" '
                 'font-family="Microsoft YaHei, sans-serif" font-size="11" '
                 'fill="#555555">R=%s  L=%s</text>'
                 % (_fmt_ohm(connection_ohm), _fmt_h(plane_loop_h)))

    # 平面
    parts.append('<rect x="264" y="96" width="190" height="56" rx="6" '
                 'fill="#f2f7ec" stroke="#4a7c1f" stroke-width="1.4"/>')
    parts.append('<text x="359" y="120" text-anchor="middle" '
                 'font-family="Microsoft YaHei, sans-serif" font-size="13" '
                 'fill="#1a1a1a">电源平面</text>')
    parts.append('<text x="359" y="140" text-anchor="middle" '
                 'font-family="Microsoft YaHei, sans-serif" font-size="11" '
                 'fill="#555555">对地电容 C_plane</text>')

    # 负载
    parts.append('<rect x="544" y="96" width="150" height="56" rx="6" '
                 'fill="#fdecea" stroke="#c0392b" stroke-width="1.4"/>')
    parts.append('<text x="619" y="120" text-anchor="middle" '
                 'font-family="Microsoft YaHei, sans-serif" font-size="13" '
                 'fill="#1a1a1a">负载</text>')
    parts.append('<text x="619" y="140" text-anchor="middle" '
                 'font-family="Microsoft YaHei, sans-serif" font-size="11" '
                 'fill="#555555">电流源</text>')

    for y, x1, x2 in ((124, 174, 264), (124, 454, 544)):
        parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" '
                     'stroke="#555555" stroke-width="1.4"/>'
                     % (x1, y, x2, y))

    # 去耦支路
    parts.append('<text x="24" y="%d" font-family="Microsoft YaHei, '
                 'sans-serif" font-size="13" fill="#1a1a1a">去耦网络'
                 '</text>' % (196 + row_h // 2))
    y = 214
    for cap in caps:
        parts.append('<rect x="24" y="%d" width="670" height="%d" rx="5" '
                     'fill="#fafafa" stroke="#999999" stroke-width="1"/>'
                     % (y, row_h - 8))
        parts.append('<text x="38" y="%d" font-family="Microsoft YaHei, '
                     'sans-serif" font-size="12" fill="#1a1a1a">%s</text>'
                     % (y + 22, cap.name))
        parts.append('<text x="150" y="%d" font-family="Microsoft YaHei, '
                     'sans-serif" font-size="11" fill="#555555">'
                     'C=%s  ESL=%s  ESR=%s  SRF=%s</text>'
                     % (y + 22, _fmt_f(cap.capacitance_f), _fmt_h(cap.esl_h),
                        _fmt_ohm(cap.esr_ohm), _fmt_hz(cap.srf_hz())))
        y += row_h

    parts.append('</svg>')
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(parts))


def _fmt_ohm(value: float) -> str:
    if value >= 1e-3:
        return "%.4g mΩ" % (value * 1e3)
    return "%.4g µΩ" % (value * 1e6)


def _fmt_h(value: float) -> str:
    if value >= 1e-6:
        return "%.4g µH" % (value * 1e6)
    if value >= 1e-9:
        return "%.4g nH" % (value * 1e9)
    return "%.4g pH" % (value * 1e12)


def _fmt_f(value: float) -> str:
    if value >= 1e-6:
        return "%.4g µF" % (value * 1e6)
    if value >= 1e-9:
        return "%.4g nF" % (value * 1e9)
    return "%.4g pF" % (value * 1e12)


def _fmt_hz(value: float) -> str:
    if value >= 1e6:
        return "%.4g MHz" % (value / 1e6)
    if value >= 1e3:
        return "%.4g kHz" % (value / 1e3)
    return "%.4g Hz" % value


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次电源域分析。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    stackup = simulate.validate_stackup(params.get("stackup"))
    network = simulate.validate_decoupling(
        params.get("decoupling"),
        loop_inductance_h=float(params.get("loop_inductance_h") or 0.0))
    load = simulate.validate_load(params.get("load_ref") or params.get("load"))
    width_m = float(params.get("width_m") or DEFAULT_WIDTH_M)
    length_m = float(params.get("length_m") or DEFAULT_LENGTH_M)
    connection_ohm = float(
        params.get("connection_ohm")
        if params.get("connection_ohm") is not None
        else DEFAULT_CONNECTION_OHM)
    plane_loop_h = float(
        params.get("plane_loop_inductance_h")
        if params.get("plane_loop_inductance_h") is not None
        else DEFAULT_PLANE_LOOP_H)
    ripple_limit = float(params.get("ripple_limit_v") or DEFAULT_RIPPLE_LIMIT_V)
    freq_range = simulate.validate_freq_range(params.get("freq_range"),
                                              DEFAULT_POINTS)
    seed = int(params.get("seed", seed))

    result = simulate.analyze(stackup, network, load, width_m, length_m,
                              connection_ohm, plane_loop_h, freq_range)
    margin = simulate.eye_margin(result, load, ripple_limit)

    # 无去耦时的峰值阻抗 —— 改善幅度的分母。
    bare_network = simulate.DecouplingNetwork(
        caps=[simulate.DecouplingCap(name=c.name,
                                     capacitance_f=c.capacitance_f,
                                     esl_h=c.esl_h, esr_ohm=c.esr_ohm,
                                     enabled=False)
              for c in network.caps],
        loop_inductance_h=network.loop_inductance_h)
    bare = simulate.analyze(stackup, bare_network, load, width_m, length_m,
                            connection_ohm, plane_loop_h, freq_range)
    bare_peak = bare.peak_magnitude()

    scan_rows = simulate.sensitivity_scan(stackup, network, load, width_m,
                                          length_m, connection_ohm, plane_loop_h,
                                          freq_range)
    loop_rows = simulate.path_inductance_sweep(stackup, network, load, width_m,
                                               length_m, connection_ohm,
                                               plane_loop_h, freq_range)
    cap_rows = simulate.capacitance_sweep(stackup, network, load, width_m,
                                          length_m, connection_ohm, plane_loop_h,
                                          freq_range)

    # 同种子复算一次：L1 逐位一致。
    repeat = simulate.analyze(stackup, network, load, width_m, length_m,
                              connection_ohm, plane_loop_h, freq_range)

    # 由产物表独立复算峰值与纹波。
    table_peak = 0.0
    for f, z in zip(result.freq_hz, result.impedance):
        table_peak = max(table_peak, float(abs(z)))
    table_ripple = 2.0 * load.current_a * table_peak

    results = [
        validate.judge_input_model(stackup, network, load, width_m, length_m,
                                   connection_ohm),
        validate.judge_band_coverage(freq_range),
        validate.judge_rc_analytic_agreement(network, freq_range),
        validate.judge_srf_location(network),
        validate.judge_plane_dc_resistance(stackup, width_m, length_m,
                                          connection_ohm),
        validate.judge_resonance_matches_closed_form(loop_rows),
        validate.judge_decoupling_improvement(result.peak_magnitude(),
                                              bare_peak),
        validate.judge_scan_monotonic(loop_rows),
        validate.judge_output_recomputation(result.peak_magnitude(),
                                            table_peak),
        validate.judge_ripple_recomputation(margin.ripple_v, table_ripple),
        validate.judge_reproducibility(result.digest, repeat.digest),
    ]

    # ---- 产物写出 ----
    rows = []
    for i, f in enumerate(result.freq_hz):
        rows.append([
            float(f),
            float(abs(result.path_only[i])),
            float(abs(result.decoupling_impedance[i])),
            float(abs(result.impedance[i])),
            float(result.impedance[i].real),
            float(result.impedance[i].imag),
        ])
    _write_csv(os.path.join(out_dir, "impedance_curve.csv"),
               ["freq_hz", "path_abs_ohm", "decoupling_abs_ohm",
                "total_abs_ohm", "total_real_ohm", "total_imag_ohm"], rows)

    _write_csv(os.path.join(out_dir, "eye_margin.csv"),
               ["metric", "value", "unit"],
               [["peak_impedance", result.peak_magnitude(), "ohm"],
                ["peak_frequency", margin.frequency_hz, "hz"],
                ["ripple", margin.ripple_v, "V"],
                ["ripple_limit", margin.ripple_limit_v, "V"],
                ["margin", margin.margin_v, "V"],
                ["margin_ratio", margin.margin_ratio, "1"],
                ["target_impedance", margin.target_impedance_ohm, "ohm"],
                ["compliance_fraction",
                 result.compliance_fraction(margin.target_impedance_ohm), "1"],
                ["peak_impedance_without_decoupling", bare_peak, "ohm"]])

    _write_csv(os.path.join(out_dir, "sensitivity_rank.csv"),
               ["rank", "name", "capacitance_nf", "esl_nh", "esr_mohm",
                "srf_mhz", "peak_with_ohm", "peak_without_ohm",
                "improvement_ratio"],
               [[r["rank"], r["name"], r["capacitance_nf"], r["esl_nh"],
                 r["esr_mohm"], r["srf_mhz"], r["peak_with_ohm"],
                 r["peak_without_ohm"], r["improvement_ratio"]]
                for r in scan_rows])

    _write_csv(os.path.join(out_dir, "loop_sweep.csv"),
               ["factor", "path_inductance_h", "peak_impedance_ohm",
                "peak_frequency_hz", "bare_peak_impedance_ohm",
                "bare_peak_frequency_hz", "analytic_resonance_hz",
                "analytic_peak_ohm"],
               [[r["factor"], r["path_inductance_h"], r["peak_impedance_ohm"],
                 r["peak_frequency_hz"], r["bare_peak_impedance_ohm"],
                 r["bare_peak_frequency_hz"], r["analytic_resonance_hz"],
                 r["analytic_peak_ohm"]]
                for r in loop_rows])

    _write_csv(os.path.join(out_dir, "capacitance_sweep.csv"),
               ["scale_factor", "total_capacitance_nf", "peak_impedance_ohm",
                "peak_frequency_hz"],
               [[r["scale_factor"], r["total_capacitance_nf"],
                 r["peak_impedance_ohm"], r["peak_frequency_hz"]]
                for r in cap_rows])

    summary = simulate.summarize(result, margin, scan_rows, bare_peak,
                                 loop_rows, cap_rows)
    summary["digest"] = simulate.digest_of(summary)

    # ---- 图与系统图 ----
    _write_impedance_png(os.path.join(out_dir, "impedance_curve.png"),
                          result, bare)
    waveform = simulate.eye_waveform(result, load, 2048, seed)
    _write_eye_png(os.path.join(out_dir, "eye_margin.png"), waveform, margin,
                   ripple_limit)
    _write_system_diagram(os.path.join(out_dir, "system_diagram.svg"),
                           network, width_m, length_m, plane_loop_h,
                           connection_ohm)

    config = {
        "tool_id": "tool_spice_pd",
        "stackup": [{"name": layer.name,
                     "thickness_m": layer.thickness_m,
                     "eps_r": layer.eps_r,
                     "tan_d": layer.tan_d} for layer in stackup.layers],
        "decoupling": [{"name": cap.name,
                        "capacitance_f": cap.capacitance_f,
                        "esl_h": cap.esl_h,
                        "esr_ohm": cap.esr_ohm,
                        "enabled": cap.enabled} for cap in network.caps],
        "loop_inductance_h": network.loop_inductance_h,
        "load": {"model": load.model, "current_a": load.current_a,
                 "load_ohm": load.load_ohm, "noise_a": load.noise_a},
        "width_m": width_m,
        "length_m": length_m,
        "connection_ohm": connection_ohm,
        "plane_loop_inductance_h": plane_loop_h,
        "ripple_limit_v": ripple_limit,
        "freq_range": {"f_min": freq_range.f_min, "f_max": freq_range.f_max,
                       "points": freq_range.points},
        "seed": seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "summary": summary,
        "output_digest": result.digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "电源域阻抗与去耦网络分析报告",
        [
            ("分析对象", [
                "叠层：%d 层介质，总厚度 %.6g m，有效介电常数 %.4g。"
                % (len(stackup.layers), stackup.thickness(),
                   stackup.eps_r()),
                "平面几何：%.4g m × %.4g m，连接阻抗 %.6g Ω，"
                "平面回路电感 %.6g H。"
                % (width_m, length_m, connection_ohm, plane_loop_h),
                "去耦网络：%d 支路（%d 支启用），回路电感 %.6g H。"
                % (len(network.caps),
                   sum(1 for c in network.caps if c.enabled),
                   network.loop_inductance_h),
                "负载：%s 模型，峰值电流 %.6g A。"
                % (load.model, load.current_a),
            ]),
            ("阻抗与裕量结论", [
                "扫描频段 %.4g ~ %.4g Hz，共 %d 点。"
                % (freq_range.f_min, freq_range.f_max, freq_range.points),
                "峰值阻抗 %.6g Ω，出现在 %.6g Hz。"
                % (result.peak_magnitude(), margin.frequency_hz),
                "供电纹波（峰峰值）%.6g V，上限 %.6g V，裕量 %.6g V，"
                "裕量比率 %.4f。"
                % (margin.ripple_v, margin.ripple_limit_v, margin.margin_v,
                   margin.margin_ratio),
                "目标阻抗 %.6g Ω，达标频段占比 %.4f。"
                % (margin.target_impedance_ohm,
                   result.compliance_fraction(margin.target_impedance_ohm)),
                "去掉全部去耦后峰值阻抗 %.6g Ω —— 去耦带来的改善见下表。"
                % bare_peak,
            ]),
            ("去耦灵敏度排序", [
                "第 %d 位：%s（SRF %.4g MHz，改善比 %.4f）。"
                % (r["rank"], r["name"], r["srf_mhz"], r["improvement_ratio"])
                for r in scan_rows
            ]),
            ("供电路径电感扫描", [
                "路径电感 %.4g H：峰值阻抗 %.6g Ω，抗谐振频率 %.6g Hz，"
                "闭式解 %.6g Hz，闭式峰值 %.6g Ω。"
                % (r["path_inductance_h"], r["peak_impedance_ohm"],
                   r["bare_peak_frequency_hz"], r["analytic_resonance_hz"],
                   r["analytic_peak_ohm"])
                for r in loop_rows
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ])

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_spice_pd")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_spice_pd 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_spice_pd 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
