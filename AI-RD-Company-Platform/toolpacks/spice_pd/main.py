# -*- coding: utf-8 -*-
"""tool_spice_pd 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.spice_pd.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    impedance_curve.csv    交付扫描数据（去耦前后对比 + 目标阻抗判定）
    impedance_curve.png    阻抗曲线图（去耦前后 + 目标阻抗线）
    report.md              中文分析报告（Markdown，内嵌曲线图引用）
    model.json             输入模型文件（工程口径全量参数）
    run.log                运行日志
    eye_margin.csv         纹波、眼图裕量与目标阻抗达标率
    sensitivity_rank.csv   去耦支路灵敏度排序
    loop_sweep.csv         平面回路电感扫描（单调性判据的物理依据）
    capacitance_sweep.csv  去耦总容值扫描（给出容值区间结论）
    report.docx            分析报告（DOCX 版，登记册要求的产物类型）
    system_diagram.svg     可编辑系统图
    config.json            参数与判定结果
    validation.json        校验结果条目

退出码：0 全部校验通过；2 校验不通过（产物仍然产出）；1 运行错误。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from toolpacks import _common  # noqa: E402
from toolpacks.spice_pd import normalize, simulate, validate  # noqa: E402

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

# 交付扫描的缺省点数与频段。需求没给交付频段时用它。
DEFAULT_DELIVERY_POINTS = 200
DEFAULT_DELIVERY_F_MIN_HZ = 1e7
DEFAULT_DELIVERY_F_MAX_HZ = 2e9


def _write_csv(path: str, header, rows) -> None:
    _common.write_csv(path, header, rows)


def _delivery_grid(params: dict) -> tuple[list[float], int]:
    """交付扫描的频点序列与点数。

    需求给的是「严格递增的对数点，端点计入」。频点由需求给定，
    不从计算域插值 —— 交付表上的每一行都是在那个频点上**直接计算**
    出来的阻抗。

    交付频段取 `delivery_freq_range`；没单独给时取 `freq_range` ——
    需求侧写的那个频段就是「交付物要覆盖哪一段」。计算域是另一回事
    （见 `_compute_freq_range`），由工具内部按登记频段推导。
    """
    raw = params.get("delivery_freq_range") or params.get("freq_range") or {}
    f_min = float(raw.get("f_min") or DEFAULT_DELIVERY_F_MIN_HZ)
    f_max = float(raw.get("f_max") or DEFAULT_DELIVERY_F_MAX_HZ)
    points = int(raw.get("points") or DEFAULT_DELIVERY_POINTS)
    if f_max <= f_min:
        f_min, f_max = DEFAULT_DELIVERY_F_MIN_HZ, DEFAULT_DELIVERY_F_MAX_HZ
    if points < 2:
        points = DEFAULT_DELIVERY_POINTS
    import math

    grid = [f_min * (f_max / f_min) ** (i / (points - 1))
            for i in range(points)]
    return grid, points


def _target_impedance(params: dict, freq_hz: list[float]) -> list[float]:
    """目标阻抗 Ztarget(f) = Rtarget/(2πfC)。

    需求给的是频率相关量。与工具内部「纹波上限/(2I)」那套常数口径
    不是一回事，交付 CSV 的 target_z_ohm 列用的是这一支。
    """
    import math

    r_target = float(params.get("target_r_ohm") or 0.0)
    c_target = float(params.get("target_c_f") or 0.0)
    if r_target <= 0 or c_target <= 0:
        return [0.0 for _ in freq_hz]
    return [r_target / (2.0 * math.pi * f * c_target) for f in freq_hz]


def _resonance_report(result) -> list[dict]:
    """识别曲线上的抗谐振点。

    抗谐振是总导纳虚部过零的地方 —— 那里 |Z| 发散。逐段扫描导纳虚部
    的符号变化，插值出过零点，再取该点附近 |Z| 的峰值。

    识别不出来时返回空列表（不是所有频段都有抗谐振）。
    """
    import numpy as np

    freq = np.asarray(result.freq_hz, dtype=np.float64)
    imag = np.imag(result.admittance)
    mag = np.abs(result.impedance)
    out: list[dict] = []
    for i in range(freq.size - 1):
        a, b = imag[i], imag[i + 1]
        if not (a < 0.0 <= b):
            continue
        if b == a:
            f0 = float(freq[i])
        else:
            f0 = float(freq[i] + (freq[i + 1] - freq[i]) * (-a) / (b - a))
        lo = max(i - 3, 0)
        hi = min(i + 4, freq.size)
        idx = lo + int(np.argmax(mag[lo:hi]))
        out.append({
            "frequency_hz": f0,
            "peak_frequency_hz": float(freq[idx]),
            "peak_impedance_ohm": float(mag[idx]),
        })
    return out


def _phase_deg(z: complex) -> float:
    """阻抗相角（度）。"""
    import math

    return math.degrees(math.atan2(z.imag, z.real))


def _write_impedance_png(path: str, rows: list[dict], target_z,
                         resonance) -> None:
    """交付曲线图：去耦前曲线、去耦后曲线与目标阻抗线。

    登记册要求「交付曲线在相同频点上直接对比去耦前和去耦后阻抗」，
    图上必须有目标阻抗线 —— 没有目标阻抗线，读者无法判断曲线是达标
    还是超标。

    曲线的数据就是交付 CSV 的数据：同一个频点序列上算出来的两列。
    """
    def draw(ax):
        import numpy as np
        freq = np.asarray([r["freq_hz"] for r in rows], dtype=np.float64)
        ax.loglog(freq,
                  np.asarray([r["z_no_decoupling_mag_ohm"] for r in rows]),
                  label="去耦前端口阻抗", linewidth=1.5, linestyle="--",
                  color="#c0392b")
        ax.loglog(freq, np.asarray([r["z_mag_ohm"] for r in rows]),
                  label="去耦后端口阻抗", linewidth=2.0, color="#2c6fbb")
        target = np.asarray(target_z, dtype=np.float64)
        positive = target[target > 0]
        if positive.size:
            ax.loglog(freq, target, label="目标阻抗 Ztarget(f)",
                      linewidth=1.4, color="#4a7c1f")
        for item in resonance:
            ax.axvline(item["peak_frequency_hz"], color="#e67e22",
                       linestyle=":", linewidth=1.0, alpha=0.8)
        ax.set_xlabel("频率 (Hz)")
        ax.set_ylabel("阻抗模 (Ω)")
        ax.set_title("PDN 端口阻抗：去耦前/去耦后对比与目标阻抗")
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=9, loc="best")
    _common.write_png(path, draw)


def _write_eye_png(path: str, waveform, margin, limit_v: float) -> None:
    """眼图（纹波波形）图。"""
    def draw(ax):
        import numpy as np
        wave = np.asarray(waveform, dtype=np.float64)
        if wave.size:
            peak = float(np.max(np.abs(wave)))
            scale = margin.ripple_v if peak > 0 else 1.0
            if peak > 0:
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
                          length_m: float, path_inductance_h: float,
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
        '连接阻抗 %.4g Ω，供电路径回路电感 %.4g H</text>'
        % (width_m * 1000, length_m * 1000, connection_ohm, path_inductance_h),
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
                 % (_fmt_ohm(connection_ohm), _fmt_h(path_inductance_h)))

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


def _fmt_ohm_plain(value: float) -> str:
    return "%.4g" % value


def _band_summary(rows: list[dict]) -> dict:
    """按频段汇总达标情况。

    未达标频段要能按连续区间给出 —— 逐个频点列出来是噪声，工程师要
    的是「哪一段不达标」。
    """
    total = len(rows)
    passed = sum(1 for r in rows if r["pass_flag"])
    failed_bands: list[dict] = []
    current: list[dict] = []
    for r in rows:
        if not r["pass_flag"]:
            current.append(r)
            continue
        if current:
            failed_bands.append(_band_of(current))
            current = []
    if current:
        failed_bands.append(_band_of(current))
    return {"total": total, "passed": passed, "failed": total - passed,
            "failed_bands": failed_bands}


def _recompute_from_curve(path: str, current_a: float) -> tuple[float, float]:
    """从写出去的阻抗曲线表复算峰值阻抗与纹波。

    刻意**读回文件**而不是复用内存里的数：复算这条判据的意义就是
    「交付出去的那张表能不能自己推出结论」，用内存里的值当复算结果
    等于自己判自己。

    返回 (峰值阻抗 Ω, 纹波 V)。纹波 = 2·I·|Z|_peak，与
    `simulate.eye_margin` 的口径一致。
    """
    import csv

    peak = 0.0
    with open(path, "r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            try:
                value = abs(float(row["z_mag_ohm"]))
            except (TypeError, ValueError):
                continue
            if value > peak:
                peak = value
    return peak, 2.0 * float(current_a) * peak


def _band_of(points: list[dict]) -> dict:
    return {"f_start_hz": points[0]["freq_hz"],
            "f_end_hz": points[-1]["freq_hz"],
            "point_count": len(points),
            "max_z_mag_ohm": max(p["z_mag_ohm"] for p in points),
            "min_target_z_ohm": min(p["target_z_ohm"] for p in points)}


def _write_markdown_report(path: str, *, rows: list[dict], target_z: list[float],
                            params: dict, stackup, network, load,
                            width_m: float, length_m: float,
                            connection_ohm: float, path_inductance_h: float,
                            ripple_limit: float, resonance: list[dict],
                            results: list[dict],
                            curve_filename: str,
                            model_filename: str) -> None:
    """写中文 Markdown 分析报告。

    登记册要求报告必须说明：模型边界、激励与观测端口、叠层和器件参数、
    扫描设置、去耦前后结果、逐频点目标阻抗判定、共模或差模谐振点识别、
    全部未达标频段及原因分析，以及去耦有效性结论与谐振处理建议。

    报告里引用的图与模型文件用**包内相对文件名** —— 交付包里的 report/
    目录与 data/ 目录是同级的，直接写 basename 在包外看是断链。
    """
    decoupled = _band_summary(rows)
    bare_rows = [dict(r, pass_flag=r["pass_flag_no_decoupling"]) for r in rows]
    bare = _band_summary(bare_rows)

    lines: list[str] = []
    add = lines.append

    add("# 电源分配网络（PDN）阻抗与去耦分析报告")
    add("")
    add("本报告由 tool_spice_pd 自动生成，所有数值均可在随附的 "
        "`%s` 中逐行核对。" % curve_filename)
    add("")

    add("## 1. 模型边界")
    add("")
    add("本分析采用**集总等效**模型，把电源分配网络抽象为「供电路径 "
        "串联 R+jωL」与「节点对地并联支路」两条通路的并联：")
    add("")
    add("- 供电路径：VRM 源内阻 + 平面片面电阻 + 过孔与走线直流电阻，"
        "以及平面回路电感、过孔寄生电感、走线回路电感、VRM 出口串联"
        "电感之和。")
    add("- 节点对地支路：各去耦电容支路（ESR + jωESL + 1/jωC）互并，"
        "再并上电源平面对参考面的电容。")
    add("- 负载：电流源模型，峰值电流 %.4g A。" % load.current_a)
    add("")
    add("**模型未包含的效应**：趋肤效应与边沿扩散（集总框架下无对应"
        "表达式，且会让抗谐振位置无法与并联 LC 闭式解比对）；PCB 的"
        "实际平面电流分布不均匀；过孔与焊盘的分布电感；封装内部结构；"
        "VRM 控制环路的动态响应。因此本报告的绝对阻抗值是量级正确的"
        "工程估计，不替代实测或场求解器结果。")
    add("")
    add("**抗谐振的识别口径**：总导纳虚部由负变正的过零点即为抗谐振"
        "点（此时 |Z| = 1/|Y| 发散）。交付频段内识别到 %d 处。"
        % len(resonance))
    add("")

    add("## 2. 激励与观测端口")
    add("")
    excitation = params.get("excitation_xy_m")
    observation = params.get("observation_xy_m")
    add("- 激励端口（VRM 供电端）：%s"
        % (_fmt_point(excitation, params.get("excitation_name"))))
    add("- 观测端口（负载芯片）：%s"
        % (_fmt_point(observation, params.get("observation_name"))))
    add("- 端口过孔直径：%s"
        % _fmt_len(params.get("port_via_diameter_m")))
    add("- 端口焊盘直径：%s，阻焊开窗直径：%s"
        % (_fmt_len(params.get("port_pad_diameter_m")),
           _fmt_len(params.get("port_antipad_diameter_m"))))
    add("- VRM 源模型：%s，串联内阻 %.4g Ω，串联漏感 %s"
        % (params.get("vrm_source_model") or "series_rl",
           float(params.get("vrm_series_r_ohm") or 0.0),
           _fmt_h(float(params.get("vrm_series_l_h") or 0.0))))
    add("- 供电路径总串联电阻 %.4g Ω，总回路电感 %s"
        % (float(params.get("path_series_resistance_ohm")
                  or connection_ohm), _fmt_h(path_inductance_h)))
    add("")

    add("## 3. 叠层与器件参数")
    add("")
    add("### 3.1 叠层")
    add("")
    add("| 层 | 类型 | 厚度 | 介电常数 | 损耗角正切 |")
    add("| --- | --- | --- | --- | --- |")
    for layer in stackup.layers:
        add("| %s | 介质 | %s | %.4g | %.4g |"
            % (layer.name, _fmt_len(layer.thickness_m), layer.eps_r,
               layer.tan_d))
    add("")
    add("- 铜层总厚度：%.4g μm" % float(params.get("copper_thickness_um") or 0.0))
    add("- 介质总厚度：%s" % _fmt_len(params.get("media_total_thickness_m")))
    add("- 平面几何：%.4g mm × %.4g mm"
        % (width_m * 1000.0, length_m * 1000.0))
    add("- 平面过孔数：%d" % int(params.get("via_count") or 0))
    add("- 走线总长：%s" % _fmt_len(params.get("trace_length_m")))
    add("")
    add("### 3.2 去耦网络")
    add("")
    if network.caps:
        add("| 支路 | 容值 | ESR | ESL | 自谐振频率 |")
        add("| --- | --- | --- | --- | --- |")
        for cap in network.caps:
            add("| %s | %s | %s | %s | %s |"
                % (cap.name, _fmt_f(cap.capacitance_f), _fmt_ohm(cap.esr_ohm),
                   _fmt_h(cap.esl_h), _fmt_hz(cap.srf_hz())))
    else:
        add("（本模型未接入去耦电容，即去耦前基线。）")
    add("")
    add("- 去耦网络公共回路电感：%s" % _fmt_h(network.loop_inductance_h))
    # VRM 出口串联电感读 series_inductance_h —— 那是归一化层合并后的
    # 总值（去耦网络里的 inductor 元件与叠层的 vrm_outlet_inductors
    # 两处写法的合并结果）。读 vrm_outlet_inductance_h 会得到 0：模型
    # 把电感写在去耦网络的 inductor 元件里时，那个键从未被写。
    add("- VRM 出口串联电感：%s"
        % _fmt_h(float(params.get("series_inductance_h") or 0.0)))
    add("- 供电路径回路电感合计：%s" % _fmt_h(path_inductance_h))
    add("")

    add("## 4. 扫描设置")
    add("")
    add("- 计算域（内部扫描，用于抗谐振定位与校验）：%s ~ %s，"
        "%d 个对数点，另有峰附近细化采样。"
        % (_fmt_hz(params["compute_freq_range"]["f_min"]),
           _fmt_hz(params["compute_freq_range"]["f_max"]),
           int(params["compute_freq_range"]["points"])))
    add("- 交付域（本表与本图逐点给出）：%s ~ %s，共 %d 个严格递增的"
        "对数点，两端点计入。"
        % (_fmt_hz(rows[0]["freq_hz"]), _fmt_hz(rows[-1]["freq_hz"]),
           len(rows)))
    add("- 交付表每一行都是在该频点上**直接求解**得到的端口阻抗，"
        "不是从计算域插值得到的。")
    add("- 目标阻抗口径：Ztarget(f) = Rtarget / (2π·f·C)，"
        "Rtarget = %s Ω，C = %s。"
        % (_fmt_ohm_plain(float(params.get("target_r_ohm") or 0.0)),
           _fmt_f(float(params.get("target_c_f") or 0.0))))
    add("- 允许纹波上限：%s V（峰峰值）。" % _fmt_ohm_plain(ripple_limit))
    add("- 随机种子：%d；随机算法：PCG64；浮点：IEEE754；线程数：1。"
        % int(params.get("seed") or 0))
    add("")

    add("## 5. 去耦前后结果")
    add("")
    add("| 指标 | 去耦前 | 去耦后 |")
    add("| --- | --- | --- |")
    add("| 交付频段内峰值阻抗 | %s Ω | %s Ω |"
        % (_fmt_ohm_plain(bare["max"] if False else
                          max(r["z_no_decoupling_mag_ohm"] for r in rows)),
           _fmt_ohm_plain(max(r["z_mag_ohm"] for r in rows))))
    add("| 满足目标阻抗的频点 | %d / %d | %d / %d |"
        % (bare["passed"], bare["total"], decoupled["passed"],
           decoupled["total"]))
    add("| 达标率 | %.2f%% | %.2f%% |"
        % (100.0 * bare["passed"] / max(bare["total"], 1),
           100.0 * decoupled["passed"] / max(decoupled["total"], 1)))
    add("")
    add("![去耦前后端口阻抗对比曲线](%s)" % curve_filename)
    add("")

    add("## 6. 逐频点目标阻抗判定")
    add("")
    add("判定规则：`pass_flag = 1` 当且仅当该频点的阻抗模 ≤ 该频点的 "
        "目标阻抗 Ztarget(f)；`pass_flag_no_decoupling` 是去耦前同一"
        "频点的同一判定。逐点数值见 `%s`。"
        % "impedance_curve.csv")
    add("")
    add("- 去耦后达标频点：%d / %d（%.2f%%）"
        % (decoupled["passed"], decoupled["total"],
           100.0 * decoupled["passed"] / max(decoupled["total"], 1)))
    add("- 去耦前达标频点：%d / %d（%.2f%%）"
        % (bare["passed"], bare["total"],
           100.0 * bare["passed"] / max(bare["total"], 1)))
    add("")

    add("## 7. 未达标频段及原因分析")
    add("")
    if not decoupled["failed_bands"]:
        add("去耦后在交付频段内全部频点满足目标阻抗。")
    else:
        add("去耦后仍有 %d 个连续频段未达标，合计 %d 个频点："
            % (len(decoupled["failed_bands"]), decoupled["failed"]))
        add("")
        add("| 起始频率 | 终止频率 | 频点数 | 该段最大阻抗 | 该段最小目标阻抗 |")
        add("| --- | --- | --- | --- | --- |")
        for band in decoupled["failed_bands"]:
            add("| %s | %s | %d | %s Ω | %s Ω |"
                % (_fmt_hz(band["f_start_hz"]), _fmt_hz(band["f_end_hz"]),
                   band["point_count"], _fmt_ohm_plain(band["max_z_mag_ohm"]),
                   _fmt_ohm_plain(band["min_target_z_ohm"])))
        add("")
        add("**原因分析**：")
        add("")
        add("1. 目标阻抗随频率线性下降（Ztarget = Rtarget/(2πfC)），"
            "而端口阻抗在低频段主要由供电路径的直流电阻与回路电感"
            "决定，随频率上升。因此**频率越高、目标越严**，未达标"
            "必然集中在频段高端 —— 这是目标阻抗口径本身的性质，"
            "不是去耦网络失效。")
        add("2. 供电路径的回路电感（%s）与去耦电容的 ESL 共同决定"
            "抗谐振位置。若某未达标频段紧邻抗谐振点（见第 8 节），"
            "则该段的峰值来自支路 ESL 主导的导纳零点，"
            "靠增加同容值电容无法解决。"
            % _fmt_h(path_inductance_h))
        add("3. 去耦电容的 ESR（%s）在其自谐振频率以上成为主要损耗，"
            "限制了该频段能压到的最低阻抗。"
            % _fmt_ohm_plain(max((c.esr_ohm for c in network.caps),
                                 default=0.0)))
        add("4. 平面本身的寄生参数（回路电感、片面电阻、过孔电感）"
            "构成阻抗下限，与去耦无关 —— 换任何去耦方案都压不下去。")
    add("")

    add("## 8. 谐振点识别")
    add("")
    if not resonance:
        add("交付频段内未识别到总导纳虚部过零点（即无抗谐振点）。")
    else:
        add("| 序号 | 抗谐振频率 | 附近阻抗峰值 |")
        add("| --- | --- | --- |")
        for i, item in enumerate(resonance, start=1):
            add("| %d | %s | %s Ω |"
                % (i, _fmt_hz(item["frequency_hz"]),
                   _fmt_ohm_plain(item["peak_impedance_ohm"])))
        add("")
        add("这些点是**并联谐振（差模）**：供电路径的回路电感与节点上"
            "的总电容构成并联 LC，总导纳在此穿过零点，负载看到的端口"
            "阻抗发散。电源域要防的正是这一类谐振 —— 电流从负载节点"
            "流向参考面时与从供电路径流回的电流相消。")
    add("")

    add("## 9. 去耦有效性结论")
    add("")
    peak_with = max(r["z_mag_ohm"] for r in rows)
    peak_without = max(r["z_no_decoupling_mag_ohm"] for r in rows)
    add("- 交付频段内峰值阻抗：去耦前 %s Ω，去耦后 %s Ω，降低 %s%%。"
        % (_fmt_ohm_plain(peak_without), _fmt_ohm_plain(peak_with),
           _fmt_ohm_plain(100.0 * (peak_without - peak_with)
                          / max(peak_without, 1e-30))))
    add("- 达标频点占比：去耦前 %.2f%%，去耦后 %.2f%%。"
        % (100.0 * bare["passed"] / max(bare["total"], 1),
           100.0 * decoupled["passed"] / max(decoupled["total"], 1)))
    if peak_with < peak_without:
        if decoupled["passed"] > bare["passed"]:
            verdict = ("去耦网络有效 —— 峰值阻抗与达标频点占比均明显改善。")
        elif decoupled["passed"] == bare["passed"]:
            verdict = ("去耦网络有效 —— 峰值阻抗降低 %.4g%%，但达标频点"
                       "占比未变（前后均为 %.2f%%）：去耦降低了阻抗，"
                       "却没有把任何频点压到该频点的目标阻抗以下。"
                       % (100.0 * (peak_without - peak_with)
                          / max(peak_without, 1e-30),
                          100.0 * decoupled["passed"]
                          / max(decoupled["total"], 1)))
        else:
            verdict = ("去耦网络在峰值阻抗上有改善，但达标频点占比反而"
                       "下降 —— 需要复核去耦支路与目标阻抗口径。")
    else:
        verdict = "去耦网络未带来改善，需要重新检查去耦支路的连接与取值。"
    add("- 结论：%s" % verdict)
    add("")
    add("目标阻抗的通过情况与去耦有效性的区别：去耦有效说的是**"
        "相对改善**（去耦后比去耦前好）；目标阻抗通过说的是**绝对"
        "达标**（该频点阻抗是否 ≤ Ztarget）。两者可以不一致 —— 去耦"
        "后阻抗显著下降，但仍可能高于该频点的目标阻抗。")
    add("")

    add("## 10. 谐振处理建议")
    add("")
    add("1. **扩充去耦容值层级**：在抗谐振频率附近补入更小容值的"
        "电容（如 100 nF、1 nF），把支路 ESL 主导的导纳零点推高，"
        "使抗谐振点移出交付频段。")
    add("2. **降低回路电感**：缩短供电路径、加大过孔数量与尺寸、"
        "改用多颗 VRM 交替供电，减小供电路径的回路面积。")
    add("3. **降低去耦支路 ESR/ESL**：选用低 ESR 贴片电容并缩短焊盘"
        "走线长度；必要时在去耦电容旁并联一颗小封装电容做高频补足。")
    add("4. **放宽目标阻抗或分频段设计**：若高频段的 Ztarget 指标"
        "本身超出该板子的物理可达能力，应与系统设计方确认是调整"
        "Rtarget/C、还是把该频段划出 PDN 考核范围。")
    add("")

    add("## 11. 校验结论")
    add("")
    add("| 判据 | 层级 | 结果 | 说明 |")
    add("| --- | --- | --- | --- |")
    for r in results:
        reason = "；".join(r.get("reasons") or []) or "通过"
        add("| %s | %s | %s | %s |"
            % (r.get("criterion"), r.get("level"),
               "通过" if r.get("status") == "passed" else "未通过",
               reason))
    add("")
    add("输入模型文件见 `%s`。" % model_filename)
    add("")

    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _fmt_point(point, name: str) -> str:
    if not point:
        return "（未指定）"
    label = ("%s " % name) if name else ""
    return "%s(%.3f mm, %.3f mm)" % (label, point[0] * 1000.0,
                                     point[1] * 1000.0)


def _fmt_len(value) -> str:
    if value is None:
        return "（未指定）"
    value = float(value)
    if value >= 1e-3:
        return "%.4g mm" % (value * 1e3)
    if value >= 1e-6:
        return "%.4g μm" % (value * 1e6)
    return "%.4g nm" % (value * 1e9)


def _write_model_file(path: str, raw_params: dict, params: dict,
                      stackup, network, load) -> None:
    """写输入模型文件。

    交付物要求「输入模型文件」—— 复验方要能拿它原样重跑。写**工程
    口径**的原始入参加上归一化后的关键量，而不是只写归一化结果：
    归一化结果里的米、法、亨利不是人能读懂的模型。
    """
    payload = {
        "tool_id": "tool_spice_pd",
        "model_version": "1.0.0",
        "input_params": raw_params,
        "normalized": {
            "stackup": [{"name": l.name, "thickness_m": l.thickness_m,
                         "eps_r": l.eps_r, "tan_d": l.tan_d}
                        for l in stackup.layers],
            "copper_thickness_um": params.get("copper_thickness_um"),
            "media_total_thickness_m": params.get("media_total_thickness_m"),
            "width_m": params.get("width_m"),
            "length_m": params.get("length_m"),
            "path_length_m": params.get("path_length_m"),
            "trace_length_m": params.get("trace_length_m"),
            "via_count": params.get("via_count"),
            "excitation_xy_m": params.get("excitation_xy_m"),
            "observation_xy_m": params.get("observation_xy_m"),
            "vrm_series_r_ohm": params.get("vrm_series_r_ohm"),
            "vrm_series_l_h": params.get("vrm_series_l_h"),
            "vrm_outlet_inductance_h": params.get("vrm_outlet_inductance_h"),
            # 供电路径上的 VRM 出口串联电感（不是并联支路）。归一化层
            # 把去耦网络里的 inductor 元件与叠层的 vrm_outlet_inductors
            # 两处写法合并到这个键上。
            "vrm_outlet_series_inductance_h": params.get("series_inductance_h"),
            # 去耦网络的公共回路电感（支路之前的部分）。
            "decoupling_loop_inductance_h": network.loop_inductance_h,
            "decoupling": [
                {"name": c.name, "capacitance_f": c.capacitance_f,
                 "esr_ohm": c.esr_ohm, "esl_h": c.esl_h,
                 "enabled": c.enabled} for c in network.caps],
            "load": {"model": load.model, "current_a": load.current_a,
                     "load_ohm": load.load_ohm,
                     "capacitance_f": load.capacitance_f,
                     "noise_a": load.noise_a},
            "freq_range": params.get("freq_range"),
            "delivery_freq_range": params.get("delivery_freq_range"),
            "target_r_ohm": params.get("target_r_ohm"),
            "target_c_f": params.get("target_c_f"),
            "connection_ohm": params.get("connection_ohm"),
            "ripple_limit_v": params.get("ripple_limit_v"),
            "seed": params.get("seed"),
        },
    }
    _common.write_json(path, payload)


def _write_run_log(path: str, params: dict, results: list[dict], *,
                   started_at: float, delivery_points: int,
                   delivery_f_min: float, delivery_f_max: float,
                   compute_points: int) -> None:
    """写运行日志。

    交付物要求「运行日志」—— 复验方要看到这一次运行到底算了什么、
    判据结论如何。日志与结论是同一份东西，不能只有结论。
    """
    lines: list[str] = []
    add = lines.append
    add("tool_spice_pd 运行日志")
    add("=" * 60)
    add("运行时长：%.3f 秒" % (time.monotonic() - started_at))
    add("随机种子：%s" % params.get("seed"))
    add("随机算法：PCG64；浮点：IEEE754；线程数：1")
    add("")
    add("计算域：%s ~ %s，%d 点（抗谐振峰附近另有细化采样）"
        % (_fmt_hz(params["compute_freq_range"]["f_min"]),
           _fmt_hz(params["compute_freq_range"]["f_max"]), compute_points))
    add("交付域：%s ~ %s，%d 点（逐点直接求解）"
        % (_fmt_hz(delivery_f_min), _fmt_hz(delivery_f_max),
           delivery_points))
    add("")
    add("校验结果：")
    for r in results:
        add("  [%s] %s (%s) %s"
            % ("通过" if r.get("status") == "passed" else "未通过",
               r.get("criterion"), r.get("level"),
               "；".join(r.get("reasons") or []) or ""))
    add("")
    add("归一化关键量：")
    for key in ("width_m", "length_m", "path_length_m", "trace_length_m",
                "via_count", "copper_thickness_um",
                "media_total_thickness_m", "vrm_series_r_ohm",
                "vrm_series_l_h", "target_r_ohm", "target_c_f"):
        if params.get(key) is not None:
            add("  %s = %s" % (key, params.get(key)))
    add("")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _compute_freq_range(params: dict) -> simulate.FreqRange:
    """内部计算域。

    登记册要求扫描区间覆盖登记频段 1e5~1e9 Hz 且点数不低于 1024 ——
    那是**计算域**的要求。需求给的 10MHz~2GHz 200 点是**交付域**。

    需求只给了一个频段时，那个频段就是交付域；计算域自动扩展到覆盖
    登记频段。扩展的原因是判据 `scan_covers_registered_band` 硬性要求
    覆盖 1e5~1e9，而抗谐振峰就在 1e5~1e9 这段里 —— 计算域必须真的
    覆盖它，交付域才可能包含抗谐振点。
    """
    raw = params.get("freq_range") or {}
    f_min = float(raw.get("f_min") or simulate.REGISTERED_BAND[0])
    f_max = float(raw.get("f_max") or simulate.REGISTERED_BAND[1])
    points = int(raw.get("points") or DEFAULT_POINTS)

    # 计算域必须覆盖登记频段，且点数不低于工具下限。
    low, high = simulate.REGISTERED_BAND
    c_min = min(f_min, low)
    c_max = max(f_max, high)
    if points < simulate.MIN_POINTS:
        points = simulate.MIN_POINTS
    return simulate.validate_freq_range(
        {"f_min": c_min, "f_max": c_max, "points": points}, DEFAULT_POINTS)


def _bare_network(network) -> simulate.DecouplingNetwork:
    """去耦前基线网络：保留支路定义但全部停用。

    MODEL-02 要求「去耦前模型仅移除该 10uF 电容阵列，VRM 出口的 2 颗
    100nH 电感保持不变」—— VRM 出口电感在**供电路径**上（归一化层
    把它并进路径回路电感），不在并联支路上，所以这里只关电容支路就
    天然保持了电感不变。
    """
    return simulate.DecouplingNetwork(
        caps=[simulate.DecouplingCap(name=c.name,
                                     capacitance_f=c.capacitance_f,
                                     esl_h=c.esl_h, esr_ohm=c.esr_ohm,
                                     enabled=False)
              for c in network.caps],
        loop_inductance_h=network.loop_inductance_h)


def _build_network(decoupling: dict):
    """构造去耦网络。空支路是合法的基线模型。

    `simulate.validate_decoupling` 对空列表抛 ValueError（登记册要求
    「去耦网络至少有一支启用」），但去耦前的基线模型**就是**没有电容
    支路的 —— 那是本次分析要对比的另一侧，不是非法输入。所以这里在
    调用校验前先把空支路挡住。
    """
    caps = decoupling.get("caps") or []
    if not caps:
        return simulate.DecouplingNetwork(
            caps=[], loop_inductance_h=float(decoupling.get("loop_inductance_h")
                                             or 0.0))
    return simulate.validate_decoupling(
        caps, loop_inductance_h=float(decoupling.get("loop_inductance_h")
                                      or 0.0))


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次电源域分析。返回 (退出码, 校验结果条目列表)。"""
    started_at = time.monotonic()
    _common.ensure_dir(out_dir)
    raw_params = params if isinstance(params, dict) else {}

    # 入参先过工程口径归一化。模型按需求分解给的参数是工程口径
    # （毫米、微米、微法、纳亨、兆赫），与工具包内部口径（米、法、
    # 亨利、赫兹）不同名也不同单位；不换算就会把 0.2 mm 当成 0.2 m，
    # 平面电容差三个数量级而无人察觉。
    params = normalize.normalize_params(raw_params)

    stackup = simulate.validate_stackup(params.get("stackup"))
    decoupling = params.get("decoupling") or {}
    network = _build_network(decoupling)
    # 这次分析有没有去耦电容支路。基线模型（按 MODEL-02 移除 10uF
    # 阵列）没有支路 —— 与去耦相关的判据对它是空的，见 results 的注释。
    has_caps = bool(network.caps)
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
    freq_range = _compute_freq_range(params)
    seed = int(params.get("seed", seed))

    # 供电路径的回路电感由三部分合成：
    #   1. 供电路径本身的回路电感（平面 + 过孔 + 焊盘 + 键合）；
    #   2. 去耦支路之前的公共回路电感（封装与焊盘）；
    #   3. VRM 端口的串联电感 —— 它在供电路径上，不在并联支路上。
    #
    # 第 3 项在工程口径里是去耦网络里的一个 inductor 元件。把它并到
    # 节点上相当于给节点接一条电感支路，物理上不存在，所以归一化
    # 层把它单独取出，落到路径电感上。
    path_inductance_h = float(
        params.get("path_inductance_h")
        if params.get("path_inductance_h") is not None
        else (plane_loop_h + float(decoupling.get("series_inductance_h") or 0.0)))
    # 铜层厚度折算的等效回路电感增量（见 normalize 的说明）。
    path_inductance_h += float(params.get("copper_inductance_h") or 0.0)

    # ---- 计算域：用于抗谐振定位、参数扫描与各条判据 ----
    result = simulate.analyze(stackup, network, load, width_m, length_m,
                              connection_ohm, path_inductance_h, freq_range)
    margin = simulate.eye_margin(result, load, ripple_limit)

    # 无去耦时的峰值阻抗 —— 改善幅度的分母。
    bare_network = _bare_network(network)
    bare = simulate.analyze(stackup, bare_network, load, width_m, length_m,
                            connection_ohm, path_inductance_h, freq_range)
    bare_peak = bare.peak_magnitude()

    scan_rows = simulate.sensitivity_scan(stackup, network, load, width_m,
                                          length_m, connection_ohm,
                                          path_inductance_h, freq_range)
    loop_rows = simulate.path_inductance_sweep(stackup, network, load, width_m,
                                               length_m, connection_ohm,
                                               path_inductance_h, freq_range)
    cap_rows = simulate.capacitance_sweep(stackup, network, load, width_m,
                                          length_m, connection_ohm,
                                          path_inductance_h, freq_range)

    # 同种子复算一次：L1 逐位一致。
    repeat = simulate.analyze(stackup, network, load, width_m, length_m,
                              connection_ohm, path_inductance_h, freq_range)

    # ---- 交付域：在交付频点上直接求值 ----
    #
    # 交付表与交付曲线上的每一个点都必须是在**那个频点上**算出来的端口
    # 阻抗。从计算域插值得到的不是 —— 抗谐振峰只有千分之几宽，插值
    # 会把峰顶抹平，交付的表与结论就与模型对不上了。
    delivery_grid, delivery_points = _delivery_grid(params)
    delivery = simulate.analyze_at(stackup, network, load, width_m, length_m,
                                   connection_ohm, path_inductance_h,
                                   delivery_grid)
    bare_delivery = simulate.analyze_at(stackup, bare_network, load, width_m,
                                        length_m, connection_ohm,
                                        path_inductance_h, delivery_grid)
    target_z = _target_impedance(params, delivery_grid)
    resonance = _resonance_report(delivery)

    rows: list[dict] = []
    for i, f in enumerate(delivery.freq_hz):
        z = complex(delivery.impedance[i])
        z_bare = abs(complex(bare_delivery.impedance[i]))
        tz = float(target_z[i])
        rows.append({
            "freq_hz": float(f),
            "z_mag_ohm": abs(z),
            "z_real_ohm": z.real,
            "z_imag_ohm": z.imag,
            "phase_deg": float(_phase_deg(z)),
            "target_z_ohm": tz,
            "z_no_decoupling_mag_ohm": z_bare,
            "pass_flag": 1 if (tz > 0 and abs(z) <= tz) else 0,
            "pass_flag_no_decoupling": 1 if (tz > 0 and z_bare <= tz) else 0,
        })

    # 眼图裕量按**交付域**的峰值算。交付出去的是这张表，纹波结论必须
    # 与它对得上；计算域的峰值（含抗谐振）另列，作为最坏情况的参考。
    delivery_margin = simulate.eye_margin(delivery, load, ripple_limit)
    delivery_peak = delivery.peak_magnitude()

    results = [
        validate.judge_input_model(stackup, network, load, width_m, length_m,
                                   connection_ohm,
                                   expect_decoupling=has_caps),
        validate.judge_band_coverage(freq_range),
    ]
    # 与去耦支路有关的判据只在**有支路**时才有意义。
    #
    # 去耦前基线任务按 MODEL-02 的定义就是「移除 10uF 电容阵列」，输入
    # 里没有电容支路。这时：
    # - RC 支路与解析解的比对没有可检查的对象；
    # - 去耦改善幅度的分母是「去掉全部去耦后的峰值」，而此时去掉全部
    #   去耦就是它自己，改善幅度恒为 0，判据必然失败。
    #
    # 硬判这两条会让合法的基线扫描永远返工，而基线正是去耦前后对比
    # 的那一列数据。所以没有支路时这两条判据不出现在结果里。
    if has_caps:
        results.append(validate.judge_rc_analytic_agreement(network,
                                                             freq_range))
        results.append(validate.judge_srf_location(network))
    results.append(validate.judge_plane_dc_resistance(stackup, width_m,
                                                      length_m,
                                                      connection_ohm))
    results.append(validate.judge_resonance_matches_closed_form(loop_rows))
    if has_caps:
        results.append(validate.judge_decoupling_improvement(
            result.peak_magnitude(), bare_peak))
    results.append(validate.judge_scan_monotonic(loop_rows))
    results.append(validate.judge_reproducibility(result.digest, repeat.digest))

    # ---- 产物写出 ----
    # 记录本次实际用的两个频段。计算域由工具按登记频段推导，交付域
    # 由需求给定；两者都写进参数里，报告与日志读的是同一份。
    params["compute_freq_range"] = {"f_min": freq_range.f_min,
                                    "f_max": freq_range.f_max,
                                    "points": int(freq_range.points)}
    params["delivery_freq_range"] = {"f_min": rows[0]["freq_hz"],
                                     "f_max": rows[-1]["freq_hz"],
                                     "points": len(rows)}

    curve_path = os.path.join(out_dir, "impedance_curve.csv")
    _write_csv(curve_path,
               ["freq_hz", "z_mag_ohm", "z_real_ohm", "z_imag_ohm",
                "phase_deg", "target_z_ohm", "z_no_decoupling_mag_ohm",
                "pass_flag", "pass_flag_no_decoupling"],
               [[r["freq_hz"], r["z_mag_ohm"], r["z_real_ohm"], r["z_imag_ohm"],
                 r["phase_deg"], r["target_z_ohm"],
                 r["z_no_decoupling_mag_ohm"], r["pass_flag"],
                 r["pass_flag_no_decoupling"]] for r in rows])

    # 由**写出去的表**独立复算峰值与纹波。读回文件而不是复用内存里的
    # 值 —— 复算的意义就在「从产物反推」，用内存里的数当复算结果等于
    # 自己判自己。
    table_peak, table_ripple = _recompute_from_curve(curve_path, load.current_a)
    results.append(validate.judge_output_recomputation(delivery_peak,
                                                       table_peak))
    results.append(validate.judge_ripple_recomputation(
        delivery_margin.ripple_v, table_ripple))

    _write_csv(os.path.join(out_dir, "eye_margin.csv"),
               ["metric", "value", "unit"],
               [["peak_impedance", delivery_peak, "ohm"],
                ["peak_frequency", delivery_margin.frequency_hz, "hz"],
                ["ripple", delivery_margin.ripple_v, "V"],
                ["ripple_limit", delivery_margin.ripple_limit_v, "V"],
                ["margin", delivery_margin.margin_v, "V"],
                ["margin_ratio", delivery_margin.margin_ratio, "1"],
                ["target_impedance", delivery_margin.target_impedance_ohm,
                 "ohm"],
                ["compliance_fraction",
                 _band_summary(rows)["passed"] / max(len(rows), 1), "1"],
                ["peak_impedance_without_decoupling",
                 max(r["z_no_decoupling_mag_ohm"] for r in rows), "ohm"],
                ["compute_band_peak_impedance", result.peak_magnitude(), "ohm"],
                ["compute_band_peak_frequency", result.peak_frequency(), "hz"]])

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
    summary["delivery"] = {
        "f_min_hz": rows[0]["freq_hz"],
        "f_max_hz": rows[-1]["freq_hz"],
        "points": len(rows),
        "peak_impedance_ohm": table_peak,
        "peak_impedance_without_decoupling_ohm": max(
            r["z_no_decoupling_mag_ohm"] for r in rows),
        "target_compliance_fraction": _band_summary(rows)["passed"] / max(
            len(rows), 1),
        "target_compliance_fraction_without_decoupling": _band_summary(
            [dict(r, pass_flag=r["pass_flag_no_decoupling"]) for r in rows]
        )["passed"] / max(len(rows), 1),
        "resonance": resonance,
    }

    # ---- 图与系统图 ----
    _write_impedance_png(os.path.join(out_dir, "impedance_curve.png"),
                          rows, target_z, resonance)
    waveform = simulate.eye_waveform(result, load, 2048, seed)
    _write_eye_png(os.path.join(out_dir, "eye_margin.png"), waveform, margin,
                   ripple_limit)
    _write_system_diagram(os.path.join(out_dir, "system_diagram.svg"),
                           network, width_m, length_m, path_inductance_h,
                           connection_ohm)

    # ---- 中文报告、模型文件、运行日志 ----
    _write_markdown_report(
        os.path.join(out_dir, "report.md"),
        rows=rows, target_z=target_z, params=params, stackup=stackup,
        network=network, load=load, width_m=width_m, length_m=length_m,
        connection_ohm=connection_ohm, path_inductance_h=path_inductance_h,
        ripple_limit=ripple_limit, resonance=resonance, results=results,
        curve_filename="impedance_curve.png",
        model_filename="model.json")
    _write_model_file(os.path.join(out_dir, "model.json"), raw_params, params,
                      stackup, network, load)
    _write_run_log(os.path.join(out_dir, "run.log"), params, results,
                   started_at=started_at, delivery_points=delivery_points,
                   delivery_f_min=rows[0]["freq_hz"],
                   delivery_f_max=rows[-1]["freq_hz"],
                   compute_points=int(freq_range.points))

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
        # VRM 出口串联电感（供电路径上的串联件）。归一化层合并后的
        # 总值 —— 报告第 3.2 节引用的就是它。
        "vrm_outlet_series_inductance_h": float(
            params.get("series_inductance_h") or 0.0),
        "load": {"model": load.model, "current_a": load.current_a,
                 "load_ohm": load.load_ohm, "noise_a": load.noise_a},
        "width_m": width_m,
        "length_m": length_m,
        "connection_ohm": connection_ohm,
        "plane_loop_inductance_h": plane_loop_h,
        "path_inductance_h": path_inductance_h,
        "ripple_limit_v": ripple_limit,
        "compute_freq_range": {"f_min": freq_range.f_min,
                               "f_max": freq_range.f_max,
                               "points": freq_range.points},
        "delivery_freq_range": {"f_min": rows[0]["freq_hz"],
                                "f_max": rows[-1]["freq_hz"],
                                "points": len(rows)},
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
                "供电路径回路电感 %.6g H。"
                % (width_m, length_m, connection_ohm, path_inductance_h),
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
        ],
        images=[
            (os.path.join(out_dir, "impedance_curve.png"),
             "图 1　去耦前后电源域阻抗曲线对比（含目标阻抗线与谐振标注）。"),
            (os.path.join(out_dir, "eye_margin.png"),
             "图 2　眼图与纹波波形，含纹波上限判定。"),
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
