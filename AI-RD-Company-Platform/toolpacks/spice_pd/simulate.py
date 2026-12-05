# -*- coding: utf-8 -*-
"""电源域阻抗与去耦网络分析。

对齐 12 号登记册 tool_spice_pd 的口径：

登记册的校验规则是「输入模型自洽；扫描区间覆盖登记频段；与 RC
去耦解析解在登记容差内一致；参数扫描的单调性检查通过」。本工具按
**电源分配网络的集总等效**建模，模型与口径写在这里，因为它决定了
所有判据在核对什么。

## 等效模型

电源域在负载节点上呈现如下拓扑：

    电源 ──[ R_path + jωL_path ]── 节点 ──[ 负载电流 ]
                                       ├──[ 去耦支路 1 ]──┐
                                       ├──[ 去耦支路 2 ]──┼── 参考面
                                       ├──[ 去耦支路 3 ]──┤
                                       └──[ C_plane ]─────┘

- **供电路径** Z_path(f) = R_path + jωL_path。R_path 是供电路径的
  总串联电阻：连接阻抗 + 片面电阻 ρL/W。L_path 是供电路径（平面 +
  过孔 + 焊盘 + 键合）的回路电感。
- **节点** 上并联着：各去耦支路（ESR + jωESL + 1/jωC）、平面对参考
  面的电容 C_plane、负载自身的电容 C_load。

从负载看进去，电流有两条去路：经供电路径流回电源，或经节点上的并联
支路流到参考面。所以**负载看到的传递阻抗是两条通路的并联**：

    Y(f) = 1/Z_path(f) + Y_shunt(f)
    Z(f) = 1 / Y(f)

写成串联（Z_path + Z_node）是错的 —— 那不是电源域的传递阻抗，而是
把供电路径当成了负载的一部分。这个差别直接决定抗谐振的位置：串联
模型下 |Z| 在并联谐振点是**最小值**，而电源域真正要防的抗谐振恰恰
出现在并联谐振点上。

## 为什么路径阻抗只保留 R + jωL

电源域的供电路径在 1e5~1e9 Hz 内由**回路电感**与**直流电阻**决定。
趋肤效应与边沿扩散确实存在，但它们的表达式依赖平面上电流分布的假设
（等宽电流、无限平面），在集总框架里没有对应物；更关键的是它们让
R 与 L 变成频率的函数，抗谐振位置就再也不能与并联 LC 的闭式解直接
比对 —— 闭式解是本工具核对模型接法的硬手段，不能放弃。因此路径模型
只保留集总可核对的 R + jωL，其余物理在文档里说明而不是塞进公式。

## 抗谐振从哪来（这是本工具的核心结论）

节点上并联的所有电容在高频都会因 ESL 变成电感性。总导纳

    Y = 1/(R + jωL) + jωC

的虚部过零给出抗谐振频率：

    ω_p = √(1/(L·C) − (R/L)²)        （R→0 时退化为 1/√(LC)）

抗谐振处的阻抗峰值约等于

    |Z|_peak ≈ L / (R·C)

—— **与总电容成反比**。这就是去耦的全部物理：并联进去的电容把节点
的总电容 C_total 抬高，抗谐振频率按 1/√(L·C_total) 搬低，峰值同时
被压低 L/(R·C_total)。没有去耦时节点只有 C_plane，峰又高又靠不住。

反过来说，去耦也不是越多越好 —— 电容加得太多，各支路的 ESL 主导的
导纳零点会提前，把抗谐振又抬回来，峰值回升。**去耦容值区间**扫描
给出的就是这条曲线的形状：容值不足时峰值受 C_total 限制而偏高，
容值过头时抗谐振被 ESL 支路抬回，最优区间在中间。

## 眼图裕量

供电纹波按纹波 = 2·I_load·|Z|_peak 计算（峰峰值）。目标阻抗
Z_target = 纹波上限 / (2·I_load)。眼图裕量 = 允许纹波上限 − 纹波。

随机源固定 PCG64。随机性只出现在电源噪声的抽样上，同一 seed 下
逐位一致（L1）。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

import numpy as np

# 登记的电源域模型。
PLANE_MODELS = ("rectangular_plane",)

# 登记的负载模型。
LOAD_MODELS = ("current_source", "resistive_load")

# 铜的电阻率（Ω·m）。
COPPER_RESISTIVITY = 1.68e-8

# 真空磁导率与真空介电常数。
MU0 = 4.0e-7 * math.pi
EPS0 = 8.8541878128e-12

# 扫描点数下限。频率扫描点数太少，抗谐振峰会被跳过。
#
# 抗谐振峰的宽度取决于品质因数 Q ≈ ω_p·L/R_path。路径电阻只有毫欧级
# 时 Q 可以上百，峰的宽度只有千分之几，而 1e5~1e9 Hz 的对数均匀网格
# 在 256 点下步长就有 3.7% —— 峰会整个被漏过去，峰值被低估一个数量
# 级。所以下限提到 1024（步长 0.9%），并且还要在峰附近额外细化。
MIN_POINTS = 1024

# 峰值附近额外采样的点数。请求的扫描点之外，在抗谐振点附近按这个
# 密度补一圈采样，保证峰顶不被网格漏掉。
PEAK_REFINE_POINTS = 65

# 登记频段。扫描区间必须覆盖它。
REGISTERED_BAND = (1e5, 1e9)

# 去耦改善幅度的登记下限（相对峰值阻抗的下降比例）。
IMPROVEMENT_FLOOR = 0.5

# 目标阻抗达标频段占比的登记下限。
COMPLIANCE_FLOOR = 0.5


def rng_for(seed: int) -> np.random.Generator:
    """按登记的随机算法构造随机源。"""
    return np.random.Generator(np.random.PCG64(int(seed)))


# ---------- 叠层 ----------

@dataclass
class Layer:
    """一层介质。"""
    name: str
    thickness_m: float
    eps_r: float
    tan_d: float = 0.0


@dataclass
class Stackup:
    """介质叠层。"""
    layers: list[Layer] = field(default_factory=list)
    model: str = "rectangular_plane"

    def thickness(self, name: str | None = None) -> float:
        """总厚度。给了名字就取那一层。"""
        if name:
            for layer in self.layers:
                if layer.name == name:
                    return layer.thickness_m
            raise ValueError("叠层里没有 %s 这一层" % name)
        return sum(layer.thickness_m for layer in self.layers)

    def eps_r(self, name: str | None = None) -> float:
        """有效介电常数。多层时取厚度加权平均。"""
        if name:
            for layer in self.layers:
                if layer.name == name:
                    return layer.eps_r
            raise ValueError("叠层里没有 %s 这一层" % name)
        total = self.thickness()
        if total <= 0:
            raise ValueError("叠层总厚度为零")
        return sum(layer.thickness_m * layer.eps_r
                   for layer in self.layers) / total

    def tan_d(self, name: str | None = None) -> float:
        """有效损耗角正切。厚度加权。"""
        if name:
            for layer in self.layers:
                if layer.name == name:
                    return layer.tan_d
            raise ValueError("叠层里没有 %s 这一层" % name)
        total = self.thickness()
        if total <= 0:
            return 0.0
        return sum(layer.thickness_m * layer.tan_d
                   for layer in self.layers) / total


def validate_stackup(raw) -> Stackup:
    """校验叠层定义。厚度与介电常数非负。"""
    if isinstance(raw, dict):
        model = str(raw.get("model") or "rectangular_plane")
        rows = raw.get("layers")
    else:
        model = "rectangular_plane"
        rows = raw
    if model not in PLANE_MODELS:
        raise ValueError("未登记的电源域模型: " + model)
    if not isinstance(rows, list) or not rows:
        raise ValueError("stackup 不得为空")
    layers: list[Layer] = []
    for i, item in enumerate(rows):
        if not isinstance(item, dict):
            raise ValueError("第 %d 层定义不是对象" % (i + 1))
        name = str(item.get("name") or ("L%d" % (i + 1)))
        thickness = float(item.get("thickness_m") or 0.0)
        eps_r = float(item.get("eps_r") or 0.0)
        tan_d = float(item.get("tan_d") or 0.0)
        if thickness < 0:
            raise ValueError("第 %d 层厚度为负: %s" % (i + 1, thickness))
        if eps_r < 0:
            raise ValueError("第 %d 层介电常数为负: %s" % (i + 1, eps_r))
        if tan_d < 0:
            raise ValueError("第 %d 层损耗角正切为负: %s" % (i + 1, tan_d))
        if thickness == 0.0:
            raise ValueError("第 %d 层厚度为零" % (i + 1))
        layers.append(Layer(name=name, thickness_m=thickness, eps_r=eps_r,
                            tan_d=tan_d))
    return Stackup(layers=layers, model=model)


# ---------- 去耦网络 ----------

@dataclass
class DecouplingCap:
    """一个去耦电容支路：ESR + ESL + C 串联。"""
    name: str
    capacitance_f: float
    esl_h: float
    esr_ohm: float
    enabled: bool = True

    def srf_hz(self) -> float:
        """自谐振频率。"""
        if self.capacitance_f <= 0 or self.esl_h <= 0:
            return 0.0
        return 1.0 / (2.0 * math.pi * math.sqrt(self.capacitance_f * self.esl_h))

    def impedance(self, freq_hz: np.ndarray) -> np.ndarray:
        """支路阻抗（复数）。连续频率表达式。"""
        s = 2j * math.pi * np.asarray(freq_hz, dtype=np.float64)
        return self.esr_ohm + s * self.esl_h + 1.0 / (s * self.capacitance_f)

    def impedance_discretized(self, freq_hz: np.ndarray,
                              dt: float) -> np.ndarray:
        """支路阻抗的**梯形离散化**数值解。

        拉普拉斯域的 s 用梯形代换：s ≈ j(2/T)·tan(ωT/2)。这是完全独立
        于连续频率表达式的一条路线 —— 元件极性、s 与 jω 混用、串联
        并联接错这类实现错误都会在两条路线的比值上暴露。

        dt 足够小时 tan(ωT/2) ≈ ωT/2，数值解收敛到解析解。
        """
        f = np.asarray(freq_hz, dtype=np.float64)
        omega = 2.0 * math.pi * f
        s = 1j * (2.0 / dt) * np.tan(omega * dt / 2.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            return (self.esr_ohm + s * self.esl_h
                    + 1.0 / (s * self.capacitance_f))


@dataclass
class DecouplingNetwork:
    """去耦网络。回路电感串在支路并联之前。"""
    caps: list[DecouplingCap] = field(default_factory=list)
    loop_inductance_h: float = 0.0

    def enabled_caps(self) -> list[DecouplingCap]:
        return [c for c in self.caps if c.enabled]

    def branch_impedance(self, freq_hz: np.ndarray) -> np.ndarray:
        """支路并联后的阻抗（不含回路电感）。"""
        total = np.zeros_like(np.asarray(freq_hz, dtype=np.complex128))
        for cap in self.caps:
            if not cap.enabled:
                continue
            total = total + 1.0 / cap.impedance(freq_hz)
        return 1.0 / total

    def impedance(self, freq_hz: np.ndarray) -> np.ndarray:
        """网络阻抗（含回路电感）。"""
        f = np.asarray(freq_hz, dtype=np.float64)
        omega = 2.0 * math.pi * f
        return 1j * omega * self.loop_inductance_h + self.branch_impedance(f)

    def total_capacitance_f(self) -> float:
        """启用支路的容值之和。"""
        return sum(c.capacitance_f for c in self.caps if c.enabled)


def validate_decoupling(raw, loop_inductance_h: float = 0.0
                        ) -> DecouplingNetwork:
    """校验去耦网络定义。容值、ESL、ESR 齐全且为正。"""
    if not isinstance(raw, list) or not raw:
        raise ValueError("decoupling 不得为空")
    if loop_inductance_h < 0:
        raise ValueError("回路电感为负: %s" % loop_inductance_h)
    caps: list[DecouplingCap] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError("第 %d 个去耦电容定义不是对象" % (i + 1))
        name = str(item.get("name") or ("C%d" % (i + 1)))
        if name in seen:
            raise ValueError("去耦电容名重复: " + name)
        seen.add(name)
        capacitance = float(item.get("capacitance_f") or 0.0)
        esl = float(item.get("esl_h") or 0.0)
        esr = float(item.get("esr_ohm") or 0.0)
        if capacitance <= 0:
            raise ValueError("%s 容值非法: %s" % (name, capacitance))
        if esl < 0:
            raise ValueError("%s 的 ESL 为负: %s" % (name, esl))
        if esr < 0:
            raise ValueError("%s 的 ESR 为负: %s" % (name, esr))
        caps.append(DecouplingCap(name=name, capacitance_f=capacitance,
                                   esl_h=esl, esr_ohm=esr,
                                   enabled=bool(item.get("enabled", True))))
    return DecouplingNetwork(caps=caps,
                             loop_inductance_h=float(loop_inductance_h))


# ---------- 负载 ----------

@dataclass
class LoadModel:
    """负载模型。"""
    model: str = "current_source"
    current_a: float = 0.0
    """负载电流幅值（峰值）。"""
    load_ohm: float = 0.0
    """负载等效电阻（并联在节点上）。"""
    capacitance_f: float = 0.0
    """负载自身的电容（芯片的去耦电容）。"""
    noise_a: float = 0.0
    """电源噪声电流幅值（用于纹波抽样）。"""


def validate_load(raw) -> LoadModel:
    """校验负载模型。"""
    if isinstance(raw, dict):
        model = str(raw.get("model") or "current_source")
        current = float(raw.get("current_a") or 0.0)
        load_ohm = float(raw.get("load_ohm") or 0.0)
        capacitance = float(raw.get("capacitance_f") or 0.0)
        noise = float(raw.get("noise_a") or 0.0)
    else:
        model = "current_source"
        current = 0.0
        load_ohm = 0.0
        capacitance = 0.0
        noise = 0.0
    if model not in LOAD_MODELS:
        raise ValueError("未登记的负载模型: " + model)
    if current < 0:
        raise ValueError("负载电流为负: %s" % current)
    if load_ohm < 0:
        raise ValueError("负载电阻为负: %s" % load_ohm)
    if capacitance < 0:
        raise ValueError("负载电容为负: %s" % capacitance)
    if noise < 0:
        raise ValueError("噪声电流为负: %s" % noise)
    return LoadModel(model=model, current_a=current, load_ohm=load_ohm,
                     capacitance_f=capacitance, noise_a=noise)


# ---------- 频段 ----------

@dataclass
class FreqRange:
    """频率扫描区间（对数均匀）。"""
    f_min: float = 1e5
    f_max: float = 1e9
    points: int = 1024

    def grid(self) -> np.ndarray:
        return np.logspace(math.log10(self.f_min), math.log10(self.f_max),
                           self.points)


def validate_freq_range(raw, points: int) -> FreqRange:
    """校验扫描区间。正频率区间。"""
    if not isinstance(raw, dict):
        raise ValueError("freq_range 必须是对象")
    f_min = float(raw.get("f_min") or raw.get("min") or 0.0)
    f_max = float(raw.get("f_max") or raw.get("max") or 0.0)
    n = int(raw.get("points") or points or MIN_POINTS)
    if f_min <= 0 or f_max <= 0:
        raise ValueError("扫描区间必须是正频率: [%s, %s]" % (f_min, f_max))
    if f_max <= f_min:
        raise ValueError("扫描区间上界必须大于下界")
    if n < MIN_POINTS:
        raise ValueError("扫描点数不得少于 %d" % MIN_POINTS)
    return FreqRange(f_min=f_min, f_max=f_max, points=n)


# ---------- 平面通路 ----------

def sheet_resistance(length_m: float, width_m: float) -> float:
    """片面电阻 ρL/W。"""
    return COPPER_RESISTIVITY * length_m / width_m


def plane_capacitance(stackup: Stackup, width_m: float,
                      length_m: float) -> float:
    """平面对参考平面的电容。"""
    h = stackup.thickness()
    return EPS0 * stackup.eps_r() * width_m * length_m / h


def plane_pair_inductance_h(separation_m: float, path_length_m: float,
                             plane_width_m: float) -> float:
    """平面对（平行板）的回路电感。

    电流从电源平面走到负载再经参考平面回来，回路围出的面积是
    A = 路径长度 × 面间距。平行板对的回路电感按 L ≈ μ0·h·ℓ/W 给：
    h 是面间距，ℓ 是电流路径长度，W 是平面的有效宽度。

    这不是精确解，但量级正确，且让抗谐振频率真的跟板子的几何有关 ——
    换一块板、挪一个端口，抗谐振就挪。这比一个写死的缺省电感强得多。
    """
    h = max(float(separation_m), 1e-9)
    length = max(float(path_length_m), 1e-9)
    width = max(float(plane_width_m), 1e-9)
    return MU0 * h * length / width


def via_inductance_h(height_m: float, radius_m: float) -> float:
    """单个过孔的寄生电感。

    圆柱形过孔的近似式 L ≈ μ0·h/(2π)·ln(1 + h/r)。过孔高度等于介质
    厚度，半径是孔半径。
    """
    h = max(float(height_m), 1e-9)
    r = max(float(radius_m), 1e-9)
    return MU0 * h / (2.0 * math.pi) * math.log(1.0 + h / r)


def trace_loop_inductance_h(length_m: float, separation_m: float) -> float:
    """走线在参考平面上方的回路电感（每米）。

    走线与其镜像电流围成的回路面积是 ℓ×h，周长约 2ℓ，于是 L ≈ μ0·h/2
    每米。走线越靠近参考平面，h 越小，回路电感越小。
    """
    h = max(float(separation_m), 1e-9)
    return MU0 * h / 2.0 * max(float(length_m), 0.0)


def target_impedance_ohm(freq_hz: np.ndarray, r_target_ohm: float,
                          c_target_f: float) -> np.ndarray:
    """频率相关的目标阻抗 Ztarget(f) = Rtarget/(2π·f·C)。

    这是**需求给定的口径**，与工具内部「纹波上限/(2·I)」的另一种口径
    不是一回事：前者随频率下降，后者与频率无关。交付 CSV 的
    target_z_ohm 列用的是这一支。
    """
    f = np.asarray(freq_hz, dtype=np.float64)
    if r_target_ohm <= 0 or c_target_f <= 0:
        return np.zeros_like(f)
    return float(r_target_ohm) / (2.0 * math.pi * f * float(c_target_f))


def path_impedance(stackup: Stackup, width_m: float, length_m: float,
                   connection_ohm: float, path_inductance_h: float,
                   freq_hz: np.ndarray) -> np.ndarray:
    """供电路径的阻抗（复数）。

    R_path = 连接阻抗 + 片面电阻 ρL/W（频率无关）。
    jωL_path：供电路径（平面 + 过孔 + 焊盘 + 键合）的回路电感。

    趋肤与边沿扩散项不进这个式子，原因见模块说明：它们依赖平面上
    电流分布的假设，集总框架下没有对应物，且会让抗谐振位置无法与并联
    LC 的闭式解比对。
    """
    f = np.asarray(freq_hz, dtype=np.float64)
    omega = 2.0 * math.pi * f
    return (float(connection_ohm) + sheet_resistance(length_m, width_m)
            + 1j * omega * float(path_inductance_h))


def path_dc_impedance(stackup: Stackup, width_m: float, length_m: float,
                      connection_ohm: float) -> float:
    """供电路径的直流极限。频率趋零时电感、电容都消失。"""
    return float(connection_ohm) + sheet_resistance(length_m, width_m)


# 旧名保留：判据按「平面直流电阻」引用这个名字。
plane_dc_impedance = path_dc_impedance


def anti_resonance_hz(path_inductance_h: float, capacitance_f: float,
                       resistance_ohm: float = 0.0) -> float:
    """抗谐振频率（闭式解）。

    供电路径的回路电感 L 与节点上的总电容 C 构成**并联**谐振。
    总导纳 Y = 1/(R + jωL) + jωC 的虚部为零给出

        ω_p = √(1/(L·C) − (R/L)²)

    R 是回路里的总串联电阻（供电路径的直流电阻）。R → 0 时退化为
    1/√(LC)。当 R/L 太大以至根号内为负时，并联谐振不存在，返回 0。

    这个式子里 L 与 C 的位置是确定的：电感在路径上串、电容在节点上
    并。接成串联会得到完全不同的式子，所以这条闭式解可以当作「接法
    核对」用：数值求出的抗谐振位置必须与它一致。
    """
    if path_inductance_h <= 0 or capacitance_f <= 0:
        return 0.0
    omega_sq = 1.0 / (path_inductance_h * capacitance_f)
    if resistance_ohm > 0:
        omega_sq -= (resistance_ohm / path_inductance_h) ** 2
    if omega_sq <= 0:
        return 0.0
    return math.sqrt(omega_sq) / (2.0 * math.pi)


def anti_resonance_peak_ohm(path_inductance_h: float, capacitance_f: float,
                             resistance_ohm: float) -> float:
    """抗谐振处的阻抗峰值（闭式解）。

    抗谐振点上 Y 的实部约等于 R/(ω_p²L²) ≈ R·C/L，所以
    |Z|_peak ≈ L/(R·C)。这个式子给出「去耦为什么有用」的直接证据：
    峰值与总电容成反比。
    """
    if path_inductance_h <= 0 or capacitance_f <= 0 or resistance_ohm <= 0:
        return 0.0
    return path_inductance_h / (resistance_ohm * capacitance_f)


# ---------- 分析 ----------

@dataclass
class ImpedanceResult:
    """阻抗扫描结果。"""
    freq_hz: np.ndarray | None = None
    impedance: np.ndarray | None = None
    """负载看到的总传递阻抗。"""
    path_only: np.ndarray | None = None
    """供电路径阻抗。"""
    node_impedance: np.ndarray | None = None
    """节点对地支路的等效阻抗。"""
    decoupling_impedance: np.ndarray | None = None
    """去耦网络自身的等效阻抗。"""
    admittance: np.ndarray | None = None
    """总导纳。"""
    digest: str = ""
    """阻抗曲线的摘要（L1 逐位一致用）。"""

    def peak_magnitude(self) -> float:
        if self.impedance is None or self.impedance.size == 0:
            return 0.0
        return float(np.max(np.abs(self.impedance)))

    def peak_frequency(self) -> float:
        if self.impedance is None or self.impedance.size == 0:
            return 0.0
        idx = int(np.argmax(np.abs(self.impedance)))
        return float(self.freq_hz[idx])

    def node_peak_frequency(self) -> float:
        """抗谐振频率（总导纳模最小处）。"""
        if self.admittance is None or self.admittance.size == 0:
            return 0.0
        idx = int(np.argmin(np.abs(self.admittance)))
        return float(self.freq_hz[idx])

    def compliance_fraction(self, target_ohm: float) -> float:
        """满足目标阻抗的频段占比。"""
        if self.impedance is None or self.impedance.size == 0:
            return 0.0
        if target_ohm <= 0:
            return 0.0
        ok = np.abs(self.impedance) <= target_ohm
        return float(np.count_nonzero(ok) / ok.size)


@dataclass
class EyeMargin:
    """眼图裕量。"""
    ripple_v: float = 0.0
    ripple_limit_v: float = 0.0
    margin_v: float = 0.0
    margin_ratio: float = 0.0
    frequency_hz: float = 0.0
    target_impedance_ohm: float = 0.0


def node_capacitance_total(stackup: Stackup, network: DecouplingNetwork,
                           load: LoadModel, width_m: float,
                           length_m: float) -> float:
    """节点上的总电容：去耦支路 + 平面电容 + 负载电容。

    这是抗谐振闭式解里的 C。它与去耦支路的 ESL 无关 —— ESL 在支路
    内部，不改变支路的低频容性。
    """
    total = network.total_capacitance_f()
    total += plane_capacitance(stackup, width_m, length_m)
    total += load.capacitance_f
    return total


def _shunt_admittance(stackup: Stackup, network: DecouplingNetwork,
                       load: LoadModel, width_m: float, length_m: float,
                       freq: np.ndarray) -> np.ndarray:
    """节点对地支路的总导纳。"""
    omega = 2.0 * math.pi * freq
    c_plane = plane_capacitance(stackup, width_m, length_m)
    y = 1j * omega * (c_plane + load.capacitance_f)
    if load.load_ohm > 0:
        y = y + 1.0 / load.load_ohm
    for cap in network.caps:
        if not cap.enabled:
            continue
        y = y + 1.0 / cap.impedance(freq)
    # 去耦回路电感（封装与焊盘的公共回路）串在支路并联之前：先求支路
    # 并联阻抗，再串上回路电感，最后才并到节点上。
    if network.loop_inductance_h > 0 and network.enabled_caps():
        z_loop = 1j * omega * network.loop_inductance_h
        y_branch = 0.0
        for cap in network.caps:
            if not cap.enabled:
                continue
            y_branch = y_branch + 1.0 / cap.impedance(freq)
        y = y + 1.0 / (z_loop + 1.0 / y_branch)
    return y


def analyze_at(stackup: Stackup, network: DecouplingNetwork,
               load: LoadModel, width_m: float, length_m: float,
               connection_ohm: float, path_inductance_h: float,
               freq_hz: np.ndarray) -> ImpedanceResult:
    """在**给定的频点序列**上求负载看到的传递阻抗。

    与 `analyze` 的区别：`analyze` 在对数均匀网格上扫描并在抗谐振峰
    附近细化，`analyze_at` 严格按传入的频点求值，一个点都不多、一个
    点都不少。

    交付 CSV 的频点必须走这条路线：需求给的是「10MHz~2GHz 共 200 个
    严格递增对数点」，从计算域插值出来的阻抗不是那个频点上的真实端口
    阻抗 —— 抗谐振峰只有千分之几宽，插值会把峰顶抹平，交付的表与
    结论就对不上了。

    返回的 ImpedanceResult 的 freq_hz 就是传入的频点，不做细化。
    """
    freq = np.asarray(freq_hz, dtype=np.float64)
    return _analyze_on_grid(stackup, network, load, width_m, length_m,
                            connection_ohm, path_inductance_h, freq)


def analyze(stackup: Stackup, network: DecouplingNetwork, load: LoadModel,
            width_m: float, length_m: float, connection_ohm: float,
            path_inductance_h: float,
            freq_range: FreqRange) -> ImpedanceResult:
    """扫描频段，求电源域传递阻抗.

    path_inductance_h 是供电路径的回路电感。它与节点上的总电容构成
    并联谐振 —— 电源域的抗谐振（阻抗峰）就在这个点上，去耦网络的作用
    是把它压下去。

    请求的扫描点之外，还在抗谐振点附近补一圈细化采样（见
    `refine_peak`）。抗谐振峰只有千分之几宽，粗网格会把峰顶漏掉，
    峰值被低估一个数量级 —— 那样的峰值拿去做裕量判断是不可靠的。
    """
    freq = freq_range.grid()
    result = _analyze_on_grid(stackup, network, load, width_m, length_m,
                              connection_ohm, path_inductance_h, freq)
    # 两轮细化。粗网格上的导纳零点可能偏离真零点一个网格步长，第一轮
    # 的窗口未必罩得住整个峰；第二轮用合并后的网格重新定位，窗口就
    # 落在真正的峰附近了。
    for _ in range(2):
        refined = refine_peak(stackup, network, load, width_m, length_m,
                              connection_ohm, path_inductance_h,
                              result, freq_range)
        if refined is None or not refined.size:
            break
        merged = np.sort(np.concatenate([freq, refined]))
        result = _analyze_on_grid(stackup, network, load, width_m, length_m,
                                  connection_ohm, path_inductance_h, merged)
        freq = merged
    return result


def _analyze_on_grid(stackup: Stackup, network: DecouplingNetwork,
                     load: LoadModel, width_m: float, length_m: float,
                     connection_ohm: float, path_inductance_h: float,
                     freq: np.ndarray) -> ImpedanceResult:
    """在给定频率网格上求负载看到的传递阻抗。

    负载电流的去向有两条：经供电路径流回电源，或经节点上的并联支路
    流到参考面。两条通路并联：

        Y = 1/Z_path + Y_shunt
        Z = 1/Y

    抗谐振（峰值）就出现在总导纳穿过零点、总阻抗发散的地方 —— 这正是
    电源域要防的东西。
    """
    z_path = path_impedance(stackup, width_m, length_m, connection_ohm,
                            path_inductance_h, freq)
    y_shunt = _shunt_admittance(stackup, network, load, width_m, length_m,
                                 freq)
    y_total = 1.0 / z_path + y_shunt
    total = 1.0 / y_total

    # 节点对地支路的等效阻抗（供分析与作图）。
    with np.errstate(divide="ignore", invalid="ignore"):
        z_node = 1.0 / y_shunt
        # 去耦网络自身的等效阻抗（不含平面电容与负载）。
        omega = 2.0 * math.pi * freq
        c_plane = plane_capacitance(stackup, width_m, length_m)
        y_dec = (y_shunt - 1j * omega * (c_plane + load.capacitance_f)
                 - (1.0 / load.load_ohm if load.load_ohm > 0 else 0.0))
        z_dec = 1.0 / y_dec

    digest = hashlib.sha256(
        np.asarray(total, dtype=np.complex128).tobytes()).hexdigest()
    return ImpedanceResult(freq_hz=freq, impedance=total, path_only=z_path,
                            node_impedance=z_node, decoupling_impedance=z_dec,
                            admittance=y_total, digest=digest)


def refine_peak(stackup: Stackup, network: DecouplingNetwork,
                load: LoadModel, width_m: float, length_m: float,
                connection_ohm: float, path_inductance_h: float,
                result: ImpedanceResult, freq_range: FreqRange
                ) -> np.ndarray | None:
    """在抗谐振点附近补一圈细化采样点。

    抗谐振峰的定位不能靠「|Z| 在粗网格上的最大值」—— 峰很窄。电源域
    的抗谐振是并联谐振，品质因数 Q ≈ ω_p·L/R_path；路径电阻只有毫欧级
    时 Q 可以上百，峰的宽度只有千分之几，而 1e5~1e9 Hz 的对数网格在
    1024 点下步长是 0.9% —— 峰顶整个被漏过去，峰值被低估一个数量级。

    峰的正确位置由**总导纳的零点**给出：|Z| = 1/|Y|，所以 |Z| 的极大
    点就在 |Y| 的极小点附近。这里先用粗网格上的 |Y| 极小点定位抗谐振
    频率，再在该频率两侧取若干个网格步长的窗口，用密集对数网格重新
    采样，返回这些新增频点。
    """
    if result.admittance is None or result.admittance.size < 3:
        return None
    freq = np.asarray(result.freq_hz, dtype=np.float64)
    idx = int(np.argmin(np.abs(result.admittance)))
    if idx <= 0 or idx >= freq.size - 1:
        return None
    lo = freq[max(idx - 4, 0)]
    hi = freq[min(idx + 4, freq.size - 1)]
    lo = max(lo, freq_range.f_min)
    hi = min(hi, freq_range.f_max)
    if hi <= lo:
        return None
    fine = np.logspace(math.log10(lo), math.log10(hi),
                       int(PEAK_REFINE_POINTS))
    return fine[~np.isin(fine, freq)]


def susceptance_zero_hz(result: ImpedanceResult) -> float:
    """总导纳虚部过零的频率（抗谐振位置的数值解）。

    Y 的虚部从负变正的那次过零就是抗谐振点。用网格上的符号变化定位，
    再在变号区间内线性插值细化。它与闭式解
    √(1/(LC) − (R/L)²)/(2π) 独立 —— 数值解走的是完整导纳的虚部，闭式
    解走的是化简后的并联 LC 关系，所以两者可比就说明模型接法对。
    """
    if result.admittance is None or result.admittance.size < 3:
        return 0.0
    freq = np.asarray(result.freq_hz, dtype=np.float64)
    imag = np.imag(result.admittance)
    best = 0.0
    best_abs = float("inf")
    for i in range(freq.size - 1):
        a, b = imag[i], imag[i + 1]
        if not (a < 0.0 <= b):
            continue
        if b == a:
            candidate = freq[i]
        else:
            candidate = freq[i] + (freq[i + 1] - freq[i]) * (-a) / (b - a)
        # 在候选点上看 |Y|，取最小的那次过零 —— 那是主抗谐振。
        total = 1.0 / result.admittance
        idx = int(np.argmin(np.abs(total[max(i - 1, 0):i + 2])))
        magnitude = float(np.abs(total[max(i - 1, 0) + idx]))
        if magnitude < best_abs:
            best_abs = magnitude
            best = candidate
    return best


def eye_margin(result: ImpedanceResult, load: LoadModel,
               ripple_limit_v: float) -> EyeMargin:
    """按阻抗峰处的纹波给出眼图裕量。

    纹波（峰峰值）= 2·I_load·|Z|_peak。目标阻抗 = 纹波上限 / (2·I)。
    """
    if result.impedance is None or result.impedance.size == 0:
        return EyeMargin()
    peak = result.peak_magnitude()
    ripple = 2.0 * load.current_a * peak
    limit = float(ripple_limit_v)
    margin = limit - ripple
    target = limit / (2.0 * load.current_a) if load.current_a > 0 else 0.0
    return EyeMargin(ripple_v=ripple, ripple_limit_v=limit, margin_v=margin,
                     margin_ratio=(margin / limit if limit > 0 else 0.0),
                     frequency_hz=result.peak_frequency(),
                     target_impedance_ohm=target)


def sensitivity_scan(stackup: Stackup, network: DecouplingNetwork,
                     load: LoadModel, width_m: float, length_m: float,
                     connection_ohm: float, path_inductance_h: float,
                     freq_range: FreqRange) -> list[dict]:
    """逐支路灵敏度扫描。

    对每支去耦电容分别测试开启与关闭，给出频段峰值阻抗的变化。变化
    越大，该支路对峰值阻抗的贡献越大。
    """
    rows: list[dict] = []
    baseline = analyze(stackup, network, load, width_m, length_m,
                       connection_ohm, path_inductance_h, freq_range)
    base_peak = baseline.peak_magnitude()
    for cap in network.caps:
        original = cap.enabled
        cap.enabled = False
        without = analyze(stackup, network, load, width_m, length_m,
                          connection_ohm, path_inductance_h, freq_range)
        cap.enabled = original
        without_peak = without.peak_magnitude()
        rows.append({
            "name": cap.name,
            "capacitance_nf": cap.capacitance_f * 1e9,
            "esl_nh": cap.esl_h * 1e9,
            "esr_mohm": cap.esr_ohm * 1e3,
            "srf_mhz": cap.srf_hz() / 1e6,
            "peak_with_ohm": base_peak,
            "peak_without_ohm": without_peak,
            # 正值表示这一支路在压低峰值阻抗（关掉它峰值反而升高）。
            "improvement_ratio": ((without_peak - base_peak) / without_peak
                                  if without_peak > 0 else 0.0),
        })
    rows.sort(key=lambda r: r["improvement_ratio"], reverse=True)
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    return rows


def path_inductance_sweep(stackup: Stackup, network: DecouplingNetwork,
                          load: LoadModel, width_m: float, length_m: float,
                          connection_ohm: float, base_path_h: float,
                          freq_range: FreqRange,
                          factors: np.ndarray | None = None
                          ) -> list[dict]:
    """供电路径电感的扫描。

    路径电感 L 增大时，它与节点总电容 C 构成的并联谐振（抗谐振）频
    率按 √(1/(LC) − (R/L)²) 下降。这条单调性是**严格可证**的 —— 与去
    耦支路开关那种「多模网络里不成立」的经验单调性不同，它对模型的接
    法是硬核对：L 与 C 接成串联时谐振频率根本不会这样移动。

    所以登记册里的「参数扫描的单调性检查」落在这条扫描上。

    每个扫描点同时给出两组结果：

    - **裸平面**（去耦与负载电容全关）：节点上只有 C_plane，抗谐振
      频率有闭式解。单调性与闭式解核对都用这一组。
    - **加去耦**：节点电容变大，抗谐振点搬低，峰值被压下。
    """
    if factors is None:
        factors = np.array([0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0])
    rows: list[dict] = []
    c_plane = plane_capacitance(stackup, width_m, length_m)
    r_path = path_dc_impedance(stackup, width_m, length_m, connection_ohm)
    bare_network = DecouplingNetwork(
        caps=[DecouplingCap(name=c.name, capacitance_f=c.capacitance_f,
                             esl_h=c.esl_h, esr_ohm=c.esr_ohm, enabled=False)
              for c in network.caps],
        loop_inductance_h=network.loop_inductance_h)
    bare_load = LoadModel(model=load.model, current_a=load.current_a,
                           load_ohm=load.load_ohm, capacitance_f=0.0,
                           noise_a=load.noise_a)
    for factor in factors:
        path_h = float(base_path_h) * float(factor)
        bare = analyze(stackup, bare_network, bare_load, width_m, length_m,
                       connection_ohm, path_h, freq_range)
        full = analyze(stackup, network, load, width_m, length_m,
                       connection_ohm, path_h, freq_range)
        rows.append({
            "factor": float(factor),
            "path_inductance_h": path_h,
            "peak_impedance_ohm": full.peak_magnitude(),
            "peak_frequency_hz": full.peak_frequency(),
            "bare_peak_impedance_ohm": bare.peak_magnitude(),
            "bare_peak_frequency_hz": susceptance_zero_hz(bare),
            "analytic_resonance_hz": anti_resonance_hz(path_h, c_plane,
                                                        r_path),
            "analytic_peak_ohm": anti_resonance_peak_ohm(path_h, c_plane,
                                                          r_path),
        })
    return rows


def capacitance_sweep(stackup: Stackup, network: DecouplingNetwork,
                      load: LoadModel, width_m: float, length_m: float,
                      connection_ohm: float, path_inductance_h: float,
                      freq_range: FreqRange,
                      points: int = 24) -> list[dict]:
    """去耦总容值的扫描曲线。

    把网络里所有支路的容值同乘一个系数（ESL 同步缩放，SRF 不变），
    看频段峰值阻抗随总容值怎么走。

    这条曲线**不是单调的**：容值不足时峰值受总电容限制而偏高，容值
    过头时各支路 ESL 主导的导纳零点把抗谐振抬回来，峰值回升。所以
    登记册的单调性判据不落在这条曲线上（见 `path_inductance_sweep`）。
    这条扫描只用来给出「去耦容值区间」这一结论本身。
    """
    rows: list[dict] = []
    reference = network.total_capacitance_f()
    if reference <= 0:
        return rows
    for factor in np.linspace(0.0, 4.0, int(points)):
        scaled = scale_caps(network, float(factor))
        result = analyze(stackup, scaled, load, width_m, length_m,
                         connection_ohm, path_inductance_h, freq_range)
        rows.append({
            "scale_factor": float(factor),
            "total_capacitance_nf": (reference * factor) * 1e9,
            "peak_impedance_ohm": result.peak_magnitude(),
            "peak_frequency_hz": result.peak_frequency(),
        })
    return rows


def scale_caps(network: DecouplingNetwork,
               factor: float) -> DecouplingNetwork:
    """按系数缩放网络里所有启用支路的容值，返回新网络。

    容值与 ESL **同步缩放**，支路的自谐振频率保持不变 —— 这样扫描
    的才是「容值」这一个变量，不会因为 SRF 漂移而在频段里搬出新的
    抗谐振，把曲线的形状搅乱。

    系数为 0 时全部支路停用（容值为零的电容是开路，不是零欧姆短路）。
    """
    if factor <= 0:
        return DecouplingNetwork(
            caps=[DecouplingCap(name=c.name, capacitance_f=c.capacitance_f,
                                 esl_h=c.esl_h, esr_ohm=c.esr_ohm, enabled=False)
                  for c in network.caps],
            loop_inductance_h=network.loop_inductance_h)
    caps = []
    for cap in network.caps:
        if not cap.enabled:
            caps.append(DecouplingCap(name=cap.name,
                                       capacitance_f=cap.capacitance_f,
                                       esl_h=cap.esl_h, esr_ohm=cap.esr_ohm,
                                       enabled=False))
            continue
        caps.append(DecouplingCap(name=cap.name,
                                   capacitance_f=cap.capacitance_f * factor,
                                   esl_h=cap.esl_h * factor,
                                   esr_ohm=cap.esr_ohm, enabled=True))
    return DecouplingNetwork(caps=caps,
                              loop_inductance_h=network.loop_inductance_h)


def ripple_samples(result: ImpedanceResult, load: LoadModel,
                    n_samples: int, seed: int) -> np.ndarray:
    """纹波的时间波形抽样。

    电源噪声电流是唯一的随机成分，由种子决定。频域合成：各频点的
    阻抗模乘以噪声电流谱，白噪声近似，再反变换到时域。
    """
    rng = rng_for(seed)
    freq = np.asarray(result.freq_hz, dtype=np.float64)
    impedance = np.asarray(result.impedance, dtype=np.complex128)
    if freq.size == 0:
        return np.zeros(0)
    magnitude = np.abs(impedance)
    # 抗谐振点上 |Z| 发散（|Y| 过零），那是数学上的无穷，不是可抽样的
    # 噪声成分。留着它会把后面的 FFT 变成 NaN —— 波形全废，而波形只是
    # 纹波的可视化，峰值结论另有出处。这里把非有限值置零。
    magnitude = np.where(np.isfinite(magnitude), magnitude, 0.0)
    spectrum = magnitude * load.noise_a * rng.normal(0.0, 1.0, size=freq.size)
    uniform = np.linspace(freq[0], freq[-1], freq.size)
    magnitude = np.interp(uniform, freq, spectrum)
    signal = np.fft.irfft(magnitude, n=freq.size)
    peak = float(np.max(np.abs(signal))) if signal.size else 0.0
    if peak > 0 and np.isfinite(peak):
        signal = signal / peak
    return signal[:int(n_samples)] if n_samples < signal.size else signal


def eye_waveform(result: ImpedanceResult, load: LoadModel,
                 n_samples: int = 2048, seed: int = 0) -> np.ndarray:
    """供电纹波的时域波形（眼图用）。"""
    return ripple_samples(result, load, n_samples, seed)


def summarize(result: ImpedanceResult, margin: EyeMargin,
              scan_rows: list[dict], bare_peak: float,
              path_rows: list[dict] | None = None,
              cap_rows: list[dict] | None = None) -> dict:
    """结果的 JSON 化摘要。"""
    return {
        "n_freq_points": (int(result.freq_hz.size)
                          if result.freq_hz is not None else 0),
        "peak_magnitude_ohm": result.peak_magnitude(),
        "peak_frequency_hz": result.peak_frequency(),
        "node_peak_frequency_hz": result.node_peak_frequency(),
        "susceptance_zero_hz": susceptance_zero_hz(result),
        "peak_without_decoupling_ohm": bare_peak,
        "compliance_fraction": result.compliance_fraction(
            margin.target_impedance_ohm),
        "target_impedance_ohm": margin.target_impedance_ohm,
        "ripple_v": margin.ripple_v,
        "ripple_limit_v": margin.ripple_limit_v,
        "margin_v": margin.margin_v,
        "margin_ratio": margin.margin_ratio,
        "margin_frequency_hz": margin.frequency_hz,
        "sensitivity": scan_rows,
        "path_inductance_sweep": path_rows or [],
        "capacitance_sweep": cap_rows or [],
    }


def digest_of(payload: dict) -> str:
    """结果摘要哈希。"""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
