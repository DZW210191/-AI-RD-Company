# -*- coding: utf-8 -*-
"""需求自动分解：把冻结的需求版本拆成可派发的任务。

此前任务只能由人手工创建 —— 需求冻结之后，研究不会自己开始。平台里有
完整的外部模型调用实现（降级链、限流退避、schema 校验、预算记账、
等级校验），却没有任何生产调用方。这里把那条链路接上：

    冻结的需求版本 → 模型拆解 → 校验可执行性 → 建任务 → 调度派发

三条硬约束：

- 无据不建：模型不可用、凭据缺失、输出不合规时一条任务都不建，
  留审计痕迹说明为什么没建。平台宁可空着，也不编造任务。
- 只建跑得起来的任务：所需工具未登记、未接入或没有工具包的任务不建，
  需求版本里如实记下「待接入能力」。建出来却永远排不上队的任务，
  与不建一样是噪声。
- 幂等：同一需求版本只分解一次。分解结果记在需求版本的 assumptions 上，
  重放调度循环不会重复建模、重复建任务。

事件只复用已登记的类型（task.created、agent.model_invoked、
direction.analyzed），不新增事件类型 —— 事件目录的计数是契约门禁的一部分。
"""
from __future__ import annotations

import math
import re
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import (
    AcceptanceCriterion,
    Agent,
    AgentProfile,
    Membership,
    RequirementVersion,
    Task,
    Tool,
)
from packages.shared.audit import record_audit
from packages.shared.core import now
from packages.shared.errors import ApiError
from packages.shared.events import append_event
from packages.shared.projects import create_task

# 分解的行为主体。服务身份发起，不代任何人签字。
DECOMPOSER_ACTOR = "service:decomposer"

# 执行分解的岗位。项目管理岗具备 requirement 与 plan 能力。
DECOMPOSER_AGENT_ID = "agent:pm"

# 任务键前缀。需求版本号 + 序号，幂等判定与人工建的任务互不混淆。
KEY_PREFIX = "RV"

# 任务键允许的字符。模型给的键原样落库前须过这一关。
_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")

# 工具参数的缺省值。模型可以覆盖，但必填字段不能缺 —— 参数校验
# 在执行前拦截缺项，缺项的任务等于跑不起来。
#
# 这里登记的是 tool_comm_sim 的缺省值，与 12 文档的登记口径一致：
# BPSK 单体制、AWGN、PCG64、每比特一符号的 Es=1 约定。
TOOL_PARAM_DEFAULTS: dict[str, dict[str, Any]] = {
    "tool_comm_sim": {
        "modulations": ["BPSK"],
        "snr_db": [0, 2, 4, 6, 8],
        "n_samples": 1000000,
        "seed": 20260101,
        "noise_model": "awgn",
        "rng_algorithm": "PCG64",
        "ebn0_convention": "Es = 1（每比特1符号），噪声方差按每复符号归一 = 1/(2*Eb/N0)",
        "q_function_convention": "Q(x) = 0.5*erfc(x/sqrt(2))",
        "output_formats": ["csv", "png", "json"],
    },
    # 多速率采集前端：抽取级 + 量化级的两阶级联。
    "tool_fixed_point_frontend": {
        "stages": [
            {"type": "decimator", "order": 4, "decimation": 4,
             "bit_width": 16, "scaling": "power_of_two"},
            {"type": "quantizer", "bit_width": 12,
             "scaling": "power_of_two", "rounding": "rounding"},
        ],
        "bit_width": 16,
        "scaling_scheme": "power_of_two",
        "test_signal": "uniform_random",
        "n_samples": 1000000,
        "seed": 20260101,
    },
    # 检索评估：本地样例语料与标注集。语料分索引与留出两部分，
    # 留出部分不进入索引 —— 这是登记册的硬规则。
    "tool_retrieval_eval": {
        "corpus_refs": [
            "toolpacks/retrieval_eval/samples/corpus_index.jsonl",
            "toolpacks/retrieval_eval/samples/corpus_holdout.jsonl",
        ],
        "annotation_ref": "toolpacks/retrieval_eval/samples/annotations.jsonl",
        "split": "holdout",
        "top_k": 5,
        "seed": 20260101,
    },
    # 消融评估：三组特征、四族模型、5 折 5 种子。
    "tool_ablation": {
        "dataset_ref": "toolpacks/ablation/samples/dataset.jsonl",
        "feature_groups": [
            {"name": "spectral", "features": ["spec_f1", "spec_f2", "spec_f3"]},
            {"name": "temporal", "features": ["temp_rms", "temp_peak",
                                              "temp_zcr"]},
            {"name": "statistical", "features": ["stat_skew", "stat_kurt"]},
        ],
        "model_families": ["logistic", "ridge", "knn", "majority"],
        "n_folds": 5,
        "n_seeds": 5,
        "split_strategy": "stratified_kfold",
        "seed": 20260101,
    },
    # 电源域阻抗与去耦：叠层、平面回流电感、去耦网络与负载模型。
    #
    # 缺省值必须与**工具包的归一化层口径**一致，缺一个字段就是一次
    # 运行失败。归一化层（toolpacks/spice_pd/normalize.py）读的是工程
    # 口径：叠层要带 type 才知道哪层是导体，频段键是 f_min/f_max/points，
    # 长度单位是毫米。
    #
    # 缺省叠层取四层板（L1/D1/L3/D2/L5，铜 35um，介质 FR4 0.2mm）——
    # 与需求侧的典型 PDN 评估一致，且物理自洽：平面电容、回路电感、
    # 抗谐振位置都能落在合理量级。扫描区间覆盖登记频段（1e5~1e9），
    # 点数不低于工具的 MIN_POINTS（1024），否则抗谐振峰会被网格漏掉。
    "tool_spice_pd": {
        "stackup": {
            "board_outline_mm": [100, 80],
            "layer_count": 4,
            "copper_layers": ["L1", "L3", "L5"],
            "dielectric": {"material": "FR4", "er": 4.5, "tan_d": 0.02},
            "layers": [
                {"name": "L1", "type": "copper", "thickness_um": 35,
                 "role": "signal_power"},
                # 介质层必须逐层写 tan_d：归一化层读的是层条目自身的
                # tan_d，不回退去读叠层级的 dielectric 对象。层条目里
                # 缺这一项，损耗角就成了 0，导体损耗全部丢失，
                # 抗谐振位置与阻抗结论都会偏。
                {"name": "D1", "type": "fr4", "thickness_mm": 0.2,
                 "er": 4.5, "tan_d": 0.02},
                {"name": "L3", "type": "copper", "thickness_um": 35,
                 "role": "plane"},
                {"name": "D2", "type": "fr4", "thickness_mm": 0.2,
                 "er": 4.5, "tan_d": 0.02},
                {"name": "L5", "type": "copper", "thickness_um": 35,
                 "role": "plane"},
            ],
            # 12 颗 0.3mm 地过孔：板边四周与芯片下方 ±5mm 范围内。
            "ground_vias": {
                "diameter_mm": 0.3,
                "coordinates_mm": [
                    [5, 5], [5, 40], [5, 75],
                    [45, 5], [45, 75],
                    [95, 5], [95, 40], [95, 75],
                    [50, 35], [50, 40], [50, 45],
                    [30, 40],
                ],
            },
            # VRM 连接过孔：激励端口 (10mm, 10mm)。
            "vrm_connection_via": {"coordinate_mm": [10, 10],
                                   "diameter_mm": 0.3},
            "l3_traces": [
                {"layer": "L3", "start_mm": [30, 40], "end_mm": [50, 38],
                 "width_mm": 0.5},
                {"layer": "L3", "start_mm": [50, 35], "end_mm": [48, 40],
                 "width_mm": 0.5},
            ],
            "ports": {
                "excitation": {"name": "VRM_PORT", "coordinate_mm": [10, 10],
                               "diameter_mm": 0.6, "pad_diameter_mm": 1.2,
                               "antipad_diameter_mm": 1.6},
                "observation": {"name": "CHIP_PORT", "coordinate_mm": [50, 40],
                                "diameter_mm": 0.6, "pad_diameter_mm": 1.2,
                                "antipad_diameter_mm": 1.6},
            },
            "vrm_source": {"series_r_ohm": 0.5, "series_l_nH": 2.2,
                           "model": "series_rl"},
        },
        "package_ref": "selfbuilt://pdn_pkg_default_v1",
        # 去耦网络：2 组各 4 颗 10uF（ESR 20mΩ、ESL 0.5nH），另 2 颗
        # 100nH 电感在 VRM 出口（串联在供电路径上，不并到节点）。
        "decoupling": [
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 47, "y": 38, "span": ["L1", "L3"]},
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 53, "y": 38, "span": ["L1", "L3"]},
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 47, "y": 42, "span": ["L1", "L3"]},
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 53, "y": 42, "span": ["L1", "L3"]},
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 46, "y": 37, "span": ["L1", "L3"]},
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 54, "y": 37, "span": ["L1", "L3"]},
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 46, "y": 43, "span": ["L1", "L3"]},
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 54, "y": 43, "span": ["L1", "L3"]},
            {"type": "inductor", "value_nH": 100, "quantity": 2,
             "location": "VRM出口"},
        ],
        "load_ref": "selfbuilt://pdn_load_default_v1",
        "load": {"model": "current_source", "current_a": 10.0},
        # 登记频段是**计算域**（判据 scan_covers_registered_band 要求覆盖
        # 1e5~1e9 Hz）；交付扫描域由需求给定（10MHz~2GHz 200 点）。
        # 两者分开写，不能混成一个。
        "freq_range": {"f_min_hz": 1.0e5, "f_max_hz": 1.0e9,
                       "points": 1024},
        "delivery_freq_range": {"f_min_hz": 1.0e7, "f_max_hz": 2.0e9,
                                "points": 200},
        "connection_ohm": 0.005,
        "ripple_limit_v": 0.05,
        "target_impedance": {"r_target_ohm": 0.05, "value_uF": 10},
        "seed": 20260101,
    },
    # 综合布局布线：工艺角集合与综合策略。
    "tool_eda_flow": {
        "rtl_ref": "builtin:rtl_module",
        "pdk_id": "builtin-pdk",
        "pdk_version": "1.0",
        "corners": ["ss_0p72v_125c", "tt_0p80v_25c", "ff_0p88v_m40c"],
        "constraints_ref": "builtin:constraints",
        "design": {"module": "counter", "width": 8},
        "strategies": ["area", "timing"],
        "seed": 20260101,
    },
    # 网格与时间步无关性数值求解：网格族、时间步族与求解器。
    "tool_fem_solver": {
        "problem": "poisson",
        "mesh_family": ["coarse", "medium", "fine", "very_fine"],
        "time_step_family": [0.2, 0.1, 0.05, 0.025],
        "scheme": "finite_difference",
        "solver": "direct",
        "seed": 20260101,
    },
    # 分子性质预测：数据、折数、种子组、适用域阈值与分箱边界。
    "tool_mol_property": {
        "n_folds": 5,
        "seeds": [20260101, 20260102, 20260103, 20260104, 20260105],
        "tau": 0.55,
        "bin_edges": [0.30, 0.45, 0.55, 0.65, 0.75, 0.85, 1.001],
        "alpha": 0.01,
        "kernel_power": 2,
        "cluster_threshold": 0.45,
        "seed": 20260101,
    },
    # 骨架留出交叉验证：折数、种子组、适用域阈值与候选阈值。
    "tool_scaffold_split": {
        "n_folds": 5,
        "seeds": [20260101, 20260102, 20260103, 20260104, 20260105],
        "tau": 0.55,
        "bin_edges": [0.30, 0.45, 0.55, 0.65, 0.75, 0.85, 1.001],
        "n_anchors": 5,
        "min_similarity": 0.45,
        "min_activity": 0.0,
        "alpha": 0.01,
        "seed": 20260101,
    },
    # 证据分层：一致性阈值与两位标注者身份。
    #
    # 文献集不设缺省 —— 登记册要求「已授权数据」，工具不代为假定
    # 许可状态，缺省用内置合成演示集（工具内部区分）。
    "tool_evidence_tier": {
        "kappa_threshold": 0.60,
        "annotator_a": "annotator_A",
        "annotator_b": "annotator_B",
        "seed": 20260101,
    },
    # 刚体多体动力学（MuJoCo）：模型资源、步数与步长。
    #
    # model_ref 只接受工具包内登记在册的模型名，不接受任意文件路径 ——
    # 登记册的模型资源是受控静态资源，不是用户可注入的输入。
    # 双摆的初始角度 0.3 rad 让系统进入非线性区（能量守恒判据才有
    # 意义：单摆在小区间近似等幅，能量漂移测不出来）。
    "tool_mujoco_rigidbody": {
        "model_ref": "double_pendulum",
        "n_steps": 2000,
        "timestep": 0.002,
        "init_state": {"qpos": [0.3, 0.3], "qvel": [0.0, 0.0]},
        "seed": 20260101,
    },
    # 可微分数值场求解与粒子输运（Taichi）：问题类型、网格与物性。
    #
    # 步长不是输入参数 —— 求解器按 CFL 条件从网格步长反算，取值
    # 落在登记的 CFL 数上。
    "tool_taichi_numerics": {
        "problem": "advection_diffusion",
        "grid_points": 128,
        "n_steps": 512,
        "diffusivity": 0.005,
        "velocity": 1.0,
        "seed": 20260101,
    },
    # 二维刚体碰撞与接触动力学（Pymunk）：落球参数。
    #
    # 恢复系数 0.85 落在登记区间 [0.6, 1.0] 的中部，且远离两端的
    # 边界 —— 边界附近离散求解误差更容易把判据推到区间外。
    "tool_pymunk_rigidbody2d": {
        "drop_height_m": 3.0,
        "ball_mass_kg": 1.0,
        "restitution": 0.85,
        "gravity": 9.81,
        "n_steps": 2400,
        "seed": 20260101,
    },
}

# 按输入 schema 生成的缺省值。只用于登记过专用缺省值的工具之外的场景。
_GENERIC_DEFAULTS = {
    "整数": 0,
    "浮点": 0.0,
    "字符串": "",
    "数组": [],
    "对象": {},
    "布尔": False,
    "枚举": "",
}

# 跨任务参数引用的形态。
#
# 模型分解出一个需求时，会把「先建模、再扫描、再出报告」拆成多个任务。
# 后面的任务通常不需要重复给出建模任务已经算出的参数，模型就写
# `{"ref": "<前置任务的键>/<字段名>", "reuse": true}` 表示「沿用前置
# 任务的这个字段」。
#
# 但工具进程是独立的：它只看得到自己那一份入参，看不到前置任务的
# 产出物。所以这个引用必须在**平台侧**解引用 —— 分解时就把前置任务
# 的参数抄进后续任务的入参，工具进程收到的就是一份完整的参数。
#
# 引用里的任务键是**模型给的键**（如 "stackup_port_model"），而落库的
# 任务键带前缀（"RV1-stackup_port_model"）。所以解析时两种都认。
#
# `model_ref` 是模型常用的另一种写法：它指向**模型文件**（如
# "PDN_with_decoupling.tool_spice_pd"），意思与 "ref" 相同 —— 沿用某个
# 前置任务算出的那一份模型。原先不认这个键，于是模型写的引用被当成
# 普通字符串留在入参里，工具拿到的叠层里没有层定义，任务必然失败。
_REF_KEYS = ("ref", "reuse_from", "source", "inherit_from", "model_ref")

# 引用里可以显式给出的字段名。`name` 也算 —— 模型有时用它代替 `field`。
_REF_FIELD_KEYS = ("field", "name")


def _is_ref_holder(value: Any) -> bool:
    """这个值是不是一个「引用持有者」（而非真正的参数值）。"""
    if not isinstance(value, dict):
        return False
    for key in _REF_KEYS:
        if key in value and isinstance(value.get(key), str):
            return True
    return False


def _parse_ref(value: dict) -> tuple[str, str] | None:
    """解析引用持有者，返回 (引用串, 字段名)。

    支持三种写法：
    - "stackup_port_model/stackup"    —— 任务键/字段名
    - "stackup_port_model"            —— 只有任务键，字段名由调用方定
    - {"ref": "..."} 里另有 "field"   —— 显式给字段名
    """
    ref = None
    for key in _REF_KEYS:
        if isinstance(value.get(key), str):
            ref = value[key]
            break
    if not ref:
        return None
    field = None
    for key in _REF_FIELD_KEYS:
        if isinstance(value.get(key), str) and value.get(key):
            field = value[key]
            break
    if "/" in ref:
        task_key, _, tail = ref.partition("/")
        field = field or tail
    else:
        task_key = ref
    if not task_key:
        return None
    return (task_key, str(field or ""))


def _ref_stem(ref: str) -> str:
    """引用串里的「名字」部分。

    模型文件名的形态是 "PDN_with_decoupling.tool_spice_pd" —— 后缀是工具
    标识，不是名字的一部分。去掉后缀才可能与任务键或模型名对上。
    """
    base = ref.split("/")[0].strip()
    if "." in base:
        base = base.split(".")[0]
    return base


def _find_producer(producers: dict[str, dict[str, Any]],
                   ref: str, field: str = "") -> str | None:
    """在已登记的前置任务里找到引用指向的那一个。

    三种匹配：
    1. 直接按任务键命中（模型键或落库键）。
    2. 引用是模型文件名时，按名字去掉后缀再命中任务键。
    3. 前置任务的入参里提到了这个名字（package_ref 里写「模型文件
       XXX」）—— 模型文件名形态只能这样对上。

    第 3 种匹配里优先选**带有目标字段**的那个：同一个模型名可能出现在
    多个任务的入参里，但只有真正算出了那份模型的任务才有那个字段。

    找不到就返回 None：绝不替模型编一个来源。
    """
    base = ref.split("/")[0].strip()
    if base in producers:
        return base
    stem = _ref_stem(ref)
    if stem and stem in producers:
        return stem
    if not stem or len(stem) < 4:
        return None
    fallback: str | None = None
    for key, source in producers.items():
        if not isinstance(source, dict):
            continue
        hit = False
        for value in source.values():
            if isinstance(value, str) and stem in value:
                hit = True
                break
        if not hit:
            continue
        if field and field in source:
            return key
        if fallback is None:
            fallback = key
    return fallback


def _resolve_ref_holder(key: str, value: dict,
                        producers: dict[str, dict[str, Any]]
                        ) -> tuple[Any, str | None]:
    """解一个引用持有者。返回 (值, 失败原因)。

    引用指向的字段名取自引用串本身；没写字段名时按**当前字段名**取
    —— "stackup" 里写 {"ref": "某任务"}，意思就是沿用那个任务的
    stackup。
    """
    parsed = _parse_ref(value)
    if parsed is None:
        return None, "引用写法无法解析"
    ref, field = parsed
    source_key = _find_producer(producers, ref, field or key)
    if source_key is None:
        return None, "引用了不存在的前置任务或模型"
    source = producers[source_key]
    if field:
        if field not in source:
            return None, "前置任务没有字段 " + field
        return source[field], None
    if key in source:
        return source[key], None
    return None, "前置任务没有字段 " + key


def _resolve_nested_refs(key: str, value: dict,
                         producers: dict[str, dict[str, Any]]
                         ) -> tuple[Any, list[str]]:
    """解嵌在字段内部的引用。

    模型常写 {"stackup": {"model_ref": "XXX", "board_size_m": [...]}}：
    叠层本身来自前置任务的模型，本地那几个键是对它的补充或覆盖。

    解法是「以引用源为底，本地键覆盖其上」—— 本地显式给的参数优先，
    没给的沿用前置任务算出的那份模型。
    """
    problems: list[str] = []
    ref_keys = [k for k in value
                if k in _REF_KEYS and isinstance(value.get(k), str)]
    if not ref_keys:
        return value, problems
    ref_key = ref_keys[0]
    base, problem = _resolve_ref_holder(key, value, producers)
    if problem is not None:
        problems.append(problem)
        return value, problems
    if not isinstance(base, dict):
        # 引用源不是对象，无法与本地键合并 —— 整段取引用源。
        return base, problems
    merged = dict(base)
    for k, v in value.items():
        if k == ref_key:
            continue
        merged[k] = v
    return merged, problems


def _resolve_task_refs(merged: dict[str, Any],
                       producers: dict[str, dict[str, Any]]
                       ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把入参里的跨任务引用解成实际参数值。

    producers 是「模型键 → 该任务的已合并入参」的映射，按任务在分解
    数组里的先后顺序累积。解引用只认**已经出现过的**前置任务 ——
    模型给的后续任务引用前置任务，前置任务一定在数组里更靠前。

    解不出来的引用**原样保留**：不猜、不填缺省值。留一个引用形状的
    值让工具自己报错，比平台替模型编一个值更诚实 —— 编出来的值会
    让分析结果看着有模有样，实际全是错的。
    """
    resolved: dict[str, Any] = {}
    unresolved: list[dict[str, Any]] = []
    for key in list(merged.keys()):
        value = merged[key]
        if isinstance(value, dict):
            if _is_ref_holder(value):
                new_value, problem = _resolve_ref_holder(key, value,
                                                         producers)
                if problem is not None:
                    unresolved.append({"field": key,
                                       "ref": _parse_ref(value)[0],
                                       "reason": problem})
                    resolved[key] = value
                    continue
                resolved[key] = new_value
                continue
            new_value, problems = _resolve_nested_refs(key, value, producers)
            for problem in problems:
                unresolved.append({"field": key, "ref": "",
                                   "reason": problem})
            resolved[key] = new_value
            continue
        resolved[key] = value
    return resolved, unresolved

# 模型输出的 schema。任务数组的字段与本模块的校验一一对应。
DECOMPOSITION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["tasks"],
    "additionalProperties": False,
    "properties": {
        "tasks": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {
                "type": "object",
                "required": ["key", "title", "required_tools",
                             "required_capabilities", "criterion_indexes",
                             "depends_on_indexes", "inputs"],
                "additionalProperties": False,
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "required_tools": {"type": "array",
                                       "items": {"type": "string"}},
                    "required_capabilities": {"type": "array",
                                              "items": {"type": "string"}},
                    "criterion_indexes": {"type": "array",
                                          "items": {"type": "integer"}},
                    "depends_on_indexes": {"type": "array",
                                           "items": {"type": "integer"}},
                    "inputs": {"type": "object"},
                    "rationale": {"type": "string"},
                },
            },
        },
        "confidence_by_dimension": {"type": "object"},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "clarifications": {"type": "array", "items": {"type": "string"}},
    },
}

SYSTEM_PROMPT = (
    "你是科研计划岗位的分解器。把冻结的需求版本拆成一批可执行的研发任务。"
    "任务必须用给定清单里的工具完成，只能使用清单中列出的工具与能力。"
    "criterion_indexes 是验收项序号（从 1 开始），depends_on_indexes 是"
    "本批任务内的依赖序号（从 1 开始）。只输出 JSON。"
)

# 输出模板。字段名写死在这里 —— 模型爱用 tool / capability 这类单数写法，
# 与 schema 不符就整批作废，模板比措辞管用。
OUTPUT_TEMPLATE = """{
  "tasks": [
    {
      "key": "ber_sweep",
      "title": "误码率实测与理论曲线比对",
      "required_tools": ["tool_comm_sim"],
      "required_capabilities": ["comm_sim"],
      "criterion_indexes": [1],
      "depends_on_indexes": [],
      "inputs": {"n_samples": 1000000, "snr_db": [0, 2, 4, 6, 8]},
      "rationale": "用登记的基带仿真工具实测误码率"
    }
  ],
  "confidence_by_dimension": {"plan": 0.8, "requirement": 0.75},
  "assumptions": ["BPSK 单体制"],
  "clarifications": []
}"""

# 单次分解的输出上限。模型爱把约定写成整段话，默认的 2048 token 会让
# JSON 在中途截断 —— 截断的 JSON 解析不出来，整批分解作废。
MAX_OUTPUT_TOKENS = 8192

# inputs 里数值的上界。模型偶尔给千万级样本量，跑到 worker 里会拖成长任务。
_PARAM_CAPS: dict[str, int] = {
    "n_samples": 5000000,
}

# inputs 里数值的下界。样本量与登记的相对容差必须匹配：08 文档表 6 按
# 目标误码率给出建议 N，1e-2~1e-3 区间需 1e6~1e7。N=2e5 时实测误码率
# 的相对标准差已达 4%~16%，与 15% 的相对容差同量级，判定在边界上抖动，
# 任务会反复返工。样本量是判定的输入，不是可随意调小的参数。
_PARAM_FLOORS: dict[str, int] = {
    "n_samples": 1000000,
}


# ---------- 装配材料 ----------

def _criteria(session: Session, rv: RequirementVersion) -> list[AcceptanceCriterion]:
    return list(session.execute(
        select(AcceptanceCriterion)
        .where(AcceptanceCriterion.requirement_version_id
               == rv.requirement_version_id)
        .order_by(AcceptanceCriterion.criterion_no)
    ).scalars())


def _runnable_tools(session: Session) -> list[Tool]:
    """可执行工具：接入状态为 available，且存在工具包。

    平台工具（文档渲染、文件存储等）登记为 available，但没有工具包 ——
    它们由各自的接口直接调用，不进作业队列。混进可执行工具清单，
    建出来的任务会永远等不到执行器。
    """
    from toolpacks.registry import get_toolpack

    tools = session.execute(
        select(Tool).where(Tool.availability == "available")).scalars().all()
    return [t for t in tools if get_toolpack(t.tool_id) is not None]


def _project_members(session: Session, project_id: str) -> list[str]:
    return [m.agent_id for m in session.execute(
        select(Membership).where(Membership.project_id == project_id)
    ).scalars()]


def _profiles_of(session: Session, agent_ids: list[str]) -> dict[str, AgentProfile]:
    if not agent_ids:
        return {}
    return {p.agent_id: p for p in session.execute(
        select(AgentProfile).where(AgentProfile.agent_id.in_(agent_ids))
    ).scalars()}


def _active_agents(session: Session, agent_ids: list[str]) -> dict[str, Agent]:
    if not agent_ids:
        return {}
    return {a.agent_id: a for a in session.execute(
        select(Agent).where(Agent.agent_id.in_(agent_ids),
                            Agent.status == "active")
    ).scalars()}


# ---------- 提示词 ----------

def _tool_block(tool: Tool) -> str:
    lines = ["- %s（%s）" % (tool.tool_id, tool.name)]
    for f in (tool.input_schema or {}).get("fields") or []:
        lines.append("    %s | %s | 必填=%s | %s"
                     % (f.get("field"), f.get("type"),
                        "是" if f.get("required") else "否",
                        f.get("constraint") or ""))
    return "\n".join(lines)


def _clarification_block(session: Session,
                        rv: RequirementVersion) -> list[str]:
    """CEO 答复过的澄清 —— 需求里唯一确定性的参数来源。

    叠层、过孔坐标、去耦容值、VRM 源阻抗这些精确数字全在答复里。
    不把它们写进提示词，模型就只能按自己的理解瞎猜，猜错的参数
    （过孔坐标、容值、源模型）会让下游工具的结论彻底失真，而失败原因
    落在工具上，很难回溯到「答复没进提示词」这一步。

    答复存在 `clarification` 表里（按 direction 关联），不在需求版本的
    assumptions 上 —— 之前读错了地方，提示词里从来没有答复。
    """
    from packages.db.models import Clarification, Direction

    direction_id = session.execute(
        select(Direction.direction_id)
        .where(Direction.project_id == rv.project_id)
        .order_by(Direction.created_at.desc()).limit(1)
    ).scalar_one_or_none()
    if direction_id is None:
        return []

    rows = session.execute(
        select(Clarification.question, Clarification.answer)
        .where(Clarification.direction_id == direction_id,
               Clarification.answer.isnot(None))
        .order_by(Clarification.created_at)
    ).all()
    if not rows:
        return []

    lines = ["CEO 已确认的澄清答复（参数必须逐字照抄，不得改写或推测）："]
    for i, (question, answer) in enumerate(rows, start=1):
        question = str(question or "").strip()
        answer = str(answer or "").strip()
        if not answer:
            continue
        lines.append("  %d. 问：%s" % (i, question))
        lines.append("     答：%s" % answer)
    return lines if len(lines) > 1 else []


def build_prompt(session: Session, rv: RequirementVersion,
                 criteria: list[AcceptanceCriterion],
                 tools: list[Tool],
                 capabilities: list[str]) -> str:
    """装配分解提示词。提示词正文不落库，只记录摘要。"""
    parts = ["需求版本意图：%s" % (rv.intent_summary or "")]
    if rv.deliverables:
        parts.append("交付物：%s" % "；".join(
            str(d.get("name") or d) if isinstance(d, dict) else str(d)
            for d in rv.deliverables))
    if rv.constraints:
        parts.append("约束：%s" % rv.constraints)

    parts.extend(_clarification_block(session, rv))

    if criteria:
        parts.append("验收项：")
        for i, c in enumerate(criteria, start=1):
            parts.append("  %d. %s | 期望=%s | 验证过程=%s"
                         % (i, c.description, c.expected, c.procedure))
    else:
        parts.append("验收项：无")

    if tools:
        parts.append("可用工具（只能用这些）：")
        parts.extend(_tool_block(t) for t in tools)
    else:
        parts.append("可用工具：无")

    parts.append("在岗岗位具备的能力（required_capabilities 只能从这里取）：%s"
                 % ("、".join(capabilities) if capabilities else "无"))

    parts.append(
        "请把上述需求拆成 1 到 8 个任务。任务键用简短英文标识，标题用中文，"
        "inputs 填该工具的参数（未给出的参数平台会按登记缺省值补齐）。"
        "n_samples 不要超过 5000000，也不要低于 1000000 —— 样本量低于"
        "判定所需量级时误码率判定会在容差边界上抖动，任务会反复返工。"
        "rationale、ebn0_convention、q_function_convention 每项不超过 60 字 —— "
        "写长了 JSON 会被截断，整批分解作废。")
    parts.append(
        "沿用前置任务的参数时，写成 {\"ref\": \"<前置任务键>\"} 或 "
        "{\"ref\": \"<前置任务键>/<字段名>\"}；指向前置任务的模型文件时"
        "写 {\"model_ref\": \"<模型文件名>\"}（模型文件名形如 "
        "XXX.tool_xxx）。引用可以嵌在字段内部，此时该字段的其余键是对"
        "被引用模型的补充或覆盖。**不要把参考信息写成普通文本** —— "
        "写成纯字符串后平台无法解析，工具拿到的参数是空的。")
    parts.append("输出必须严格用下面的字段名，不要改写或简写：\n"
                 + OUTPUT_TEMPLATE)
    return "\n\n".join(parts)


# ---------- 校验 ----------

def _pick_registered(tool_ids: list[str], tools_by_id: dict[str, Tool],
                     proposed: dict[str, Any]) -> dict[str, Any]:
    """只取登记过的输入字段。

    登记之外的字段一律丢掉 —— 工具入口按 input_schema 校验，未登记
    的字段会让整份入参被判非法。丢掉之前先解引用，所以这一步只做
    「筛字段」。
    """
    picked: dict[str, Any] = {}
    for tool_id in tool_ids:
        tool = tools_by_id.get(tool_id)
        if tool is None:
            continue
        for f in (tool.input_schema or {}).get("fields") or []:
            name = f.get("field")
            if not name or name in picked:
                continue
            if name in proposed:
                picked[name] = proposed[name]
    return picked


def _merged_inputs(tool_ids: list[str], tools_by_id: dict[str, Tool],
                   proposed: dict[str, Any]) -> dict[str, Any]:
    """把模型给的参数与登记缺省值合并。必填字段不得缺。"""
    merged: dict[str, Any] = {}
    for tool_id in tool_ids:
        tool = tools_by_id.get(tool_id)
        if tool is None:
            continue
        fields = (tool.input_schema or {}).get("fields") or []
        defaults = TOOL_PARAM_DEFAULTS.get(tool_id, {})
        for f in fields:
            name = f.get("field")
            if not name:
                continue
            if name in proposed:
                merged[name] = _merge_default(name, defaults.get(name),
                                              proposed[name])
                continue
            if name in defaults:
                merged[name] = defaults[name]
                continue
            if f.get("required"):
                merged[name] = _GENERIC_DEFAULTS.get(f.get("type"), "")
    # 样本量下限随信噪比序列走：序列里最严的点定样本量；单机不可复现
    # 的点（误码率需超过 1e8 样本才测得出）直接剔除。
    if "snr_db" in merged:
        snr_db = merged.get("snr_db") or []
        if isinstance(snr_db, list) and snr_db:
            merged["snr_db"] = _reproducible_snrs(snr_db) or snr_db
    if "n_samples" in merged and "snr_db" in merged:
        required = _required_samples(merged.get("snr_db") or [])
        if required:
            merged["n_samples"] = max(int(merged["n_samples"]), required)
    return merged


def _merge_default(name: str, default: Any, proposed: Any) -> Any:
    """缺省值与模型给的参数合并。

    **只有叠层按键合并**（缺省作底、模型给的键覆盖其上）。模型常给一个
    「残缺的对象参数」—— 叠层里只写了板尺寸与几处覆盖，层定义、过孔、
    端口指望平台补齐；整体替换会把缺省里的层定义全丢掉，工具拿到的
    叠层没有介质层，直接失败。

    其余对象字段不合并：同一物理量常有别名键（频段的 f_min_hz 与
    start_hz、容值的 value_uF 与 capacitance_f），把两套键混在一起，
    归一化层按固定优先级读到的可能是缺省那一套 —— 需求给的频段会被
    悄悄换成登记频段。数组也不合并：去耦支路清单是并列的整体，逐项
    合并会多出模型没要求的支路。
    """
    if name == "stackup" and isinstance(default, dict) \
            and isinstance(proposed, dict):
        merged = dict(default)
        merged.update(proposed)
        return merged
    return _bounded(name, proposed)


def _bounded(name: str, value: Any) -> Any:
    """给数值参数封顶封底。

    模型偶尔给千万级样本量，跑起来是一组长任务；也会给十万级 —— 那低于
    判定所需样本量，任务会反复返工。
    """
    if not isinstance(value, int) or isinstance(value, bool):
        return value
    cap = _PARAM_CAPS.get(name)
    floor = _PARAM_FLOORS.get(name)
    if cap is not None:
        value = min(value, cap)
    if floor is not None:
        value = max(value, floor)
    return value


# 重复采样判据要求 5 次独立重复的误码率相对标准差小于 0.25。误码数按
# 泊松分布时相对标准差约为 1/sqrt(e)，故每点至少要观测到 16 个误码，
# 否则重复采样全落在同一侧，稳定性判据必然失败。
_REPEAT_MIN_ERRORS = 16

# 样本量的可用上限。超过这个量级，单机仿真进入计算瓶颈。
_MAX_SAMPLES = 5000000


def _required_samples(snr_db: list[Any]) -> int:
    """按信噪比序列算判定所需的最小样本量。

    理论误码率随信噪比快速下降（10dB 处约 4e-6），样本量不足时该点的
    误码数太少，重复采样稳定性与曲线包含判据都会在边界上抖动。取序列
    中最严的一点定样本量 —— 一个点不够，整批都不够。
    """
    worst = _worst_theory(snr_db)
    if worst <= 0:
        return 0
    return int(math.ceil(_REPEAT_MIN_ERRORS / worst))


def _worst_theory(snr_db: list[Any]) -> float:
    """序列中最低的理论误码率 —— 最严的那一点。"""
    worst = 0.0
    for snr in snr_db:
        try:
            value = float(snr)
        except (TypeError, ValueError):
            continue
        linear = 10.0 ** (value / 10.0)
        if linear <= 0:
            continue
        worst = max(worst, 0.5 * math.erfc(math.sqrt(linear)))
    return worst


def _reproducible_snrs(snr_db: list[Any]) -> list[Any]:
    """筛掉单机不可复现的信噪比点。

    08 文档表 6：目标误码率低于 1e-4 需超过 1e8 样本，超出单机仿真
    合理范围，应改用等效方法或明确标注不可复现。留着的点会让整批
    判定失败 —— 不可复现的目标不该写进验收条件。
    """
    out = []
    for snr in snr_db:
        try:
            value = float(snr)
        except (TypeError, ValueError):
            continue
        linear = 10.0 ** (value / 10.0)
        if linear <= 0:
            continue
        p_theory = 0.5 * math.erfc(math.sqrt(linear))
        if _REPEAT_MIN_ERRORS / p_theory > _MAX_SAMPLES:
            continue
        out.append(snr)
    return out


def _capability_set(profiles: dict[str, AgentProfile]) -> list[str]:
    caps: set[str] = set()
    for p in profiles.values():
        raw = p.capabilities or {}
        caps.update(raw.keys() if isinstance(raw, dict) else list(raw))
    return sorted(caps)


def _eligible_members(tool_ids: list[str], member_ids: list[str],
                      profiles: dict[str, AgentProfile]) -> list[str]:
    """能执行这些工具的项目成员。"""
    out = []
    for aid in member_ids:
        p = profiles.get(aid)
        if p is None or (p.availability or "") != "available":
            continue
        if p.tools is None or not set(tool_ids).issubset(set(p.tools or [])):
            continue
        out.append(aid)
    return out


def _resolve_capabilities(declared: list[str], eligible: list[str],
                           profiles: dict[str, AgentProfile]) -> list[str]:
    """把模型声明的能力收敛到派发层能兑现的范围。

    硬过滤要求候选岗位的能力是任务所需能力的超集。声明了项目里无人
    具备的能力，任务会卡在 NO_CAPABLE_AGENT 永远派不出去。这里取
    能兑现的声明值，否则退到合格成员的公共能力（派发必然成立）。
    """
    if not declared:
        return []
    common: set[str] | None = None
    for aid in eligible:
        raw = profiles[aid].capabilities or {}
        caps = set(raw.keys() if isinstance(raw, dict) else list(raw))
        common = caps if common is None else (common & caps)
    fallback = sorted(common or set())
    for aid in eligible:
        raw = profiles[aid].capabilities or {}
        caps = set(raw.keys() if isinstance(raw, dict) else list(raw))
        if set(declared).issubset(caps):
            return sorted(set(declared))
    return fallback


# ---------- 分解 ----------

def _already_decomposed(rv: RequirementVersion) -> dict[str, Any] | None:
    assumptions = rv.assumptions or {}
    if isinstance(assumptions, dict):
        marker = assumptions.get("decomposition")
        if isinstance(marker, dict):
            return marker
    return None


def decompose_requirement(session: Session, requirement_version_id: str, *,
                          actor_id: str = DECOMPOSER_ACTOR,
                          transport: Callable[..., tuple[str, int, int]] | None = None,
                          ) -> dict[str, Any]:
    """分解一个冻结的需求版本。返回分解结果。

    返回字典的 status 取值：
      decomposed          已分解并建出任务
      already_decomposed  此前已分解，本次不重复建模
      not_frozen          需求版本未冻结
      no_runnable_tool    没有可执行工具，无法分解
      model_unavailable   模型不可用，未建任务
      invalid_output      模型输出不合规，未建任务
    """
    rv = session.get(RequirementVersion, requirement_version_id)
    if rv is None:
        raise ApiError("NOT_FOUND", "需求版本不存在: " + requirement_version_id)

    if rv.status != "frozen":
        return {"status": "not_frozen", "requirement_version_id": rv.requirement_version_id,
                "reason": "需求版本未冻结"}

    marker = _already_decomposed(rv)
    if marker is not None:
        return {"status": "already_decomposed",
                "requirement_version_id": rv.requirement_version_id,
                "task_ids": list(marker.get("task_ids") or []),
                "skipped": list(marker.get("skipped") or [])}

    tools = _runnable_tools(session)
    if not tools:
        return {"status": "no_runnable_tool",
                "requirement_version_id": rv.requirement_version_id,
                "reason": "没有接入完成且带工具包的可执行工具"}

    criteria = _criteria(session, rv)
    member_ids = _project_members(session, rv.project_id)
    profiles = _profiles_of(session, member_ids)
    active = _active_agents(session, member_ids)
    eligible_members = [a for a in member_ids if a in active]
    capabilities = _capability_set(
        _profiles_of(session, list(active.keys())))

    prompt = build_prompt(session, rv, criteria, tools, capabilities)

    from packages.adapters.model_client import ModelRequest, invoke_model

    try:
        result = invoke_model(
            session,
            ModelRequest(agent_id=DECOMPOSER_AGENT_ID, prompt=prompt,
                         system=SYSTEM_PROMPT, data_level="internal",
                         output_schema=DECOMPOSITION_SCHEMA,
                         project_id=rv.project_id,
                         max_output_tokens=MAX_OUTPUT_TOKENS),
            transport=transport)
    except ApiError as exc:
        # 输出不合规与模型不可用是两回事：前者模型答了但答错，后者根本没答。
        status = ("invalid_output" if exc.code == "MODEL_SCHEMA_INVALID"
                  else "model_unavailable")
        record_audit(session, project_id=rv.project_id, actor_id=actor_id,
                     action="requirement.decompose_skipped",
                     subject_type="requirement_version",
                     subject_id=rv.requirement_version_id,
                     detail={"code": exc.code, "reason": exc.detail})
        return {"status": status,
                "requirement_version_id": rv.requirement_version_id,
                "code": exc.code, "reason": exc.detail}

    payload = result.output
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), list):
        record_audit(session, project_id=rv.project_id, actor_id=actor_id,
                     action="requirement.decompose_skipped",
                     subject_type="requirement_version",
                     subject_id=rv.requirement_version_id,
                     detail={"code": "MODEL_SCHEMA_INVALID",
                             "reason": "模型输出不含任务数组"})
        return {"status": "invalid_output",
                "requirement_version_id": rv.requirement_version_id,
                "code": "MODEL_SCHEMA_INVALID"}

    tools_by_id = {t.tool_id: t for t in tools}
    criterion_ids = [c.criterion_id for c in criteria]

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    key_to_task_id: dict[str, str] = {}
    # 模型键 → 该任务的已合并入参。跨任务引用从这里取值。
    producers: dict[str, dict[str, Any]] = {}
    unresolved_refs: list[dict[str, Any]] = []

    for index, spec in enumerate(payload["tasks"], start=1):
        if not isinstance(spec, dict):
            skipped.append({"index": index, "reason": "任务项不是对象"})
            continue

        proposed_tools = [str(t) for t in (spec.get("required_tools") or [])]
        runnable = [t for t in proposed_tools if t in tools_by_id]
        if not runnable:
            skipped.append({"index": index, "key": str(spec.get("key") or ""),
                            "reason": "所需工具未接入或无工具包",
                            "required_tools": proposed_tools})
            continue

        eligible = _eligible_members(runnable, eligible_members, profiles)
        if not eligible:
            skipped.append({"index": index, "key": str(spec.get("key") or ""),
                            "reason": "项目内无岗位可执行该工具",
                            "required_tools": runnable})
            continue

        declared_caps = [str(c) for c in (spec.get("required_capabilities") or [])]
        caps = _resolve_capabilities(declared_caps, eligible, profiles)

        crit_indexes = spec.get("criterion_indexes") or []
        task_criteria = [criterion_ids[i - 1] for i in crit_indexes
                         if isinstance(i, int) and 1 <= i <= len(criterion_ids)]

        raw_key = str(spec.get("key") or "").strip()
        model_key = raw_key if _KEY_RE.match(raw_key) else "T%d" % index
        key = "%s%d-%s" % (KEY_PREFIX, rv.version_no, model_key)
        suffix = index
        while key in key_to_task_id:
            suffix += 1
            key = "%s%d-%s-%d" % (KEY_PREFIX, rv.version_no, model_key, suffix)

        title = str(spec.get("title") or model_key).strip()[:200] or model_key
        inputs = spec.get("inputs")
        inputs = inputs if isinstance(inputs, dict) else {}

        # 跨任务参数引用解引用。前置任务的参数由模型键索引。
        #
        # 顺序要紧：**先解引用、再与缺省合并**。反过来的话，缺省的叠层
        # 会把引用来的那份真叠层整个顶掉 —— 引用解了等于没解。
        proposed = _pick_registered(runnable, tools_by_id, inputs)
        proposed, unresolved = _resolve_task_refs(proposed, producers)
        for item in unresolved:
            unresolved_refs.append(dict(item, task_key=model_key))
        merged = _merged_inputs(runnable, tools_by_id, proposed)

        depends = spec.get("depends_on_indexes") or []
        dep_ids = [key_to_task_id[i] for i in depends
                   if isinstance(i, int) and i in key_to_task_id]

        task = create_task(
            session, project_id=rv.project_id, actor_id=actor_id,
            key=key, title=title,
            requirement_version_id=rv.requirement_version_id,
            inputs=[merged] if merged else [],
            outputs=list(rv.deliverables or []),
            depends_on=dep_ids, criterion_ids=task_criteria,
            required_capabilities=caps, required_tools=runnable,
            required_data_level="internal")
        key_to_task_id[index] = task.task_id
        # 登记为可被后续任务引用的参数来源。模型键与落库键都登记：
        # 引用可能写「stackup_port_model」也可能写「RV1-stackup_port_model」。
        producers[model_key] = merged
        producers[key] = merged
        created.append({"task_id": task.task_id, "key": key,
                        "tools": runnable, "capabilities": caps})

    # 分解结论写回需求版本：置信度、假设、以及「待接入能力」。
    assumptions = rv.assumptions if isinstance(rv.assumptions, dict) else {}
    assumptions = dict(assumptions)
    pending = [s for s in skipped
               if s.get("reason") == "所需工具未接入或无工具包"]
    if pending:
        assumptions.setdefault("pending_capabilities", []).extend(
            [{"task": s.get("key") or s.get("index"),
              "required_tools": s.get("required_tools") or []} for s in pending])
    assumptions["decomposition"] = {
        "status": "decomposed",
        "task_ids": [c["task_id"] for c in created],
        "skipped": skipped,
        # 没能解开的跨任务引用。留着不动比替模型编一个值诚实 ——
        # 但必须登记出来，否则人看不到「这个任务的入参还是引用形状」。
        "unresolved_refs": unresolved_refs,
        "model_profile_id": result.model_profile_id,
        "model_id": result.model_id,
        "invocation_id": result.invocation_id,
        "at": now().isoformat(),
    }
    rv.assumptions = assumptions
    if isinstance(payload.get("confidence_by_dimension"), dict):
        rv.confidence_by_dimension = payload["confidence_by_dimension"]
    session.flush()

    append_event(session, project_id=rv.project_id, type="direction.analyzed",
                 actor_id=actor_id,
                 payload={"requirement_version_id": rv.requirement_version_id,
                          "confidence_by_dimension": rv.confidence_by_dimension or {},
                          "assumptions": payload.get("assumptions") or [],
                          "clarifications": payload.get("clarifications") or []})

    record_audit(session, project_id=rv.project_id, actor_id=actor_id,
                 action="requirement.decompose", subject_type="requirement_version",
                 subject_id=rv.requirement_version_id,
                 detail={"task_ids": [c["task_id"] for c in created],
                         "skipped": skipped,
                         "model_profile_id": result.model_profile_id,
                         "model_id": result.model_id})

    return {"status": "decomposed",
            "requirement_version_id": rv.requirement_version_id,
            "task_ids": [c["task_id"] for c in created],
            "tasks": created, "skipped": skipped,
            "unresolved_refs": unresolved_refs}


def pending_requirement_versions(session: Session,
                                 limit: int = 20) -> list[RequirementVersion]:
    """待分解的需求版本：已冻结且尚未分解。按版本号升序，先到先分解。"""
    rows = session.execute(
        select(RequirementVersion)
        .where(RequirementVersion.status == "frozen")
        .order_by(RequirementVersion.created_at)
    ).scalars().all()
    out = []
    for rv in rows:
        if _already_decomposed(rv) is None:
            out.append(rv)
        if len(out) >= limit:
            break
    return out


__all__ = ["DECOMPOSER_ACTOR", "DECOMPOSER_AGENT_ID", "DECOMPOSITION_SCHEMA",
           "TOOL_PARAM_DEFAULTS", "build_prompt", "decompose_requirement",
           "pending_requirement_versions"]