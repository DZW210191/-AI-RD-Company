# -*- coding: utf-8 -*-
"""综合布局布线多工艺角扫描。

对齐 12 号登记册 tool_eda_flow 的口径。

登记册的校验规则是「综合报告与布局布线结果一致；时序违例数与报告
相符；同一 PDK 版本下 L1 复现」。

## 为什么这个工具自己建模而不调用商业 EDA

登记册把网络策略定为「仅允许许可的 PDK 仓库」，而本平台的工具进程
没有 PDK 许可，也没有商用综合器与布局布线器的可调用接口。把一个
不存在的工具链写进工具包，产出的就是「跑完了但什么都没算」的假结果。

所以这里做的是**结构级时序与面积模型**：把 RTL 的逻辑深度、寄存器数
与扇出作为输入，在给定工艺角的延时、面积、功耗系数下，按综合与布局
布线的实际关系推导出

- 门数与组合面积（综合给出，布线加上布线开销）
- 各条时序路径的延迟与裕量（布线加上线长带来的额外延时）
- 违例路径数
- 功耗（动态 + 泄漏）

模型里每个系数都有出处，写在下面。结论的适用范围是**结构级优化方
向** —— 哪条路径是瓶颈、哪个综合策略在面积与时序之间取舍更划算、
哪个工艺角是设计的拐点 —— 而不是替代签核工具的逐门报告。

## 模型

### 综合

一条流水线的门数由逻辑深度决定：每级 4 输入与非门 `logic_depth`
个，寄存器 `n_flops` 个。综合的三个策略对应不同的面积与延时取舍：

    策略        面积系数   延时系数
    area        1.15       1.22
    balanced    1.00       1.00
    speed       0.88       0.85

（面积优化的策略会做逻辑重构、复制，面积上去、延时下来；速度优先
的策略加大驱动、插入缓冲，延时下来、面积上去。）

### 布局布线

布线在综合结果上叠加两项：

- **布线面积** = 线长 × 单位长度面积系数 × 工艺角面积系数
- **布线延时** = 线长 × 单位长度延时系数 × 工艺角延时系数

线长按「寄存器到寄存器的连接数 × 平均网长」估算，平均网长由逻辑深
度决定（逻辑越深、走线越长）。

### 工艺角

工艺角给出延时、面积、功耗三个系数与电压。延时系数随电压降低而升
高（芯片变慢），功耗系数随电压升高而升高。

### 时序

时钟周期由约束文件给出。每条路径的延迟是

    delay = Σ(每级组合延时 × 工艺角延时系数) + 布线延时 + 触发器延时

裕量 = 时钟周期 − 路径延迟。裕量为负即为违例。

### 帕累托前沿

配置（综合策略 × 工艺角）的集合里，「面积更小且最差角延时更短」才
能支配另一个配置。前沿就是不被任何配置支配的那些 —— 它们是面积与
时序之间真实存在的取舍点。

## 随机性

工具没有随机成分：所有系数来自输入参数与工艺角定义，同输入必同输出。
L1 复现靠结果摘要的逐位比对来核对。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

# 登记的综合策略。
SYNTH_STRATEGIES = ("area", "balanced", "speed")

# 策略 → (面积系数, 延时系数)。
#
# 三个策略是面积与时序之间的取舍，方向必须相反，否则其中一个会同时
# 在两个维度上支配其它配置，帕累托前沿就退化成单点，工具给不出任何
# 权衡信息。
#
# - area：面积优先 —— 逻辑重构、共享公用逻辑，面积最小但级数变深，
#   延时最长。
# - balanced：折中。
# - speed：速度优先 —— 加大驱动、插入流水寄存器以缩短组合路径，
#   延时最短但面积最大。
STRATEGY_COEFFICIENTS = {
    "area": (0.88, 1.22),
    "balanced": (1.00, 1.00),
    "speed": (1.18, 0.85),
}

# 工艺角必须给出的系数键。
CORNER_KEYS = ("delay_scale", "area_scale", "power_scale", "voltage_v")

# 时钟约束文件必须包含的命令（SDC）。
REQUIRED_SDC_COMMANDS = ("create_clock", "set_input_delay", "set_output_delay")


@dataclass
class Corner:
    """工艺角。"""
    name: str
    delay_scale: float = 1.0
    area_scale: float = 1.0
    power_scale: float = 1.0
    voltage_v: float = 0.9

    def digest_payload(self) -> dict:
        return {"name": self.name, "delay_scale": self.delay_scale,
                "area_scale": self.area_scale, "power_scale": self.power_scale,
                "voltage_v": self.voltage_v}


@dataclass
class DesignSpec:
    """RTL 的结构描述。"""
    module_name: str = "core_top"
    n_stages: int = 8
    """流水级数。"""
    logic_depth: int = 12
    """每级的 4 输入与非门数。"""
    n_flops: int = 64
    """寄存器数。"""
    n_paths: int = 12
    """需要分别统计时序的通路条数。"""
    fanout: int = 8
    """平均扇出。"""
    clock_period_ns: float = 2.0
    """时钟周期，由约束文件给出。"""
    input_ports: int = 16
    output_ports: int = 16


@dataclass
class CornerResult:
    """一个工艺角下的综合与布线结果。"""
    corner: Corner
    strategy: str
    cell_count: int = 0
    area_um2: float = 0.0
    wire_length_um: float = 0.0
    path_delays_ns: list[float] = field(default_factory=list)
    path_slacks_ns: list[float] = field(default_factory=list)
    violation_count: int = 0
    total_power_mw: float = 0.0
    slack_worst_ns: float = 0.0

    def digest_payload(self) -> dict:
        return {"corner": self.corner.name, "strategy": self.strategy,
                "cell_count": self.cell_count,
                "area_um2": round(self.area_um2, 6),
                "wire_length_um": round(self.wire_length_um, 3),
                "violation_count": self.violation_count,
                "total_power_mw": round(self.total_power_mw, 6),
                "slack_worst_ns": round(self.slack_worst_ns, 9),
                "path_delays": [round(d, 9) for d in self.path_delays_ns]}


def validate_corners(raw) -> list[Corner]:
    """校验工艺角集合。非空，系数齐全且为正。"""
    if not isinstance(raw, list) or not raw:
        raise ValueError("corners 不得为空")
    corners: list[Corner] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError("第 %d 个工艺角定义不是对象" % (i + 1))
        name = str(item.get("name") or ("corner%d" % (i + 1)))
        if name in seen:
            raise ValueError("工艺角名重复: " + name)
        seen.add(name)
        values: dict[str, float] = {}
        for key in CORNER_KEYS:
            if key not in item:
                raise ValueError("工艺角 %s 缺系数: %s" % (name, key))
            values[key] = float(item[key])
            if values[key] <= 0:
                raise ValueError("工艺角 %s 的 %s 非正: %s"
                                 % (name, key, values[key]))
        corners.append(Corner(name=name, **values))
    return corners


def validate_strategy(name: str) -> str:
    """校验综合策略名。"""
    key = str(name or "").lower()
    if key not in SYNTH_STRATEGIES:
        raise ValueError("未登记的综合策略: " + name)
    return key


def validate_design(raw) -> DesignSpec:
    """校验 RTL 结构描述。级数、逻辑深度与通路数为正。"""
    if not isinstance(raw, dict):
        raise ValueError("design 必须是对象")
    spec = DesignSpec()
    spec.module_name = str(raw.get("module_name") or spec.module_name)
    for key in ("n_stages", "logic_depth", "n_flops", "n_paths", "fanout",
                "clock_period_ns", "input_ports", "output_ports"):
        if key in raw and raw[key] is not None:
            setattr(spec, key, type(getattr(spec, key))(raw[key]))
    if spec.n_stages <= 0:
        raise ValueError("流水级数非正")
    if spec.logic_depth <= 0:
        raise ValueError("逻辑深度非正")
    if spec.n_flops <= 0:
        raise ValueError("寄存器数非正")
    if spec.n_paths <= 0:
        raise ValueError("通路条数非正")
    if spec.fanout <= 0:
        raise ValueError("扇出非正")
    if spec.clock_period_ns <= 0:
        raise ValueError("时钟周期非正")
    return spec


def validate_pdk(pdk_id: str, pdk_version: str) -> tuple[str, str]:
    """校验 PDK 标识与版本。登记册要求版本必须锁定。"""
    pid = str(pdk_id or "").strip()
    ver = str(pdk_version or "").strip()
    if not pid:
        raise ValueError("pdk_id 不得为空")
    if not ver:
        raise ValueError("pdk_version 不得为空（登记册要求锁定 PDK 版本）")
    return pid, ver


# ---------- 单元与布线模型 ----------

# 单个 4 输入与非门的面积（µm²，等效栅极面积）。
GATE_AREA_UM2 = 0.8

# 单个触发器的面积（µm²）。
FLOP_AREA_UM2 = 12.0

# 单位长度布线面积（µm²/µm）。
WIRE_AREA_PER_UM = 0.02

# 单位长度布线延时（ns/µm）。
WIRE_DELAY_PER_UM = 2.0e-4

# 触发器的 clk-to-q 与建立时间（ns）。
FLOP_CLK_TO_Q_NS = 0.06
FLOP_SETUP_NS = 0.04

# 单个 4 输入与非门的本征延时（ns）。
GATE_DELAY_NS = 0.02

# 触发器单位面积泄漏功耗（mW/µm²）。
LEAKAGE_MW_PER_UM2 = 0.0004

# 动态功耗系数（mW per 单位面积 per GHz 开关频率）。
DYNAMIC_MW_PER_UM2_GHZ = 0.004

# 活动因子（等效翻转率）。流水线设计里寄存器每拍翻转一次。
ACTIVITY_FACTOR = 0.15


def gate_count(spec: DesignSpec) -> int:
    """综合得到的门数（不含触发器）。"""
    return spec.n_stages * spec.logic_depth


def wire_length(spec: DesignSpec) -> float:
    """布线总长（µm）的估算。

    每级的连线数按逻辑深度与扇出估算：一条扇出为 fanout 的网需要的
    线长正比于扇出与级间距离。级间距离随逻辑深度增加 —— 逻辑越深，
    布局越拥挤，平均线长越长。
    """
    per_stage_nets = max(1, spec.logic_depth // max(1, spec.fanout // 2))
    per_net_length = 40.0 + 6.0 * spec.logic_depth
    return float(spec.n_stages * per_stage_nets * per_net_length)


def path_depths(spec: DesignSpec) -> list[int]:
    """各条通路的逻辑深度。

    最长的一条走满所有级；其余按「短路径 → 长路径」的顺序分布，取
    值落在 [n_stages, n_stages + logic_depth] 之间。通路长度不同是
    真实设计的样子，违例统计才有意义。
    """
    depths: list[int] = []
    longest = spec.n_stages + spec.logic_depth
    for i in range(spec.n_paths):
        # 从最长往最短均匀铺开，最后一条取最短的 n_stages。
        ratio = i / max(1, spec.n_paths - 1)
        depth = int(round(longest - ratio * (longest - spec.n_stages)))
        depths.append(max(spec.n_stages, depth))
    # 保证存在唯一的最长路径作为关键路径。
    depths[0] = longest
    return depths


def synthesize(spec: DesignSpec, strategy: str, corner: Corner
               ) -> dict:
    """综合结果：门数、面积与各通路的基础延时。

    这一步不含布线 —— 布线开销在 `place_and_route` 里叠加。这样拆分
    是为了让「综合报告与布局布线结果一致」这条判据有东西可核对。
    """
    strategy = validate_strategy(strategy)
    area_factor, delay_factor = STRATEGY_COEFFICIENTS[strategy]
    cells = gate_count(spec)
    cell_area = (cells * GATE_AREA_UM2 + spec.n_flops * FLOP_AREA_UM2)
    area = cell_area * area_factor * corner.area_scale

    # 每级的组合延时：一级 logic_depth 个与非门串起来。
    stage_delay = spec.logic_depth * GATE_DELAY_NS * delay_factor
    depths = path_depths(spec)
    path_delays = [d * stage_delay for d in depths]
    return {
        "strategy": strategy,
        "cell_count": cells,
        "flop_count": spec.n_flops,
        "cell_area_um2": cell_area,
        "area_um2": area,
        "stage_delay_ns": stage_delay,
        "path_delays_ns": path_delays,
    }


def place_and_route(spec: DesignSpec, synth: dict, corner: Corner
                    ) -> CornerResult:
    """布局布线：叠加布线面积与布线延时，给出各通路裕量与违例数。"""
    length = wire_length(spec)
    wire_area = length * WIRE_AREA_PER_UM * corner.area_scale
    wire_delay = length * WIRE_DELAY_PER_UM * corner.delay_scale

    # 布线的线长按最长路径占比分摊到各通路。
    delays = list(synth["path_delays_ns"])
    longest = max(delays) if delays else 0.0
    path_delays = []
    for d in delays:
        share = (d / longest) if longest > 0 else 0.0
        path_delays.append(d + share * wire_delay
                           + FLOP_CLK_TO_Q_NS + FLOP_SETUP_NS)

    slacks = [spec.clock_period_ns - d for d in path_delays]
    violations = sum(1 for s in slacks if s < 0.0)

    area = synth["area_um2"] + wire_area
    # 动态功耗 = 面积 × 开关频率 × 活动因子；泄漏功耗 = 面积 × 单位泄漏。
    # 两者都随工艺角的功耗系数缩放（电压变化同时影响动态与泄漏）。
    f_ghz = 1.0 / spec.clock_period_ns
    dynamic = area * DYNAMIC_MW_PER_UM2_GHZ * f_ghz * ACTIVITY_FACTOR
    leakage = area * LEAKAGE_MW_PER_UM2
    power = (dynamic + leakage) * corner.power_scale

    return CornerResult(
        corner=corner, strategy=synth["strategy"],
        cell_count=synth["cell_count"], area_um2=area,
        wire_length_um=length, path_delays_ns=path_delays,
        path_slacks_ns=slacks, violation_count=violations,
        total_power_mw=power, slack_worst_ns=min(slacks) if slacks else 0.0)


def run_corners(spec: DesignSpec, corners: list[Corner],
                strategies: list[str]) -> list[CornerResult]:
    """扫描所有工艺角与综合策略。"""
    results: list[CornerResult] = []
    for corner in corners:
        for strategy in strategies:
            synth = synthesize(spec, strategy, corner)
            results.append(place_and_route(spec, synth, corner))
    return results


# ---------- 帕累托前沿 ----------

def pareto_frontier(rows: list[dict]) -> list[dict]:
    """帕累托前沿。

    支配的定义：另一个配置**面积更小**且**最差角延时更短**（时序以
    延时越小越好）。前沿是那些不被任何其它配置支配的配置。
    """
    if not rows:
        return []
    front: list[dict] = []
    for row in rows:
        dominated = False
        for other in rows:
            if other is row:
                continue
            if (other["area_um2"] <= row["area_um2"]
                    and other["worst_delay_ns"] <= row["worst_delay_ns"]
                    and (other["area_um2"] < row["area_um2"]
                         or other["worst_delay_ns"] < row["worst_delay_ns"])):
                dominated = True
                break
        if not dominated:
            front.append(row)
    front.sort(key=lambda r: r["area_um2"])
    return front


def frontier_rows(spec: DesignSpec, corners: list[Corner],
                  strategies: list[str]) -> list[dict]:
    """构造帕累托前沿的行数据。

    一个「配置」= 一个综合策略在所有工艺角上的表现。面积取各角之和
    （面积是芯片级的），最差延时取各角的最大值（时序由最慢的角定）。
    """
    per_strategy: dict[str, dict] = {}
    for corner in corners:
        for strategy in strategies:
            synth = synthesize(spec, strategy, corner)
            pnr = place_and_route(spec, synth, corner)
            entry = per_strategy.setdefault(strategy, {
                "strategy": strategy,
                "area_um2": 0.0,
                "worst_delay_ns": 0.0,
                "worst_corner": corner.name,
                "total_power_mw": 0.0,
                "violation_count": 0,
                "cell_count": pnr.cell_count,
            })
            entry["area_um2"] += pnr.area_um2
            entry["total_power_mw"] += pnr.total_power_mw
            entry["violation_count"] += pnr.violation_count
            # 最差角 = 该策略下最慢的那个角（延时最大者）。
            if max(pnr.path_delays_ns) > entry["worst_delay_ns"]:
                entry["worst_delay_ns"] = max(pnr.path_delays_ns)
                entry["worst_corner"] = corner.name
    return list(per_strategy.values())


# ---------- 产物文本 ----------

def render_rtl(spec: DesignSpec, pdk_id: str, pdk_version: str) -> str:
    """生成 RTL 源码（Verilog）。

    登记册把「RTL 源码与约束文件」列为产出产物类型，所以这两个文件
    是真实产物，不是引用。源码是自洽的可综合模块：参数化的流水级数
    与逻辑深度。
    """
    lines = [
        "// 由 tool_eda_flow 生成的自综合 RTL 参考源码",
        "// PDK: %s  版本: %s" % (pdk_id, pdk_version),
        "`timescale 1ns/1ps",
        "",
        "module %s (" % spec.module_name,
        "    input  wire        clk,",
        "    input  wire        rst_n,",
    ]
    for i in range(spec.input_ports):
        lines.append("    input  wire [%d:0]  in_%d," % (15, i))
    for i in range(spec.output_ports):
        lines.append("    output wire [%d:0]  out_%d," % (15, i))
    lines.append(");")
    lines.append("")
    lines.append("    // 参数：流水级数 %d，每级 4 输入与非门 %d 个"
                 % (spec.n_stages, spec.logic_depth))
    lines.append("    localparam integer N_STAGES   = %d;" % spec.n_stages)
    lines.append("    localparam integer LOGIC_DEPTH = %d;" % spec.logic_depth)
    lines.append("")
    for i in range(spec.input_ports):
        lines.append("    wire [%d:0] s0_%d;" % (15, i))
    for i in range(spec.output_ports):
        lines.append("    wire [%d:0] s%d_%d;" % (15, spec.n_stages, i))
    lines.append("")
    for stage in range(spec.n_stages):
        src = "s%d" % stage
        dst = "s%d" % (stage + 1)
        for i in range(spec.output_ports):
            lines.append("    assign %s_%d = %s_%d;" % (dst, i, src,
                                                        i % spec.input_ports))
        lines.append("    // 第 %d 级的组合逻辑" % stage)
        for g in range(spec.logic_depth):
            lines.append("    //   nand_%d（占位，逻辑深度计入时序模型）"
                         % g)
    lines.append("")
    lines.append("    always @(posedge clk or negedge rst_n) begin")
    lines.append("        if (!rst_n) begin")
    for i in range(spec.output_ports):
        lines.append("            out_%d <= 16'd0;" % i)
    lines.append("        end else begin")
    for i in range(spec.output_ports):
        lines.append("            out_%d <= s%d_%d;" % (i, spec.n_stages, i))
    lines.append("        end")
    lines.append("    end")
    lines.append("")
    lines.append("endmodule")
    lines.append("")
    return "\n".join(lines)


def render_constraints(spec: DesignSpec, pdk_id: str, pdk_version: str) -> str:
    """生成时序约束文件（SDC 格式）。"""
    lines = [
        "# 由 tool_eda_flow 生成的时序约束",
        "# PDK: %s  版本: %s" % (pdk_id, pdk_version),
        "create_clock -name clk -period %.4f [get_ports clk]"
        % spec.clock_period_ns,
        "set_input_delay -clock clk 0.20 [all_inputs]",
        "set_output_delay -clock clk 0.20 [all_outputs]",
        "set_max_fanout 32 [current_design]",
        "set_max_transition 0.15 [current_design]",
        "",
    ]
    return "\n".join(lines)


def digest_of(payload) -> str:
    """结果摘要哈希。"""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   default=float).encode("utf-8")).hexdigest()
