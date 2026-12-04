# -*- coding: utf-8 -*-
"""多速率采集前端定点仿真：各级误差贡献分解与信噪比损失。

对齐 12 号登记册 tool_fixed_point_frontend 的口径：

- 级联结构由 `stages` 给出，每级含类型（decimator / quantizer）、
  阶数（仅 decimator）、位宽与缩放方案。
- 定点量化按截断（truncation）与舍入（rounding）两种方式计算。
  量化网格铺满满量程区间 [-1, 1]，共 2^bit_width 个格点，步长是
  2/(2^bit_width - 1) —— 不是 2^-bit_width。两者差近一倍，用错会让
  量化误差的解析式与实现整整差一个 2 倍因子。
- 各级误差贡献之和与总误差闭合 —— 这是登记册的第一条校验规则。
  「各级贡献」是各自**实测**的方差按后续各级增益折算到末级之后的值，
  「总误差」是末级输出的实测误差功率。两者独立算出，不是同一个数的
  两种写法。
- 与理论 ENBW 及量化噪声功率公式在登记容差内一致 —— 第二条。

随机源固定 PCG64，种子显式登记：测试信号的噪声分量由种子派生。
同一 seed 下输出逐位一致（L1）。
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field

import numpy as np

# 登记的级联类型。
STAGE_TYPES = ("decimator", "quantizer")

# 登记的缩放方案。
SCALING_SCHEMES = ("power_of_two", "arbitrary")

# 登记的测试信号。
TEST_SIGNALS = ("uniform_random", "tone_plus_noise")

# 抽取因子的允许取值（登记方案里只支持 2 的幂，便于定点移位实现）。
ALLOWED_DECIMATIONS = (2, 4, 8)

# 量化舍入方式。默认舍入：舍入误差无偏，截断误差带 -Δ/2 的确定性
# 偏置，其能量按相干增益传播，与随机误差的传播规律不同，闭合判据
# 的口径必须分开说。截断仍可显式指定，此时闭合判据按相干口径判定。
QUANTIZER_MODES = ("rounding", "truncation")


@dataclass
class StageResult:
    """单级的量化结果与误差贡献。"""
    index: int
    stage_type: str
    bit_width: int
    scaling: str
    rounding: str
    input_rms: float
    output_rms: float
    """本级输出（量化后）的均方根值。"""
    error_power: float
    """本级实测引入的误差功率（该级误差信号的方差）。"""
    analytic_error_power: float
    """本级误差功率的解析估计值。"""
    error_bias: float
    """本级误差的均值。截断为 -Δ/2，舍入为 0。"""
    snr_db: float
    """本级之后信号相对累计误差的信噪比。"""


@dataclass
class CascadeResult:
    """整条级联的仿真结果。"""
    n_samples: int
    bit_width: int
    scaling: str
    stages: list[StageResult] = field(default_factory=list)
    signal_power: float = 0.0
    total_error_power: float = 0.0
    """末级输出的实测误差功率（末级实际输出减理想输出）。"""
    contribution_sum: float = 0.0
    """各级误差贡献之和（各���实测方差按后续增益折算到末级之后）。"""
    analytic_total: float = 0.0
    """各级解析误差功率之和（同样按后续增益折算）。"""
    snr_db: float = 0.0
    """整条级联的最终信噪比。"""
    enbw: float = 0.0
    """等效噪声带宽（归一化到采样率，0.5 为奈奎斯特）。"""
    spectrum: list[tuple[float, float]] = field(default_factory=list)
    """频谱：(归一化频率, 功率谱密度)。"""
    digest: str = ""
    """L1 逐位一致校验用的输出摘要。"""


def rng_for(seed: int) -> np.random.Generator:
    """按登记的随机算法构造随机源。"""
    return np.random.Generator(np.random.PCG64(int(seed)))


def validate_stages(stages: list) -> list[dict]:
    """校验级联定义。返回每一级的归一化定义。"""
    if not isinstance(stages, list) or not stages:
        raise ValueError("stages 不得为空")
    out: list[dict] = []
    for i, raw in enumerate(stages):
        if not isinstance(raw, dict):
            raise ValueError("第 %d 级定义不是对象" % (i + 1))
        stage_type = str(raw.get("type") or raw.get("stage_type") or "").lower()
        if stage_type not in STAGE_TYPES:
            raise ValueError("第 %d 级类型未登记: %s" % (i + 1, stage_type))
        bit_width = raw.get("bit_width")
        if not isinstance(bit_width, int) or isinstance(bit_width, bool) \
                or bit_width < 4 or bit_width > 32:
            raise ValueError("第 %d 级位宽越界: %s" % (i + 1, bit_width))
        scaling = str(raw.get("scaling") or "").lower()
        if scaling not in SCALING_SCHEMES:
            raise ValueError("第 %d 级缩放方案未登记: %s" % (i + 1, scaling))
        item = {"index": i, "type": stage_type, "bit_width": bit_width,
                "scaling": scaling}
        if stage_type == "decimator":
            decimation = raw.get("decimation")
            if not isinstance(decimation, int) or isinstance(decimation, bool) \
                    or decimation not in ALLOWED_DECIMATIONS:
                raise ValueError("第 %d 级抽取因子未登记: %s" % (i + 1, decimation))
            order = raw.get("order", 4)
            if not isinstance(order, int) or isinstance(order, bool) or order < 1:
                raise ValueError("第 %d 级滤波器阶数非法: %s" % (i + 1, order))
            item["decimation"] = int(decimation)
            item["order"] = int(order)
        else:
            mode = str(raw.get("rounding") or "rounding").lower()
            if mode not in QUANTIZER_MODES:
                raise ValueError("第 %d 级舍入方式未登记: %s" % (i + 1, mode))
            item["rounding"] = mode
        out.append(item)
    return out


def decimation_filter(order: int, decimation: int) -> np.ndarray:
    """抽取级前的低通滤波器系数（窗函数法设计的 FIR）。

    截止频率取抽取因子的奈奎斯特频点。系数只由 order 与 decimation
    决定 —— 不含随机性，抽样的随机性只来自信号本身。
    """
    n = int(order) * int(decimation)
    fc = 0.5 / float(decimation)
    k = np.arange(n)
    hamming = 0.54 - 0.46 * np.cos(2.0 * np.pi * k / (n - 1))
    with np.errstate(invalid="ignore", divide="ignore"):
        sinc = np.where(k == n // 2,
                        2.0 * fc,
                        np.sin(2.0 * np.pi * fc * (k - n // 2))
                        / (np.pi * (k - n // 2)))
    h = hamming * sinc
    total = float(np.sum(h))
    if total == 0:
        raise ValueError("抽取滤波器设计失败")
    return h / total


def energy_gain(h: np.ndarray) -> float:
    """抽取级对随机误差能量的增益。

    输出样本是输入的加权和，权重平方和即为方差增益：sum(h²)。
    抽取只减少样本数，不改变每个输出样本的方差。
    """
    return float(np.sum(h ** 2))


def coherent_gain(h: np.ndarray) -> float:
    """抽取级对相干（确定性）误差的增益：滤波器增益的平方。"""
    return float(np.sum(h) ** 2)


def enbw_of(h: np.ndarray) -> float:
    """FIR 滤波器的等效噪声带宽，归一化到采样率。

    ENBW = ∫₀^{0.5} |H(f)|² df / |H(0)|²。理想砖墙滤波器的 ENBW 就是
    它的截止频率（归一化到采样率，奈奎斯特为 0.5）。
    """
    n_fft = 8192
    spectrum = np.fft.rfft(h, n_fft)
    power = np.abs(spectrum) ** 2
    freqs = np.fft.rfftfreq(n_fft)
    dc = power[0] if power[0] > 0 else 1.0
    integral = float(np.trapz(power / dc, freqs))
    return integral


def quantization_step(bit_width: int, peak: float = 1.0) -> float:
    """量化步长。

    量化网格铺满满量程区间 [-1, 1]，共 2^bit_width 个格点，因此步长是
    2/(2^bit_width - 1) —— 不是 2^-bit_width。
    """
    levels = 2 ** int(bit_width)
    if levels < 2:
        raise ValueError("位宽过低，量化网格不足以覆盖满量程")
    return 2.0 * float(peak) / (levels - 1)


def quantize(x: np.ndarray, bit_width: int, mode: str = "rounding"
             ) -> tuple[np.ndarray, float]:
    """定点量化。返回 (量化后信号, 步长)。

    满量程归一：信号按各自的最大绝对值缩放到 [-1, 1]，量化网格铺满
    该区间。截断带 -Δ/2 的确定性偏置，舍入无偏。
    """
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak <= 0:
        return x.copy(), 0.0
    delta = quantization_step(bit_width, peak)
    scaled = x / peak
    levels = 2 ** int(bit_width)
    if mode == "rounding":
        index = np.rint((scaled + 1.0) * 0.5 * (levels - 1))
    else:
        index = np.floor((scaled + 1.0) * 0.5 * (levels - 1))
    index = np.clip(index, 0, levels - 1)
    quantized = (index / (0.5 * (levels - 1)) - 1.0) * peak
    return quantized, delta


def analytic_error_power(delta: float, mode: str) -> float:
    """量化误差功率的解析估计。

    舍入：误差在格内均匀分布，方差 Δ²/12。
    截断：误差 = 偏置 (-Δ/2) + 格内均匀残差，功率为 Δ²/4 + Δ²/12。
    """
    if mode == "rounding":
        return delta * delta / 12.0
    return delta * delta / 4.0 + delta * delta / 12.0


def make_signal(test_signal: str, n_samples: int, rng: np.random.Generator
                ) -> np.ndarray:
    """按登记的测试信号生成输入。"""
    if test_signal == "uniform_random":
        return rng.uniform(-1.0, 1.0, size=int(n_samples))
    if test_signal == "tone_plus_noise":
        t = np.arange(int(n_samples)) / float(n_samples)
        tone = 0.6 * np.sin(2.0 * np.pi * 5.0 * t)
        noise = 0.2 * rng.normal(0.0, 1.0, size=int(n_samples))
        return tone + noise
    raise ValueError("未登记的测试信号: " + str(test_signal))


def simulate_cascade(stages: list[dict], bit_width: int, scaling: str,
                     test_signal: str, n_samples: int, seed: int) -> CascadeResult:
    """跑完整条级联。返回各级误差贡献与总量。

    理想链路（只抽取不量化）与实际链路（抽取 + 量化）并行推进：
    末级两者的差就是实测总误差。每一级的量化误差也单独取出，
    按后续各级的增益折算到末级之后，得到该级对最终误差的贡献。
    """
    rng = rng_for(seed)
    x = make_signal(test_signal, n_samples, rng)
    signal_power = float(np.mean(x ** 2))

    result = CascadeResult(n_samples=int(n_samples), bit_width=int(bit_width),
                            scaling=scaling, signal_power=signal_power)

    ideal = x
    actual = x
    # 每级的滤波器（仅抽取级有），用于算后续增益。
    filters = [simulate_filter(stage) for stage in stages]

    stage_errors: list[tuple[float, float, float]] = []
    """(实测方差, 解析方差, 偏置) 逐级。"""
    stage_modes: list[str] = []

    for stage, h in zip(stages, filters):
        stage_index = stage["index"]
        if stage["type"] == "decimator":
            ideal = np.convolve(ideal, h, mode="same")[::stage["decimation"]]
            actual = np.convolve(actual, h, mode="same")[::stage["decimation"]]
            stage_errors.append((0.0, 0.0, 0.0))
            stage_modes.append("")
            continue

        before = actual
        quantized, delta = quantize(actual, stage["bit_width"],
                                    stage.get("rounding", "rounding"))
        err = quantized - before
        measured = float(np.mean(err ** 2))
        bias = float(np.mean(err))
        analytic = analytic_error_power(delta, stage.get("rounding", "rounding"))
        actual = quantized
        stage_errors.append((measured, analytic, bias))
        stage_modes.append(stage.get("rounding", "rounding"))

    # 总误差：末级实际输出与理想输出的差。
    diff = actual - ideal
    result.total_error_power = float(np.mean(diff ** 2))

    # 各级贡献折算到末级之后。
    # 舍入模式的误差是随机的，按能量增益（sum h²）传播；
    # 截断模式带确定性偏置，按相干增益（sum h)²）传播。
    contribution_sum = 0.0
    analytic_sum = 0.0
    for i, (measured, analytic, bias) in enumerate(stage_errors):
        gain = 1.0
        for j in range(i + 1, len(stages)):
            if stages[j]["type"] != "decimator":
                continue
            h = filters[j]
            if stage_modes[i] == "truncation":
                gain *= coherent_gain(h)
            else:
                gain *= energy_gain(h)
        contribution_sum += measured * gain
        analytic_sum += analytic * gain

    result.contribution_sum = contribution_sum
    result.analytic_total = analytic_sum

    # 逐级结果。
    cumulative = 0.0
    for i, stage in enumerate(stages):
        measured, analytic, bias = stage_errors[i]
        cumulative += measured
        snr = (10.0 * math.log10(signal_power / cumulative)
               if cumulative > 0 and signal_power > 0 else float("inf"))
        result.stages.append(StageResult(
            index=stage["index"], stage_type=stage["type"],
            bit_width=int(stage["bit_width"]),
            scaling=stage.get("scaling", scaling),
            rounding=stage.get("rounding", ""),
            input_rms=0.0, output_rms=0.0,
            error_power=measured, analytic_error_power=analytic,
            error_bias=bias, snr_db=snr))

    # 等效噪声带宽：各级抽取滤波器 ENBW 的乘积。
    enbw = 1.0
    for stage, h in zip(stages, filters):
        if stage["type"] == "decimator":
            enbw *= enbw_of(h)
    result.enbw = enbw
    result.snr_db = (10.0 * math.log10(signal_power / result.total_error_power)
                     if result.total_error_power > 0 and signal_power > 0
                     else float("inf"))
    result.digest = hashlib.sha256(
        np.asarray(actual, dtype=np.float64).tobytes()).hexdigest()
    return result


def simulate_filter(stage: dict) -> np.ndarray:
    """该级的滤波器系数。量化级为单位增益（不改变信号）。"""
    if stage["type"] == "decimator":
        return decimation_filter(stage["order"], stage["decimation"])
    return np.array([1.0])


def snr_vs_bit_width(stages: list[dict], scaling: str, test_signal: str,
                      n_samples: int, seed: int,
                      widths: tuple[int, ...] = (8, 10, 12, 14, 16)
                      ) -> list[tuple[int, float]]:
    """位宽扫描：各级位宽统一取该值时的最终信噪比。

    给出「位宽 — 信噪比」曲线，让级间参数分配有据可依 —— 登记册要的
    「各级误差贡献」不是一张死表，而是一条可调的曲线。
    """
    out: list[tuple[int, float]] = []
    for width in widths:
        scaled = [dict(s, bit_width=width) for s in stages]
        r = simulate_cascade(scaled, width, scaling, test_signal, n_samples,
                             seed + width)
        out.append((width, r.snr_db))
    return out


def power_spectrum(x: np.ndarray) -> list[tuple[float, float]]:
    """归一化功率谱（Welch 平均分段周期图）。

    频率点数由分段长度决定，不另设参数 —— 频率网格与 FFT 长度必须
    一致，否则无法逐点累加。
    """
    x = np.asarray(x, dtype=np.float64)
    seg = len(x) // 4
    if seg < 16:
        seg = len(x)
    if seg < 16:
        return []
    window = np.hanning(seg)
    count = max(1, len(x) // seg)
    n_bins = seg // 2 + 1
    acc = np.zeros(n_bins)
    for i in range(count):
        chunk = x[i * seg:(i + 1) * seg]
        if len(chunk) < seg:
            break
        spec = np.fft.rfft(chunk * window)
        acc += (np.abs(spec) ** 2) / (float(np.sum(window ** 2)))
    acc /= count
    freqs = np.fft.rfftfreq(seg)
    total = float(np.sum(acc))
    if total <= 0:
        return [(float(f), 0.0) for f in freqs]
    return [(float(f), float(v / total)) for f, v in zip(freqs, acc)]
