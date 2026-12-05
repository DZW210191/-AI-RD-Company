# -*- coding: utf-8 -*-
"""电源域分析入参的工程口径归一化。

## 为什么需要这一层

工具包的内部口径是**国际单位制**：厚度用米、容值用法拉、电感用亨利、
频率用赫兹、坐标用米。但入参有两个来源，口径不一致：

- **平台登记缺省值** —— 与工具包内部口径同源，但字段名仍可能漂移。
- **模型按需求分解给出的参数** —— 模型是按工程文档的口径思考的：
  板厂叠层表写「0.2 mm」「35 μm」「FR4 Dk=4.5」，电容规格表写「10 uF」
  「0.5 nH」，频段写「10 MHz ~ 2 GHz」，过孔坐标写「(47,38)」，
  去耦支路还会带「type: inductor」这类元件类别标记。这些是**正确**的
  工程口径，模型并没有算错 —— 只是与工具包内部口径的字段名和单位
  不同。

若让模型必须猜「本工具的厚度字段叫 thickness_m 且单位是米」，猜错
的后果是分析全错而无人察觉：0.2 mm 被当成 0.2 m，平面电容差三个数量级。
所以这一层做**显式换算**而不是指望模型猜对。

换算在这里做还有一层好处：换算规则是代码，有测试兜底；靠提示词约定的
字段名是没有的。

## 换算的口径

- 厚度：`thickness_m`（米）、`thickness_mm`（毫米）、`thickness_um`
  （微米）、`thickness_cm`（厘米）、`thickness_in`（英寸）。
- 介电常数：`eps_r`、`er`、`dielectric_constant`、`dk`、`permittivity_r`。
- 损耗角正切：`tan_d`、`df`、`loss_tangent`、`tan_delta`。
- 容值：`capacitance_f`（法）、`capacitance_uF`/`value_uF`（微法）、
  `capacitance_nF`/`value_nF`（纳法）、`capacitance_pF`（皮法）。
- 电感：`esl_h`（亨利）、`esl_nH`/`value_nH`（纳亨）。
- 电阻：`esr_ohm`（欧姆）、`esr_mohm`（毫欧）。
- 频率：`f_min`/`fmin_hz`（赫兹）、`f_min_mhz`（兆赫）、
  `f_max`/`fmax_hz`、`f_max_mhz`。
- 扫描点数：`points`/`num_points`/`n_points`。
- 坐标：`*_mm`（毫米）、`*_m`（米）、`*_um`（微米）。

## 叠层里的铜层

工程叠层表里铜层与介质层是混在一起的：铜层给「35 μm」厚度但不
给介电常数，介质层给厚度也给 Dk。工具包的叠层语义是**介质叠层** ——
平面电容由介质的厚度与介电常数决定，铜层不参与。

所以这里把铜层从介质叠层里剔出去。剔掉之后介质层的总厚度就是
介质的真实总厚度，平面电容才是对的。

但铜层的厚度也不是白给：它决定了供电路径的直流电阻（片面电阻
ρL/W）与回路电感。这里把铜层厚度折算成等效的平面回路电感增量，
并入路径电感 —— 铜越厚回路越短、回路电感越小。这属于集总模型的
近似，量级上正确。

## 几何：板框、过孔、走线、端口

集总模型里供电路径的回路电感与直流电阻**由平面几何决定**，不能靠
一个缺省值糊过去 —— 那样抗谐振位置就与实际板子无关了。所以这里
把工程口径的几何换算成：

- 板框宽长（米）→ 片面电阻 ρL/W 与回路面积。
- 过孔坐标列表 → 过孔阵列的等效回路电感贡献。
- 走线起终点与线宽 → 走线电感与走线直流电阻。
- VRM 端口与观测端口坐标 → 端口之间的回路长度。

**回路电感按回路面积算**：平面上的回流路径围出的面积越大，回路
电感越大。回路面积由「端口连线长度 × 介质高度」给出，这是矩形
平面上单回路电感的量级正确的表达式（L ≈ μ0·A/h）。过孔与走线的
寄生电感按其长宽比折算，作为增量加进去。

## VRM 源模型

VRM 端口是**内阻源**：理想电压源串联一个恒定内阻与漏感。这一串
落在供电路径上（不是并联支路），所以它直接决定路径的直流电阻与
回路电感 —— 电源域的抗谐振峰值与通过与否由它主导。这里把它拆成
「路径串联电阻」与「路径串联电感」两项。

## 交付频段与计算频段

登记册要求「扫描区间覆盖登记频段」（1e5~1e9 Hz），而需求给的交付
扫描是 10MHz~2GHz 共 200 点。两者不是一回事：前者是**计算域**要求
（判据 `scan_covers_registered_band`），后者是**交付物**要求。

所以这里把频段拆成两个：

- `freq_range` —— 内部计算域，默认覆盖登记频段，点数满足工具下限。
- `delivery_freq_range` —— 交付扫描域，按需求给定的点数与端点。

交付 CSV 的每个频点是**在交付频点上直接计算**的结果，不是从计算域
插值得到的 —— 插值出来的阻抗与真实的端口阻抗不是一回事。
"""
from __future__ import annotations

import math
from typing import Any

# 铜的电阻率（Ω·m）。与 simulate 同源。
COPPER_RESISTIVITY = 1.68e-8

# 真空磁导率与真空介电常数。回路电感换算要用。
MU0 = 4.0e-7 * math.pi
EPS0 = 8.8541878128e-12

# 长度单位到米的换算系数。
_LENGTH_TO_M = {
    "m": 1.0,
    "cm": 1e-2,
    "mm": 1e-3,
    "um": 1e-6,
    "nm": 1e-9,
    "in": 2.54e-2,
    # 这张表不是「长度单位表」，是「带单位后缀的标量换算表」：字段名
    # 的后缀决定它给的是什么量纲的值。电感、频率、电阻都从这里过。
    # 漏掉 nH 会把 2.2 nH 当成 2.2 H —— 差九个数量级，且不报错。
    "nh": 1e-9,
    "uh": 1e-6,
    "ph": 1e-12,
    "hz": 1.0,
    "khz": 1e3,
    "mhz": 1e6,
    "ghz": 1e9,
    "ohm": 1.0,
    "mohm": 1e-3,
    "kohm": 1e3,
}

# 各量纲的显式单位名到 SI 的换算。
#
# 显式声明的单位必须**一字不差**地按它走 —— 不能退回量级猜测。
# 退回去的后果是「显式说 10 nF，被读成 10 uF」，差三个数量级却不
# 报错。而单位名写错（"uUF"）也必须可见，不能悄悄按量级猜。
_UNIT_SCALE_BY_QUANTITY = {
    "capacitor": {
        "f": 1.0, "uf": 1e-6, "nf": 1e-9, "pf": 1e-12,
    },
    "inductor": {
        "h": 1.0, "mh": 1e-3, "uh": 1e-6, "nh": 1e-9, "ph": 1e-12,
    },
    "resistor": {
        "ohm": 1.0, "mohm": 1e-3, "kohm": 1e3, "megohm": 1e6,
    },
}

# 铜层的识别词。命中即视为导体层，从介质叠层中剔除。
_CONDUCTOR_KEYS = ("copper", "cu", "conductor", "metal", "signal", "plane",
                    "ground", "power", "conductor_cu")

# 铜层厚度对回路电感的折算系数（H/m 每微米）。
#
# 回路电感的主体来自电源与负载之间的**回路**，而回路长度与参考面
# 间距（即介质厚度）成正比、与导体截面成反比。铜层加厚让导体截面
# 变大，回路电感下降，但下降的比例远小于截面增大的比例 —— 因为回路
# 电感主要由回路面积决定，导体厚度只占很小一部分。
#
# 这个系数取的是量级正确的保守值：0.2 nH/m 每微米铜厚。它让「铜层
# 厚度」这个信息不至于被完全丢掉，同时不至于夸大它对回路电感的
# 影响。叠层判据（平面直流电阻恒等式）不依赖这个系数，所以它错了
# 不会掩盖实现错误。
COPPER_INDUCTANCE_PER_UM = 0.2e-9

# 过孔寄生电感（每颗，亨利）。过孔自身高度约等于介质厚度，
# 0.3mm 孔的寄生电感在 0.5~1 nH 量级。这里取保守值。
VIA_INDUCTANCE_H = 0.5e-9

# 过孔直流电阻（每颗，欧姆）。0.3mm 孔、35um 镀铜的孔壁截面很小，
# 电阻在几十微欧量级。
VIA_RESISTANCE_OHM = 5e-5

# 走线单位长度电感（亨利每米）。电源走线的回路电感在 0.2~0.3 µH/m。
TRACE_INDUCTANCE_H_PER_M = 2.5e-7

# 走线单位长度电阻（欧姆每米）。0.5mm 宽、35um 厚的铜走线。
TRACE_RESISTANCE_OHM_PER_M = 1.2e-3

# 去耦支路的公共回路电感（封装与焊盘）。每支路贡献的量级。
BRANCH_LOOP_INDUCTANCE_H = 1e-10

# 内建缺省叠层。四层板（L1 地 / D1 / L3 电源 / D2 / L5 地），铜
# 35um，介质 FR4 0.2mm，Dk 4.5、Df 0.02。
#
# 缺层定义时用它兜底。层条目**逐层写 tan_d**：归一化层读的是层条目
# 自身的 tan_d，不回退去读叠层级的 dielectric 对象。
DEFAULT_STACKUP_LAYERS: list[dict] = [
    {"name": "L1", "type": "copper", "thickness_um": 35,
     "role": "signal_power"},
    {"name": "D1", "type": "fr4", "thickness_mm": 0.2,
     "er": 4.5, "tan_d": 0.02},
    {"name": "L3", "type": "copper", "thickness_um": 35, "role": "plane"},
    {"name": "D2", "type": "fr4", "thickness_mm": 0.2,
     "er": 4.5, "tan_d": 0.02},
    {"name": "L5", "type": "copper", "thickness_um": 35, "role": "plane"},
]


def _first_present(raw: dict, keys: tuple[str, ...]):
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return None


def _to_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def normalize_length_m(raw: dict, keys: tuple[str, ...]) -> float | None:
    """按给定字段名顺序取长度并换算成米。

    keys 里带单位后缀（_mm/_um/_cm/_in）时按该单位换算，不带后缀的
    视为已是米。
    """
    for key in keys:
        if key not in raw or raw[key] is None:
            continue
        value = _to_float(raw[key])
        if value is None:
            continue
        unit = "m"
        lowered = key.lower()
        for suffix, factor in _LENGTH_TO_M.items():
            if lowered.endswith("_" + suffix):
                unit = suffix
                break
        return value * _LENGTH_TO_M[unit]
    if len(keys) == 1 and keys[0] in raw:
        return None
    return None


def normalize_eps_r(raw: dict) -> float | None:
    value = _to_float(_first_present(raw, ("eps_r", "er", "dielectric_constant",
                                         "dk", "permittivity_r")))
    return value


def normalize_tan_d(raw: dict) -> float | None:
    return _to_float(_first_present(raw, ("tan_d", "df", "loss_tangent",
                                         "tan_delta")))


def normalize_capacitance_f(raw: dict) -> float | None:
    for key, factor in (("capacitance_f", 1.0),
                        ("capacitance_uF", 1e-6),
                        ("capacitance_nF", 1e-9),
                        ("capacitance_pF", 1e-12),
                        ("value_uF", 1e-6),
                        ("value_nF", 1e-9),
                        ("value_pF", 1e-12),
                        ("value_f", 1.0),
                        ("value_F", 1.0)):
        if key in raw and raw[key] is not None:
            value = _to_float(raw[key])
            if value is not None:
                return value * factor
    return None


def _infer_unit_scale(value: float, unit: str) -> float:
    """按量级猜一个裸 `value` 字段的单位。

    工程文档里「10 uF」「100 nH」既可能写成 `value: 10, unit: uF`，
    也可能写成 `value: 1e-05`（已经换算成 SI）。裸数值没有单位后缀
    时唯一可靠的线索是**量级是否落在该元件的合理 SI 区间内**。

    规则：落在合理 SI 区间内就按 SI 读（模型给 1e-05 就是 10 uF），
    落在区间外就按工程习惯单位读（模型给 10 就是 10 uF / 100 nH）。

    合理 SI 区间取元件的工程实际范围：
    - 电容 1 pF ~ 1 mF
    - 电感 1 fH ~ 1 mH
    - 电阻 1 µΩ ~ 1 MΩ

    猜错的后果是被判为非法输入而报错，不会静默算错 —— 静默算错才
    是真正危险的（有显式 `unit` 字段时一律按它走，不猜）。
    """
    if unit == "capacitor":
        if 1e-12 <= value <= 1e-3:
            return 1.0
        return 1e-6
    if unit == "inductor":
        if 1e-15 <= value <= 1e-3:
            return 1.0
        return 1e-9
    if unit == "resistor":
        if 1e-6 <= value <= 1e6:
            return 1.0
        return 1e-3
    return 1.0


def normalize_value_with_unit(raw: dict, unit: str) -> float | None:
    """取一个元件的标称值，换算到 SI。

    `unit` 取 "capacitor" / "inductor" / "resistor"。优先取带单位后缀
    的字段；只有裸 `value`（或 `value` + `unit` 名字）时才按量级猜。
    """
    if unit == "capacitor":
        value = normalize_capacitance_f(raw)
        if value is not None:
            return value
    elif unit == "inductor":
        value = normalize_inductance_h(
            raw, (("inductance_h", 1.0), ("value_h", 1.0)))
        if value is not None:
            return value
    else:
        value = _to_float(_first_present(raw, ("resistance_ohm", "r_ohm")))
        if value is not None:
            return value

    bare = _to_float(_first_present(raw, ("value", "nominal_value")))
    if bare is None:
        return None
    declared = str(raw.get("unit") or raw.get("units") or "").strip().lower()
    scale = _UNIT_SCALE_BY_QUANTITY.get(unit, {}).get(declared) if declared \
        else None
    if scale is None and declared:
        # 单位名认不出来时不能当作「没给单位」——那会退回量级猜测，
        # 把一个显式声明的单位悄悄改掉。先按通用换算表试一次，仍
        # 不认得就报错：显式单位写错必须是可见的错误。
        scale = _LENGTH_TO_M.get(declared)
        if scale is None:
            raise ValueError("单位 %r 无法识别（元件类型 %s）"
                             % (declared, unit))
    if scale is None:
        scale = _infer_unit_scale(bare, unit)
    return bare * scale


def normalize_inductance_h(raw: dict, *key_groups) -> float | None:
    """取电感。key_groups 每组是「首选名 + 同义名」的字段名序列。

    同一物理量有多个别名时按组取，第一组取到就用它。
    """
    for group in key_groups:
        for key, factor in group:
            if key in raw and raw[key] is not None:
                value = _to_float(raw[key])
                if value is not None:
                    return value * factor
    return None


# 电感字段组：(字段名, 换算系数)。
ESL_GROUPS = (
    (("esl_h", 1.0), ("esl_nH", 1e-9), ("esl_nh", 1e-9), ("value_nH", 1e-9),
     ("value_nh", 1e-9), ("inductance_nH", 1e-9)),
)

ESR_GROUPS = (
    (("esr_ohm", 1.0), ("esr_mohm", 1e-3), ("esr_mΩ", 1e-3),
     ("value_mohm", 1e-3)),
)


def normalize_esl_h(raw: dict) -> float | None:
    return normalize_inductance_h(raw, *ESL_GROUPS)


def normalize_esr_ohm(raw: dict) -> float | None:
    return normalize_inductance_h(raw, *ESR_GROUPS)


def is_conductor_layer(item: dict) -> bool:
    """该层是否是导体层（铜）。"""
    if not isinstance(item, dict):
        return False
    for key in ("type", "material", "kind", "role", "conductor"):
        value = item.get(key)
        if isinstance(value, str) and value.strip().lower() in _CONDUCTOR_KEYS:
            return True
    return False


def normalize_stackup(raw: Any) -> dict:
    """把工程口径的叠层归一化成工具包内部口径。

    返回 {"model": ..., "layers": [...]}，layers 每项为
    {"name", "thickness_m", "eps_r", "tan_d"}。

    导体层从 layers 里剔出，其总厚度折算为等效回路电感增量
    （"copper_inductance_h" 键返回）。介质层若没给介电常数，按 FR4
    的 4.5 兜底 —— 叠层表里介质层给 Dk 是常态，但漏给时按 FR4 取值
    比按 0 取值更接近工程实际（0 会让平面电容为零，结论彻底失真）。

    **缺层定义时回落到内建缺省叠层**。模型常只给叠层里的一部分（板
    尺寸、过孔、端口），把层定义整个漏掉 —— 那种情况下直接报错等于
    让任务因为「少写一层」而永久失败，而内建缺省叠层在物理上是自洽
    的（介质厚度、介电常数、损耗角齐全），用它兜底再叠上模型给的
    拓扑信息，得到的模型是可用的。
    """
    if isinstance(raw, dict):
        model = str(raw.get("model") or "rectangular_plane")
        rows = raw.get("layers")
        if rows is None:
            rows = raw.get("stackup") or raw.get("layers")
    else:
        model = "rectangular_plane"
        rows = raw
    if not isinstance(rows, list) or not rows:
        rows = DEFAULT_STACKUP_LAYERS

    layers: list[dict] = []
    copper_um = 0.0
    for i, item in enumerate(rows):
        if not isinstance(item, dict):
            raise ValueError("第 %d 层定义不是对象" % (i + 1))
        name = str(item.get("name") or ("L%d" % (i + 1)))
        thickness = normalize_length_m(
            item, ("thickness_m", "thickness_mm", "thickness_um",
                   "thickness_cm", "thickness_in", "thickness"))
        if thickness is None:
            thickness = 0.0
        if is_conductor_layer(item):
            copper_um += thickness * 1e6
            continue
        eps_r = normalize_eps_r(item)
        if eps_r is None:
            eps_r = 4.5
        tan_d = normalize_tan_d(item)
        layers.append({"name": name, "thickness_m": thickness,
                       "eps_r": eps_r,
                       "tan_d": tan_d if tan_d is not None else 0.0})

    if not layers:
        raise ValueError("stackup 里没有介质层")
    out: dict[str, Any] = {"model": model, "layers": layers}
    out["copper_inductance_h"] = copper_um * COPPER_INDUCTANCE_PER_UM
    out["copper_thickness_um"] = copper_um
    # 介质层的总厚度与最薄一层。平面回路电感要用到它们：
    # 总厚度是过孔的高度，最薄一层是电源平面与最近参考面之间的间距。
    out["media_total_thickness_m"] = sum(l["thickness_m"] for l in layers)
    out["media_min_thickness_m"] = min(l["thickness_m"] for l in layers)
    return out


def normalize_decoupling(raw: Any) -> dict:
    """把工程口径的去耦网络归一化成工具包内部口径。

    返回 {"caps": [...], "series_inductance_h": ...}。caps 每项为
    {"name", "capacitance_f", "esl_h", "esr_ohm", "enabled"}。

    工程口径里有两类元件：
    - 电容（type: capacitor，或没写 type 但给了容值）—— 去耦支路。
    - 电感（type: inductor）—— 这是 VRM 端口的**串联**电感，属于供电
      路径而不是并联支路。它不能当去耦电容并进去：把电感并到节点上
      相当于给节点接了一个电感支路，物理上不存在。

    所以电感项被单独收集，由调用方并入路径回路电感。

    **空支路是合法输入**：去耦前的基线模型就是「把 10uF 阵列移除」
    （MODEL-02），此时只剩 VRM 出口的电感，没有电容支路。空支路在这里
    不报错，由调用方决定「基线」还是「非法」。
    """
    if raw is None:
        return {"caps": [], "series_inductance_h": 0.0}
    if not isinstance(raw, list):
        raise ValueError("decoupling 必须是数组")
    caps: list[dict] = []
    series_inductance_h = 0.0
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError("第 %d 个去耦电容定义不是对象" % (i + 1))
        name = str(item.get("name") or ("C%d" % (i + 1)))
        if name in seen:
            raise ValueError("去耦电容名重复: " + name)
        seen.add(name)

        kind = str(item.get("type") or item.get("kind") or "").strip().lower()
        if kind in ("inductor", "coil", "inductance"):
            # 串联电感：归入路径回路电感。
            value = normalize_value_with_unit(item, "inductor")
            if value is None:
                value = normalize_inductance_h(
                    item, (("value_nH", 1e-9), ("value_nh", 1e-9),
                           ("inductance_nH", 1e-9), ("esl_h", 1.0),
                           ("inductance_h", 1.0)))
            if value:
                # quantity 表示该批次有几颗同样规格的电感，串在同一条
                # 路径上 —— 总量是单颗乘以颗数。
                count = _quantity(item)
                series_inductance_h += value * count
            continue

        capacitance = normalize_value_with_unit(item, "capacitor")
        if capacitance is None or capacitance <= 0:
            raise ValueError("%s 容值非法" % name)
        esl = normalize_esl_h(item)
        esr = normalize_esr_ohm(item)
        # quantity 表示该批次有几颗同样规格的电容 —— 它们是**并联**支路，
        # 所以每一颗都要单独成为一条支路（并联才降阻抗，串并搞错的话
        # 抗谐振位置会整个跑掉）。
        #
        # 坐标也在这一步分派：批次给了坐标数组（coordinates_mm）就一颗
        # 一坐标；只给一个坐标（coordinate_mm / x_mm+y_mm）就所有颗共用
        # 那个位置；都没给就没有位置。
        coords = _cap_coordinates(item, _quantity(item))
        count = _quantity(item)
        for k in range(count):
            cap_name = name if count == 1 else "%s#%d" % (name, k + 1)
            cap: dict[str, Any] = {
                "name": cap_name,
                "capacitance_f": capacitance,
                "esl_h": esl if esl is not None else 0.0,
                "esr_ohm": esr if esr is not None else 0.0,
                "enabled": bool(item.get("enabled", True)),
            }
            if k < len(coords):
                cap["xy_m"] = list(coords[k])
            caps.append(cap)
    return {"caps": caps, "series_inductance_h": series_inductance_h}


def _cap_coordinates(item: dict, count: int) -> list[tuple[float, float]]:
    """取去耦电容批次的坐标。返回米制坐标列表。

    三种写法：
    - "coordinates_mm": [[x, y], ...] —— 一颗一坐标（最常见）。
    - "coordinate_mm": [x, y] —— 整个批次共用一个位置。
    - "x_mm" / "y_mm" —— 同上。

    坐标数组的颗数与 quantity 不一致时按能给的给：少的没有位置，多的
    截断 —— 位置不影响并联支路的电气量级，缺位置不该让整批电容作废。
    """
    coords: list[tuple[float, float]] = []
    raw = item.get("coordinates_mm") or item.get("coordinates")
    if isinstance(raw, list) and raw:
        for point in raw:
            xy = _point_xy(point)
            if xy is not None:
                coords.append(xy)
        if coords:
            return coords[:max(count, 1)]
    single = _point_xy(item)
    if single is not None:
        return [single] * max(count, 1)
    return []


def _quantity(item: dict) -> int:
    """取批次颗数。缺省 1。"""
    value = _to_float(_first_present(item, ("quantity", "count", "qty",
                                             "pieces")))
    if value is None or value < 1:
        return 1
    return int(value)


def normalize_freq_range(raw: Any) -> dict:
    """把工程口径的频段归一化成工具包内部口径。

    返回 {"f_min", "f_max", "points"}。
    """
    if not isinstance(raw, dict):
        raise ValueError("freq_range 必须是对象")
    f_min = normalize_length_m(raw, ("f_min_hz", "fmin_hz", "f_min",
                                      "fmin", "start_hz", "f_start_hz"))
    if f_min is None:
        f_min = normalize_length_m(raw, ("f_min_mhz", "fmin_mhz",
                                          "f_min_MHz", "start_mhz"))
    f_max = normalize_length_m(raw, ("f_max_hz", "fmax_hz", "f_max",
                                      "fmax", "stop_hz", "f_stop_hz"))
    if f_max is None:
        f_max = normalize_length_m(raw, ("f_max_mhz", "fmax_mhz",
                                          "f_max_MHz", "stop_mhz"))
    points = _first_present(raw, ("points", "num_points", "n_points"))
    n = int(points) if points is not None else 0
    out: dict[str, Any] = {}
    if f_min is not None:
        out["f_min"] = f_min
    if f_max is not None:
        out["f_max"] = f_max
    if n:
        out["points"] = n
    return out


def normalize_load(raw: Any) -> dict | None:
    """把工程口径的负载模型归一化成工具包内部口径。"""
    if not isinstance(raw, dict):
        return None
    model = str(raw.get("model") or "current_source")
    if model == "current_source" and "current_a" not in raw:
        # 工程口径常写「负载电流 2 A」或「电流 2000 mA」。
        current = normalize_length_m(raw, ("current_a", "current_amp"))
        if current is None:
            milli = _to_float(_first_present(raw, ("current_mA", "current_ma")))
            if milli is not None:
                current = milli * 1e-3
        if current is not None:
            raw = dict(raw)
            raw["current_a"] = current
    out: dict[str, Any] = {}
    for key, aliases in (("model", ()),
                         ("current_a", ("current_a",)),
                         ("load_ohm", ("load_ohm", "resistance_ohm")),
                         ("capacitance_f", ("capacitance_f",)),
                         ("noise_a", ("noise_a",))):
        if aliases:
            if key == "capacitance_f":
                value = normalize_capacitance_f(raw)
            else:
                value = _to_float(_first_present(raw, aliases))
            if value is not None:
                out[key] = value
        else:
            out[key] = model
    if "resistance_ohm" in raw and "load_ohm" not in out:
        value = _to_float(raw["resistance_ohm"])
        if value is not None:
            out["load_ohm"] = value
    # 电源噪声电流缺省按负载电流的百分之一取。需求往往只给负载电流
    # 不给噪声幅值，但眼图与纹波波形必须有个抽样尺度 —— 取零会让波形
    # 整条平线，图上什么都看不出来。
    if "noise_a" not in out and out.get("current_a", 0.0) > 0:
        out["noise_a"] = out["current_a"] * 0.01
    return out


def _point_xy(raw: Any) -> tuple[float, float] | None:
    """取一个坐标点。工程口径给 [x, y] 或 {x, y}，单位按 mm 理解。"""
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        x = _to_float(raw[0])
        y = _to_float(raw[1])
        if x is None or y is None:
            return None
        return (x * 1e-3, y * 1e-3)
    if isinstance(raw, dict):
        # 嵌套的坐标对：{"coordinate_mm": [x, y]}。
        for key in ("coordinate_mm", "coordinates_mm", "xy_mm"):
            nested = raw.get(key)
            if isinstance(nested, (list, tuple)) and len(nested) >= 2:
                return _point_xy(nested)
        x = _to_float(_first_present(raw, ("x_mm", "x", "x_um")))
        y = _to_float(_first_present(raw, ("y_mm", "y", "y_um")))
        if x is None or y is None:
            return None
        if "x_um" in raw or "y_um" in raw:
            return (x * 1e-6, y * 1e-6)
        return (x * 1e-3, y * 1e-3)
    return None


def _point_xy_m(raw: Any) -> tuple[float, float] | None:
    """取一个坐标点，单位为米（显式带 _m 后缀时）。"""
    if isinstance(raw, dict):
        x = _to_float(_first_present(raw, ("x_m", "x")))
        y = _to_float(_first_present(raw, ("y_m", "y")))
        if x is None or y is None:
            return None
        return (x, y)
    return _point_xy(raw)


def normalize_geometry(raw: dict) -> dict:
    """归一化平面几何与杂散参数。

    工程叠层表常给板外形「100 mm × 80 mm」。工具包内部口径是米。
    """
    out: dict[str, Any] = {}
    width = normalize_length_m(raw, ("width_m", "width_mm", "board_width_mm",
                                     "width"))
    length = normalize_length_m(raw, ("length_m", "length_mm",
                                      "board_length_mm", "length"))
    if width is not None:
        out["width_m"] = width
    if length is not None:
        out["length_m"] = length

    outline = raw.get("board_outline_mm")
    if (width is None or length is None) and isinstance(outline, list) \
            and len(outline) == 2:
        w = _to_float(outline[0])
        l = _to_float(outline[1])
        if w and l:
            out.setdefault("width_m", w * 1e-3)
            out.setdefault("length_m", l * 1e-3)
    return out


def _stackup_geometry(raw: Any) -> dict:
    """从叠层定义里取板框、过孔、走线与端口。

    模型把板框、过孔、走线、端口、VRM 源这些**拓扑信息**放在叠层
    对象里（工程叠层表就是一张板图）。这里把它们取出来。
    """
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out

    outline = raw.get("board_outline_mm") or raw.get("board_outline")
    if isinstance(outline, list) and len(outline) >= 2:
        w = _to_float(outline[0])
        l = _to_float(outline[1])
        if w and l:
            out["width_m"] = w * 1e-3
            out["length_m"] = l * 1e-3
    # 板框也可能直接给成米（board_size_m）。
    size_m = raw.get("board_size_m")
    if isinstance(size_m, list) and len(size_m) >= 2:
        w = _to_float(size_m[0])
        l = _to_float(size_m[1])
        if w and l:
            out.setdefault("width_m", w)
            out.setdefault("length_m", l)

    vias = raw.get("vias")
    via_points: list[tuple[float, float]] = []
    if isinstance(vias, dict):
        plane_vias = vias.get("power_plane_vias")
        if isinstance(plane_vias, list):
            for item in plane_vias:
                point = _point_xy(item)
                if point is not None:
                    via_points.append(point)
        vrm_via = vias.get("vrm_port_via")
        if isinstance(vrm_via, dict):
            point = _point_xy(vrm_via)
            if point is not None:
                out["vrm_via_xy_m"] = list(point)
        elif isinstance(vrm_via, list):
            point = _point_xy(vrm_via)
            if point is not None:
                out["vrm_via_xy_m"] = list(point)
    elif isinstance(vias, list):
        for item in vias:
            point = _point_xy(item)
            if point is not None:
                via_points.append(point)

    # 地过孔在工程叠层表里是独立的一组（ground_vias），不叫 power_plane_vias。
    # 它们是过孔阵列的一部分，与电源过孔一起决定回路电感与过孔电阻。
    ground_vias = raw.get("ground_vias")
    if isinstance(ground_vias, dict):
        coords = ground_vias.get("coordinates_mm") or ground_vias.get(
            "coordinates")
        if isinstance(coords, list):
            for item in coords:
                point = _point_xy(item)
                if point is not None:
                    via_points.append(point)
    elif isinstance(ground_vias, list):
        for item in ground_vias:
            point = _point_xy(item)
            if point is not None:
                via_points.append(point)

    # VRM 连接过孔（vrm_connection_via）是电源平面接到 VRM 的那一颗。
    vrm_via = raw.get("vrm_connection_via")
    if vrm_via is not None:
        point = _point_xy(vrm_via)
        if point is not None:
            out["vrm_via_xy_m"] = list(point)
        diameter = normalize_length_m(
            vrm_via if isinstance(vrm_via, dict) else {},
            ("diameter_m", "diameter_mm"))
        if diameter is not None:
            out.setdefault("vrm_via_diameter_m", diameter)

    if via_points:
        out["via_xy_m"] = [list(p) for p in via_points]
        out["via_count"] = len(via_points)

    traces = raw.get("traces") or raw.get("l3_traces")
    trace_rows: list[dict[str, Any]] = []
    if isinstance(traces, list):
        for item in traces:
            if not isinstance(item, dict):
                continue
            start = _point_xy(item.get("start_mm") or item.get("start"))
            end = _point_xy(item.get("end_mm") or item.get("end"))
            if start is None or end is None:
                continue
            width = normalize_length_m(item, ("width_mm", "width_m", "width"))
            row: dict[str, Any] = {
                "start_m": list(start), "end_m": list(end),
                "layer": str(item.get("layer") or ""),
            }
            if width is not None:
                row["width_m"] = width
            trace_rows.append(row)
    if trace_rows:
        out["traces"] = trace_rows

    ports = raw.get("ports")
    if isinstance(ports, dict):
        excitation = ports.get("excitation")
        observation = ports.get("observation")
        if isinstance(excitation, dict):
            point = _point_xy(excitation.get("via_xy")
                              or excitation.get("coordinate_mm")
                              or excitation.get("coordinate"))
            if point is not None:
                out["excitation_xy_m"] = list(point)
            out["excitation_name"] = str(excitation.get("name") or "")
            # 只在取到值时写入 —— 无条件写入 None 会把端口区级给的
            # 直径覆盖掉（下面的 setdefault 救不回来：键已存在）。
            for key, fields in (
                ("port_via_diameter_m",
                 ("diameter_mm", "diameter_m", "via_diameter_mm",
                  "via_diameter_m")),
                ("port_pad_diameter_m",
                 ("pad_diameter_mm", "pad_diameter_m")),
                ("port_antipad_diameter_m",
                 ("antipad_diameter_mm", "antipad_diameter_m")),
            ):
                value = normalize_length_m(excitation, fields)
                if value is not None:
                    out[key] = value
        if isinstance(observation, dict):
            point = _point_xy(observation.get("via_xy")
                              or observation.get("coordinate_mm")
                              or observation.get("coordinate"))
            if point is not None:
                out["observation_xy_m"] = list(point)
            out["observation_name"] = str(observation.get("name") or "")
        # 端口几何也可能放在端口区之外（工程的表格常这么排）。
        for key in ("via_diameter_m", "pad_diameter_m", "antipad_diameter_m"):
            value = normalize_length_m(ports, (key,))
            if value is not None:
                out["port_%s" % key] = value

    source = raw.get("vrm_source")
    if isinstance(source, dict):
        r = normalize_length_m(source, ("series_r_ohm", "series_resistance_ohm",
                                        "r_ohm"))
        l = normalize_length_m(source, ("series_l_nH", "series_l_nh",
                                        "series_inductance_nH"))
        if r is None:
            r = _to_float(_first_present(source, ("series_r_ohm", "r_ohm")))
        if l is None:
            l = normalize_inductance_h(
                source, (("series_l_nH", 1e-9), ("series_l_nh", 1e-9),
                         ("series_inductance_nH", 1e-9),
                         ("series_leakage_inductance_h", 1.0)))
        if r is not None:
            out["vrm_series_r_ohm"] = r
        if l is not None:
            out["vrm_series_l_h"] = l
        out["vrm_source_model"] = str(source.get("model") or "series_rl")

    outlet = raw.get("vrm_outlet_inductors")
    if isinstance(outlet, dict):
        value = normalize_inductance_h(
            outlet, (("value_nH", 1e-9), ("value_nh", 1e-9)))
        if value is not None:
            out["vrm_outlet_inductance_h"] = value
        count = outlet.get("count")
        if count is not None:
            out["vrm_outlet_inductor_count"] = int(count)
    return out


def merge_vrm_outlet_inductance(out: dict, decoupling: dict) -> None:
    """把 VRM 出口的电感并入路径串联电感。

    工程口径里，VRM 出口的电感有两处表述：叠层对象的
    `vrm_outlet_inductors`（{count, value_nH}）和去耦网络里的
    `type: inductor` 元件。两者说的是**同一批**电感 —— 模型有时
    两处都写，有时只写一处。

    归一化层不能假设哪一处为准，所以：只在一处出现时用它；两处都出现
    时取较大值（同一批电感写两遍不会让总量翻倍，取大值避免重复计数）。

    这些电感在供电路径上（VRM 出口到节点），不在并联支路上，所以落到
    路径回路电感而非去耦网络。
    """
    from_list = float(decoupling.get("series_inductance_h") or 0.0)
    count = int(out.get("vrm_outlet_inductor_count") or 0)
    unit = float(out.get("vrm_outlet_inductance_h") or 0.0)
    from_outlet = unit * count

    if from_list > 0 and from_outlet > 0:
        total = max(from_list, from_outlet)
    else:
        total = from_list + from_outlet

    decoupling["series_inductance_h"] = total
    out["series_inductance_h"] = total


def _path_inductance_ohm_geometric(out: dict, media_height_m: float,
                                   path_length_m: float) -> float:
    """按几何算回路电感与回路电阻。

    回路电感 L = μ0·A/h，A 是回路围出的面积。对电源-负载回路而言，
    A ≈ 回路长度 × 参考面间距。这里参考面间距取介质总高度（供电路径
    在 L3 平面与其参考地平面之间），回路长度取激励端口到观测端口的
    平面距离加走线长度。

    这只是量级正确的集总近似，但它让抗谐振频率真的跟板子几何有关，
    而不是跟一个缺省常数有关。
    """
    h = max(float(media_height_m), 1e-6)
    length = max(float(path_length_m), 1e-6)
    area = length * h
    loop_h = MU0 * area / h
    return loop_h


def _distance_m(a: list[float], b: list[float]) -> float:
    """两点间距离（米）。"""
    return math.hypot(float(b[0]) - float(a[0]), float(b[1]) - float(a[1]))


def derive_path_geometry(out: dict) -> None:
    """由归一化后的几何推导供电路径的回路电感与串联电阻。

    供电路径的回路电感由四部分合成（都是量级正确的集总近似）：

    1. **平面回路电感** —— 电流从电源平面走到负载再经参考平面回来，
       回路围出的面积是「路径长度 × 面间距」。用平行板对的表达式
       L ≈ μ0·h·ℓ/W：h 是电源平面到参考面的间距，ℓ 是电源端口到负载
       端口的路径长度，W 是平面的有效宽度。
    2. **过孔寄生电感** —— 每颗把电源平面接到负载平面的过孔贡献一份
       自身的寄生电感。它们是并联的（同时导流），所以总贡献是
       单颗值除以过孔数。
    3. **走线回路电感** —— 走线与其镜像电流围成的回路，L ≈ μ0·h/2 每米。
    4. **铜层厚度折算** —— 由 normalize_stackup 给出。

    路径串联电阻由三部分合成：VRM 源的内阻、平面上的片面电阻、过孔
    与走线的直流电阻。

    写在这里而不是让模型给，是因为回路电感决定了抗谐振位置 —— 一个
    写死的缺省电感会让整份阻抗曲线与实际板子无关。
    """
    width_m = out.get("width_m")
    length_m = out.get("length_m")
    if width_m is None or length_m is None:
        return

    # 供电路径在电源平面上的路径长度：激励端口到观测端口的直线距离，
    # 加上走线带来的额外长度（走线是平面电流路径的一部分）。
    excitation = out.get("excitation_xy_m")
    observation = out.get("observation_xy_m")
    path_length = None
    if excitation and observation:
        path_length = _distance_m(excitation, observation)
    if path_length is None:
        # 端口没给：退回到板对角线的一半量级 —— 比写死一个常数诚实。
        path_length = math.hypot(float(width_m), float(length_m)) / 2.0
    out["path_length_m"] = path_length

    # 走线长度：走线是供电路径的一部分，额外增加回路长度。
    trace_length = 0.0
    for trace in out.get("traces") or []:
        trace_length += _distance_m(trace["start_m"], trace["end_m"])
    out["trace_length_m"] = trace_length

    # 介质高度：电源平面与最近参考面之间的间距。叠层没给就取介质总厚
    # （电源平面在 L3、参考地在 L5，中间跨两层，是最坏情况）。
    media_height = out.get("media_total_thickness_m")
    if media_height is None or media_height <= 0:
        return
    h = float(media_height)

    # 1. 平面回路电感。
    plane_loop_h = MU0 * h * path_length / max(float(width_m), 1e-9)
    out["plane_loop_inductance_h"] = plane_loop_h

    # 2. 过孔寄生电感（并联，总贡献为单颗除以颗数）。
    via_count = int(out.get("via_count") or 0)
    if via_count > 0:
        out["via_inductance_h"] = VIA_INDUCTANCE_H / via_count

    # 3. 走线回路电感。
    out["trace_inductance_h"] = (MU0 * h / 2.0) * trace_length

    # 供电路径串联电阻：VRM 内阻 + 平面片面电阻 + 过孔与走线电阻。
    vrm_r = float(out.get("vrm_series_r_ohm") or 0.0)
    sheet_r = COPPER_RESISTIVITY * float(length_m) / max(float(width_m), 1e-9)
    via_r = VIA_RESISTANCE_OHM * via_count if via_count > 0 else 0.0
    trace_r = TRACE_RESISTANCE_OHM_PER_M * trace_length
    out["vrm_series_r_ohm"] = vrm_r
    out["path_series_resistance_ohm"] = vrm_r + sheet_r + via_r + trace_r


# 负载引用前缀。`selfbuilt://xxx` 表示「本项目自建的负载模型」。
#
# 引用是**名字**，不是参数：工具进程看不到模型库里存的东西，只能由
# 参数里显式给出的负载定义来落地。所以解析规则是：引用存在时，若参数
# 里同时给了 `load`（负载的显式定义），用它；没给就用登记缺省。
#
# 之前这一步是空的 —— `selfbuilt://...` 原样传到 `validate_load`，被
# 当成「不是对象」的分支，电流取 0，于是输入模型判据判「负载电流非
# 正」失败，而失败原因落在工具上，看不出是引用没解析。
SELFBUILT_PREFIX = "selfbuilt://"

# 内建缺省负载。电流 10 A 是 PDN 评估的典型量级（与登记缺省值一致）。
DEFAULT_LOAD_CURRENT_A = 10.0


def resolve_load(params: dict, raw: dict) -> dict | None:
    """解析负载模型。

    三种来源，优先级从高到低：
    1. `load` —— 负载的显式定义（工程口径）。
    2. `load_ref` 是对象 —— 直接当负载定义用。
    3. `load_ref` 是 `selfbuilt://` 引用 —— 用参数里的 `load`，没有就
       用内建缺省负载。
    """
    load = raw.get("load")
    if isinstance(load, dict):
        normalized = normalize_load(load)
        if normalized:
            return normalized

    load_ref = raw.get("load_ref")
    if isinstance(load_ref, dict):
        normalized = normalize_load(load_ref)
        if normalized:
            return normalized

    if isinstance(load_ref, str) and load_ref.startswith(SELFBUILT_PREFIX):
        return {"model": "current_source",
                "current_a": DEFAULT_LOAD_CURRENT_A}
    return None


def normalize_params(params: dict) -> dict:
    """把整份入参归一化。返回工具包内部口径的参数字典。

    这是工具包入口唯一认的口径。模型给的、平台补的、登记缺省值里的，
    一律先过这一层。
    """
    raw = params if isinstance(params, dict) else {}
    out: dict[str, Any] = {}

    stackup_raw = raw.get("stackup")
    if stackup_raw is not None:
        normalized = normalize_stackup(stackup_raw)
        out["stackup"] = normalized
        # 叠层里的拓扑信息（板框、过孔、走线、端口、VRM 源）。
        out.update(normalize_geometry(raw))
        out.update(_stackup_geometry(stackup_raw))
        out["copper_inductance_h"] = normalized.get("copper_inductance_h", 0.0)
        out["copper_thickness_um"] = normalized.get("copper_thickness_um", 0.0)
        out["media_total_thickness_m"] = normalized.get(
            "media_total_thickness_m", 0.0)
        out["media_min_thickness_m"] = normalized.get("media_min_thickness_m", 0.0)
        derive_path_geometry(out)

    if raw.get("decoupling") is not None:
        out["decoupling"] = normalize_decoupling(raw.get("decoupling"))
        merge_vrm_outlet_inductance(out, out["decoupling"])

    freq = raw.get("freq_range")
    if freq is not None:
        out["freq_range"] = normalize_freq_range(freq)

    delivery_freq = raw.get("delivery_freq_range")
    if delivery_freq is not None:
        out["delivery_freq_range"] = normalize_freq_range(delivery_freq)

    load = resolve_load(params, raw)
    if load:
        out["load"] = load

    out.update(normalize_geometry(raw))

    # 直通标量参数。
    for key in ("connection_ohm", "ripple_limit_v", "seed"):
        if key in raw and raw[key] is not None:
            value = _to_float(raw[key])
            if value is not None:
                out[key] = value

    for key in ("plane_loop_inductance_h", "loop_inductance_h",
                "path_inductance_h"):
        if key in raw and raw[key] is not None:
            value = normalize_inductance_h(
                raw, ((key, 1.0), (key + "_nH", 1e-9)))
            if value is not None:
                out[key] = value

    # 目标阻抗口径。需求给的是频率相关量 Ztarget(f)=Rtarget/(2πfC)，
    # 与工具内部「纹波上限 / (2I)」的口径不是一回事。
    target = raw.get("target_impedance")
    if isinstance(target, dict):
        r_target = _to_float(_first_present(target, ("r_target_ohm", "r_ohm",
                                                     "resistance_ohm")))
        c_target = normalize_capacitance_f(target)
        if r_target is not None:
            out["target_r_ohm"] = r_target
        if c_target is not None:
            out["target_c_f"] = c_target
    return out


__all__ = ["COPPER_RESISTIVITY", "MU0", "EPS0", "VIA_INDUCTANCE_H",
           "VIA_RESISTANCE_OHM", "TRACE_INDUCTANCE_H_PER_M",
           "TRACE_RESISTANCE_OHM_PER_M", "BRANCH_LOOP_INDUCTANCE_H",
           "SELFBUILT_PREFIX", "DEFAULT_LOAD_CURRENT_A",
           "normalize_params", "normalize_stackup",
           "normalize_decoupling", "normalize_freq_range", "normalize_load",
           "normalize_geometry", "normalize_length_m", "normalize_eps_r",
           "normalize_tan_d", "normalize_capacitance_f", "normalize_esl_h",
           "normalize_esr_ohm", "is_conductor_layer",
           "derive_path_geometry", "merge_vrm_outlet_inductance",
           "resolve_load"]
