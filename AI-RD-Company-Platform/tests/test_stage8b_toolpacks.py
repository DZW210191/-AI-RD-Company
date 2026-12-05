# -*- coding: utf-8 -*-
"""阶段8续：六个学科工具包（电源域 / EDA / 数值求解 / 性质预测 /
骨架跃迁 / 证据分层）的端到端回归。

与 test_stage8_toolpacks.py 同构，覆盖：
- 产物齐全：manifest 登记的每个产物都真实落盘且非空
- 校验条目形状：criterion / level / status / tolerance_applied /
  actual 里带可比字段（阶段 7 的独立复核链路才能抽到测量并比对）
- 判据集合固定：判据名逐条对得上，防止判据被悄悄删掉
- 复现性：同种子两次运行，CSV/JSON 逐字节一致
  （docx 内嵌时间戳，不参与字节比对）
- 参数校验：未登记 / 越界的输入必须被拒绝，不得静默通过
- 登记一致性：manifest 的产物清单与实际产出、artifact_outputs 登记一致
"""
from __future__ import annotations

import hashlib
import json
import os

import pytest

# 九个学科工具包：tool_id → 工具包目录名
DISCIPLINE_PACKS = [
    ("tool_spice_pd", "spice_pd"),
    ("tool_eda_flow", "eda_flow"),
    ("tool_fem_solver", "fem_solver"),
    ("tool_mol_property", "mol_property"),
    ("tool_scaffold_split", "scaffold_split"),
    ("tool_evidence_tier", "evidence_tier"),
    ("tool_mujoco_rigidbody", "mujoco_rigidbody"),
    ("tool_taichi_numerics", "taichi_numerics"),
    ("tool_pymunk_rigidbody2d", "pymunk_rigidbody2d"),
]


# ---------- 通用助手 ----------

def _run_pack(module_name: str, params: dict, out_dir: str,
              seed: int = 20260101) -> tuple[int, list[dict]]:
    """进程内跑一次工具包。

    不用 subprocess 抓 stdout：Windows 下中文输出是 GBK，
    进程内调用才能按 UTF-8 读产物。
    """
    import importlib

    mod = importlib.import_module(module_name + ".main")
    return mod.run(dict(params), out_dir, seed)


def _assert_outputs(out_dir: str, names: list[str]) -> None:
    for name in names:
        path = os.path.join(out_dir, name)
        assert os.path.exists(path), "缺少产物: " + name
        assert os.path.getsize(path) > 0, "产物为空: " + name


def _assert_validation_shape(results: list[dict], min_count: int) -> None:
    assert len(results) >= min_count
    for r in results:
        assert r["criterion"], "判据缺 criterion"
        assert r["level"] in ("L1", "L2", "L3"), \
            "判据层级非法: %s" % r["level"]
        assert r["status"] in ("passed", "failed")
        assert "tolerance_applied" in r
        # 阶段 7 只抽 actual.p_hat / actual.ber，缺了就比对落空
        assert "p_hat" in r["actual"] or "passed" in r["actual"], \
            "判据 %s 的 actual 没有可比字段" % r["criterion"]


def _digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ---------- 电源域分析（tool_spice_pd） ----------

SPICE_PARAMS = {
    "stackup": {
        "model": "rectangular_plane",
        "layers": [
            {"name": "prepreg", "thickness_m": 1e-5, "eps_r": 4.2,
             "tan_d": 0.02},
            {"name": "core", "thickness_m": 1e-5, "eps_r": 4.4,
             "tan_d": 0.015},
        ],
    },
    "decoupling": [
        {"name": "C_a", "capacitance_f": 1e-7, "esl_h": 2e-10,
         "esr_ohm": 0.005},
        {"name": "C_b", "capacitance_f": 1e-8, "esl_h": 5e-11,
         "esr_ohm": 0.003},
    ],
    "loop_inductance_h": 1e-11,
    "load_ref": {"model": "current_source", "current_a": 0.02,
                 "load_ohm": 0.0, "capacitance_f": 0.0, "noise_a": 0.05},
    "width_m": 0.1,
    "length_m": 0.1,
    "connection_ohm": 0.001,
    "plane_loop_inductance_h": 2e-10,
    "ripple_limit_v": 0.05,
    "freq_range": {"f_min": 1e5, "f_max": 1e9, "points": 1024},
    "seed": 20260101,
}

SPICE_CRITERIA = {
    "input_model_self_consistent",
    "scan_covers_registered_band",
    "rc_branch_matches_analytic",
    "srf_location_matches_analytic",
    "plane_dc_resistance_matches_sheet",
    "resonance_matches_closed_form",
    "decoupling_reduces_peak_impedance",
    "parameter_scan_monotonic",
    "output_recomputation_agreement",
    "ripple_recomputation_agreement",
    "bitwise_identical_reproduction",
}


@pytest.fixture(scope="module")
def spice_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("spice"))
    code, results = _run_pack("toolpacks.spice_pd", SPICE_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_spice_real_run_outputs(spice_run):
    _assert_outputs(spice_run["dir"], [
        "impedance_curve.csv", "eye_margin.csv", "sensitivity_rank.csv",
        "loop_sweep.csv", "capacitance_sweep.csv", "impedance_curve.png",
        "eye_margin.png", "system_diagram.svg", "report.md", "report.docx",
        "model.json", "run.log", "config.json", "validation.json",
    ])
    assert spice_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in spice_run["results"])


def test_spice_validation_shape(spice_run):
    _assert_validation_shape(spice_run["results"], 11)
    assert {r["criterion"] for r in spice_run["results"]} == SPICE_CRITERIA


def test_spice_decoupling_improves_impedance(spice_run):
    """去耦支路必须真的把峰值阻抗压下去 —— 这是电源域分析的结论。"""
    entry = [r for r in spice_run["results"]
             if r["criterion"] == "decoupling_reduces_peak_impedance"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["with_caps_peak_ohm"] < \
        entry["actual"]["without_caps_peak_ohm"]


def test_spice_band_coverage_matches_registered_band(spice_run):
    entry = [r for r in spice_run["results"]
             if r["criterion"] == "scan_covers_registered_band"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["f_min"] == 1e5
    assert entry["actual"]["f_max"] == 1e9


def test_spice_same_seed_same_output(tmp_path):
    a = os.path.join(str(tmp_path), "a")
    b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.spice_pd", SPICE_PARAMS, a)
    _run_pack("toolpacks.spice_pd", SPICE_PARAMS, b)
    for name in ("impedance_curve.csv", "config.json", "validation.json"):
        assert _digest(os.path.join(a, name)) == _digest(os.path.join(b, name))


def test_spice_rejects_unregistered_input_model():
    from toolpacks.spice_pd import simulate

    bad = json.loads(json.dumps(SPICE_PARAMS["stackup"]))
    bad["model"] = "not_registered"
    with pytest.raises(ValueError):
        simulate.validate_stackup(bad)


def test_spice_rejects_empty_stackup():
    from toolpacks.spice_pd import simulate

    with pytest.raises(ValueError):
        simulate.validate_stackup({"model": "rectangular_plane", "layers": []})


def test_spice_rejects_negative_loss_tangent():
    from toolpacks.spice_pd import simulate

    bad = json.loads(json.dumps(SPICE_PARAMS["stackup"]))
    bad["layers"][0]["tan_d"] = -0.02
    with pytest.raises(ValueError):
        simulate.validate_stackup(bad)


def test_spice_rejects_empty_decoupling():
    from toolpacks.spice_pd import simulate

    with pytest.raises(ValueError):
        simulate.validate_decoupling([])


def test_spice_rejects_duplicate_cap_name():
    from toolpacks.spice_pd import simulate

    caps = json.loads(json.dumps(SPICE_PARAMS["decoupling"]))
    caps[1]["name"] = caps[0]["name"]
    with pytest.raises(ValueError):
        simulate.validate_decoupling(caps)


def test_spice_rejects_inverted_freq_range():
    from toolpacks.spice_pd import simulate

    with pytest.raises(ValueError):
        simulate.validate_freq_range(
            {"f_min": 1e9, "f_max": 1e5, "points": 1024}, 1024)


def test_spice_rejects_too_few_freq_points():
    from toolpacks.spice_pd import simulate

    with pytest.raises(ValueError):
        simulate.validate_freq_range(
            {"f_min": 1e5, "f_max": 1e9, "points": 4}, 1024)


# ---------- 归一化层：工程口径 → 工具内部口径 ----------

def _engineering_params() -> dict:
    """一份工程口径的电源域参数（单位是 mm / nH / uF / MHz）。"""
    return {
        "stackup": {
            "board_outline_mm": [100, 80],
            "layers": [
                {"name": "L1", "type": "copper", "thickness_um": 35},
                {"name": "D1", "type": "dielectric", "thickness_mm": 0.2,
                 "eps_r": 4.5, "tan_d": 0.02},
                {"name": "L3", "type": "copper", "thickness_um": 35},
                {"name": "D2", "type": "dielectric", "thickness_mm": 0.2,
                 "eps_r": 4.5, "tan_d": 0.02},
                {"name": "L5", "type": "copper", "thickness_um": 35},
            ],
            "vias": [{"type": "power_plane_via", "x": 5, "y": 5,
                      "diameter_mm": 0.3}],
            "traces": [{"layer": "L3", "width_mm": 0.5,
                        "points": [{"x": 30, "y": 40}, {"x": 50, "y": 38}]}],
            "ports": {
                "excitation": {"name": "VRM_PORT", "via_xy": [10, 10],
                               "via_diameter_mm": 0.6,
                               "pad_diameter_mm": 1.2,
                               "antipad_diameter_mm": 1.6},
                "observation": {"name": "PDN_PORT", "via_xy": [50, 40],
                                "via_diameter_mm": 0.6,
                                "pad_diameter_mm": 1.2,
                                "antipad_diameter_mm": 1.6},
            },
            "vrm_source": {"model": "series_rl", "series_r_ohm": 0.5,
                           "series_l_nH": 2.2},
        },
        "decoupling": [
            {"type": "capacitor", "value_uF": 10, "esr_ohm": 0.02,
             "esl_nH": 0.5, "x": 47, "y": 38},
            {"type": "inductor", "value_nH": 100},
        ],
        "load_ref": "selfbuilt://pdn_load_default_v1",
        "freq_range": {"fmin_hz": 1e7, "fmax_hz": 2e9, "num_points": 200,
                       "spacing": "log"},
        "connection_ohm": 0.005,
        "ripple_limit_v": 0.05,
        "target_impedance": {"r_target_ohm": 0.05, "value_uF": 10},
    }


def test_normalize_converts_engineering_units():
    """工程口径的 mm / nH / uF / Hz 必须换算到工具内部口径。

    这条防的是单位后缀没被识别时把 2.2 nH 当成 2.2 H —— 差九个
    数量级且不报错，结论全错但校验判据照样通过。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_engineering_params())

    assert out["vrm_series_l_h"] == pytest.approx(2.2e-9)
    assert out["vrm_series_r_ohm"] == pytest.approx(0.5)
    assert out["freq_range"]["f_min"] == pytest.approx(1e7)
    assert out["freq_range"]["f_max"] == pytest.approx(2e9)
    assert out["freq_range"]["points"] == 200
    # 介质层 0.2 mm 两层，铜层 35 um 三层。
    assert out["media_total_thickness_m"] == pytest.approx(4e-4)
    assert out["copper_thickness_um"] == pytest.approx(105)
    # 铜层从介质叠层里剔出，只剩两层介质。
    assert len(out["stackup"]["layers"]) == 2
    # 目标阻抗：Rtarget 50 mΩ，C 10 uF。
    assert out["target_r_ohm"] == pytest.approx(0.05)
    assert out["target_c_f"] == pytest.approx(10e-6)


def test_normalize_resolves_selfbuilt_load_reference():
    """`selfbuilt://` 引用必须解析成可用的负载，不能原样透传。

    原样透传时工具看到的是「不是对象」，电流取 0，失败原因落在
    工具上，看不出是引用没解析。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_engineering_params())

    assert out["load"]["model"] == "current_source"
    assert out["load"]["current_a"] == pytest.approx(
        normalize.DEFAULT_LOAD_CURRENT_A)
    assert out["load"]["current_a"] > 0


def test_normalize_explicit_load_overrides_reference():
    """显式给了 load 时以显式为准，引用退居其次。"""
    from toolpacks.spice_pd import normalize

    params = _engineering_params()
    params["load"] = {"model": "current_source", "current_a": 3.5}
    out = normalize.normalize_params(params)

    assert out["load"]["current_a"] == pytest.approx(3.5)


def test_normalize_separates_vrm_outlet_inductors_from_caps():
    """VRM 出口的电感是路径串联件，不能混进并联去耦支路。

    混进去会让去耦网络凭空多出一条电感支路，峰值与抗谐振位置都跟着
    跑偏 —— 而所有校验判据仍然会通过。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_engineering_params())

    assert len(out["decoupling"]["caps"]) == 1
    assert out["decoupling"]["caps"][0]["capacitance_f"] == pytest.approx(10e-6)
    assert out["decoupling"]["caps"][0]["esr_ohm"] == pytest.approx(0.02)
    assert out["decoupling"]["caps"][0]["esl_h"] == pytest.approx(0.5e-9)
    assert out["decoupling"]["series_inductance_h"] == pytest.approx(100e-9)


def test_normalize_empty_decoupling_is_allowed():
    """去耦网络为空是合法输入 —— 「去耦前基线」就靠它。"""
    from toolpacks.spice_pd import normalize

    params = _engineering_params()
    params["decoupling"] = []
    out = normalize.normalize_params(params)

    assert out["decoupling"]["caps"] == []


def test_normalize_geometry_to_meters():
    """mm 口径的板框与坐标必须换算成米。"""
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_engineering_params())

    assert out["width_m"] == pytest.approx(0.1)
    assert out["length_m"] == pytest.approx(0.08)
    assert out["excitation_xy_m"] == pytest.approx([0.01, 0.01])
    assert out["observation_xy_m"] == pytest.approx([0.05, 0.04])
    assert out["port_via_diameter_m"] == pytest.approx(0.6e-3)
    assert out["port_pad_diameter_m"] == pytest.approx(1.2e-3)
    assert out["port_antipad_diameter_m"] == pytest.approx(1.6e-3)


def test_normalize_frequency_suffix_is_case_insensitive():
    """MHz / mHz 这类大小写混写的后缀也要认。"""
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_freq_range(
        {"f_min_MHz": 10, "f_max_MHz": 2000, "points": 200})

    assert out["f_min"] == pytest.approx(1e7)
    assert out["f_max"] == pytest.approx(2e9)


# ---------- 归一化层：模型原样给的工程口径（裸 value / quantity / 几何） ----------

def _model_native_params() -> dict:
    """模型在任务里原样给出的参数形态。

    与 `_engineering_params()` 不同，这一份是**模型自己写的**：裸
    `value`（已是 SI）、`quantity` 批次展开、`ground_vias.coordinates_mm`、
    `vrm_connection_via.coordinate_mm`、`l3_traces`、`ports.*.coordinate_mm`。
    这一形态此前会让归一化层认不出容值，工具直接 exit 1。
    """
    return {
        "stackup": {
            "board_size_m": [0.1, 0.08],
            "layers": [
                {"name": "L1", "type": "copper", "role": "ground",
                 "thickness_m": 3.5e-05},
                {"name": "L2", "type": "dielectric", "material": "FR4",
                 "thickness_m": 0.0002, "dk": 4.5, "df": 0.02},
                {"name": "L3", "type": "copper", "role": "power",
                 "thickness_m": 3.5e-05},
                {"name": "L4", "type": "dielectric", "material": "FR4",
                 "thickness_m": 0.0002, "dk": 4.5, "df": 0.02},
                {"name": "L5", "type": "copper", "role": "ground",
                 "thickness_m": 3.5e-05},
            ],
            "ground_vias": {
                "diameter_m": 0.0003,
                "coordinates_mm": [[5, 5], [5, 40], [5, 75], [45, 5],
                                   [45, 75], [95, 5], [95, 40], [95, 75],
                                   [50, 35], [50, 40], [50, 45], [30, 40]],
            },
            "vrm_connection_via": {"coordinate_mm": [10, 10],
                                   "diameter_m": 0.0003},
            "l3_traces": [
                {"width_m": 0.0005, "start_mm": [30, 40],
                 "end_mm": [50, 38], "layer": "L3"},
                {"width_m": 0.0005, "start_mm": [50, 35],
                 "end_mm": [48, 40], "layer": "L3"},
            ],
            "ports": {
                "excitation": {"name": "VRM_PORT", "coordinate_mm": [10, 10]},
                "observation": {"name": "CHIP_PORT", "coordinate_mm": [50, 40]},
                "via_diameter_m": 0.0006,
                "pad_diameter_m": 0.0012,
                "antipad_diameter_m": 0.0016,
            },
            "vrm_source": {
                "type": "ideal_voltage_source_series_rl",
                "series_resistance_ohm": 0.5,
                "series_leakage_inductance_h": 2.2e-09,
            },
        },
        "decoupling": [
            {"type": "inductor", "value": 1e-07, "quantity": 2,
             "location": "VRM出口"},
            {"type": "capacitor", "value": 1e-05, "esr_ohm": 0.02,
             "esl_h": 5e-10, "quantity": 4, "coordinate_mm": [47, 38]},
        ],
        "load_ref": "selfbuilt://pdn_load_default_v1",
        "freq_range": {"f_min": 1e7, "f_max": 2e9, "points": 200},
        "connection_ohm": 0.005,
        "ripple_limit_v": 0.05,
        "target_impedance": {"r_target_ohm": 0.05, "value_uF": 10},
    }


def test_normalize_bare_value_uses_magnitude_to_pick_unit():
    """裸 `value` 按量级判读单位。

    模型给 `value: 1e-05` 就是 10 uF（已是 SI），给 `value: 10` 就是
    10 uF（工程习惯）。两种写法都出现在模型输出里，认不出来就会
    「容值非法」直接 exit 1。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_model_native_params())
    caps = out["decoupling"]["caps"]

    # 4 颗 10uF 被 quantity 展开成 4 条并联支路。
    assert len(caps) == 4
    for cap in caps:
        assert cap["capacitance_f"] == pytest.approx(10e-6)
        assert cap["esr_ohm"] == pytest.approx(0.02)
        assert cap["esl_h"] == pytest.approx(0.5e-9)


def test_normalize_bare_value_engineering_magnitude():
    """裸 `value: 10`（电容）与 `value: 100`（电感）按工程习惯单位读。"""
    from toolpacks.spice_pd import normalize

    assert normalize.normalize_value_with_unit({"value": 10}, "capacitor") \
        == pytest.approx(10e-6)
    assert normalize.normalize_value_with_unit({"value": 100}, "inductor") \
        == pytest.approx(100e-9)
    # 电容落在合理 SI 区间内时按 SI 读。
    assert normalize.normalize_value_with_unit({"value": 1e-05}, "capacitor") \
        == pytest.approx(1e-5)


def test_normalize_explicit_unit_field_wins_over_magnitude():
    """显式给了 `unit` 就按它走，不猜。"""
    from toolpacks.spice_pd import normalize

    assert normalize.normalize_value_with_unit(
        {"value": 10, "unit": "uF"}, "capacitor") == pytest.approx(10e-6)
    assert normalize.normalize_value_with_unit(
        {"value": 10, "unit": "nF"}, "capacitor") == pytest.approx(10e-9)


def test_normalize_quantity_expands_caps_to_parallel_branches():
    """电容的 quantity 是**并联**颗数，每颗一条支路。

    串并搞错的话抗谐振位置会整个跑掉 —— 而所有校验判据仍然会通过。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_model_native_params())
    caps = out["decoupling"]["caps"]

    assert len(caps) == 4
    assert [c["name"] for c in caps] == ["C2#1", "C2#2", "C2#3", "C2#4"]
    # 四条支路规格完全相同 —— 真是并联，不是串联累加。
    assert len({round(c["capacitance_f"], 18) for c in caps}) == 1


def test_normalize_quantity_of_inductor_is_series_multiplication():
    """电感的 quantity 是**串联**颗数，总量 = 单颗 × 颗数。

    电感串在供电路径上，颗数越多回路电感越大 —— 这与电容并联展开
    恰好相反，两处若都按并联处理，VRM 出口电感会被算成一条支路。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_model_native_params())

    assert out["decoupling"]["series_inductance_h"] == pytest.approx(200e-9)
    assert out["decoupling"]["caps"], "电感不能混进并联电容支路"


def test_normalize_extracts_model_native_geometry():
    """模型原样的几何键名都要被认出。

    过孔、走线、端口坐标认不出来的话，回路电感与端口位置就凭空
    缺一块，而判据仍可能通过。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_model_native_params())

    assert out["width_m"] == pytest.approx(0.1)
    assert out["length_m"] == pytest.approx(0.08)
    # 12 颗地过孔 + 走线与端口坐标。
    assert out["via_count"] == 12
    assert len(out["via_xy_m"]) == 12
    assert out["vrm_via_xy_m"] == pytest.approx([0.01, 0.01])
    assert out["excitation_xy_m"] == pytest.approx([0.01, 0.01])
    assert out["observation_xy_m"] == pytest.approx([0.05, 0.04])
    # 两条 L3 走线。
    traces = out["traces"]
    assert len(traces) == 2
    assert traces[0]["start_m"] == pytest.approx([0.03, 0.04])
    assert traces[0]["end_m"] == pytest.approx([0.05, 0.038])
    assert traces[0]["width_m"] == pytest.approx(0.5e-3)
    # VRM 源。
    assert out["vrm_series_r_ohm"] == pytest.approx(0.5)
    assert out["vrm_series_l_h"] == pytest.approx(2.2e-9)


def test_normalize_reads_port_diameter_from_port_block():
    """端口区级给的直径也要被认出。"""
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params(_model_native_params())

    assert out["port_via_diameter_m"] == pytest.approx(0.6e-3)
    assert out["port_pad_diameter_m"] == pytest.approx(1.2e-3)
    assert out["port_antipad_diameter_m"] == pytest.approx(1.6e-3)


# ---------- 校验判据：合法基线（无电容支路）必须能过 ----------

def test_input_model_accepts_legitimate_baseline_without_caps():
    """去耦前基线（只有 VRM 出口电感、没有电容支路）是合法模型。

    MODEL-02 规定去耦前模型就是「移除 10uF 电容阵列」。把它判成输入
    不可信，会让合法的基线扫描永远跑不过 —— 而基线正是去耦前后对比
    的那列数据。
    """
    from toolpacks.spice_pd import simulate, validate

    stackup = simulate.Stackup(layers=[
        simulate.Layer(name="D1", thickness_m=2e-4, eps_r=4.5),
        simulate.Layer(name="D2", thickness_m=2e-4, eps_r=4.5),
    ])
    network = simulate.DecouplingNetwork(caps=[], loop_inductance_h=200e-9)
    load = simulate.LoadModel(current_a=10.0)

    baseline = validate.judge_input_model(stackup, network, load, 0.1, 0.08,
                                          0.005, expect_decoupling=False)
    assert baseline["status"] == "passed", baseline.get("reasons")

    # 去耦模型缺支路时仍然要判失败 —— 判据没有被放宽成永远成立。
    decoupled = validate.judge_input_model(stackup, network, load, 0.1, 0.08,
                                           0.005, expect_decoupling=True)
    assert decoupled["status"] == "failed"


def test_baseline_model_passes_all_criteria_end_to_end():
    """去耦前基线模型跑完整条工具链，判据必须全过。

    这条防的是「支路相关判据在基线上必然失败」：去掉全部去耦后的
    峰值就是它自己，改善幅度恒为 0，判据若不加条件就会把基线打死。
    """
    from toolpacks.spice_pd import main as spd_main

    params = _model_native_params()
    params["decoupling"] = [
        {"type": "inductor", "value": 1e-07, "quantity": 2,
         "location": "VRM出口"},
    ]

    code, results = spd_main.run(params, "var/tmp/test_baseline", 20250308)

    assert code == 0
    assert all(r["status"] == "passed" for r in results), \
        [(r["criterion"], r.get("reasons")) for r in results
         if r["status"] != "passed"]


# ---------- 多工艺角 EDA（tool_eda_flow） ----------

EDA_PARAMS = {
    "pdk_id": "open_pdks_demo",
    "pdk_version": "1.0-2026.03",
    "design": {
        "module_name": "core_top",
        "n_stages": 16,
        "logic_depth": 6,
        "n_flops": 64,
        "n_paths": 12,
        "fanout": 8,
        "clock_period_ns": 8.0,
        "input_ports": 16,
        "output_ports": 16,
    },
    "corners": [
        {"name": "ss_0p72v_125c", "delay_scale": 1.35, "area_scale": 1.08,
         "power_scale": 1.22, "voltage_v": 0.72},
        {"name": "tt_0p90v_25c", "delay_scale": 1.0, "area_scale": 1.0,
         "power_scale": 1.0, "voltage_v": 0.9},
        {"name": "ff_0p98v_m125c", "delay_scale": 0.78, "area_scale": 0.94,
         "power_scale": 1.45, "voltage_v": 0.98},
    ],
    "strategies": ["area", "balanced", "speed"],
    "seed": 20260101,
}

EDA_CRITERIA = {
    "synthesis_pnr_consistency",
    "violation_count_matches_report",
    "power_report_consistency",
    "pareto_frontier_nondominated",
    "critical_path_identified",
    "pdk_version_bound_to_result",
    "bitwise_identical_reproduction",
}


@pytest.fixture(scope="module")
def eda_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("eda"))
    code, results = _run_pack("toolpacks.eda_flow", EDA_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_eda_real_run_outputs(eda_run):
    _assert_outputs(eda_run["dir"], [
        "pareto_frontier.csv", "corner_results.csv", "path_timing.csv",
        "timing_report.txt", "power_report.txt", "rtl_out.v",
        "constraints.sdc", "pareto_frontier.png", "corner_report.png",
        "report.docx", "config.json", "validation.json",
    ])
    assert eda_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in eda_run["results"])


def test_eda_validation_shape(eda_run):
    _assert_validation_shape(eda_run["results"], 7)
    assert {r["criterion"] for r in eda_run["results"]} == EDA_CRITERIA


def test_eda_pareto_frontier_nondominated(eda_run):
    entry = [r for r in eda_run["results"]
             if r["criterion"] == "pareto_frontier_nondominated"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["n_front"] > 0


def test_eda_timing_report_violation_count_matches(eda_run):
    """报告文本里解析出的违例数必须与表格一致。"""
    entry = [r for r in eda_run["results"]
             if r["criterion"] == "violation_count_matches_report"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["reported_violations"] == \
        entry["actual"]["text_violations"]


def test_eda_pdk_version_bound_to_result(eda_run):
    """PDK 版本必须与结果绑定 —— 版本换了结论就不可比。"""
    entry = [r for r in eda_run["results"]
             if r["criterion"] == "pdk_version_bound_to_result"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["pdk_id"] == "open_pdks_demo"
    assert entry["actual"]["pdk_version"] == "1.0-2026.03"


def test_eda_same_seed_same_output(tmp_path):
    a = os.path.join(str(tmp_path), "a")
    b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.eda_flow", EDA_PARAMS, a)
    _run_pack("toolpacks.eda_flow", EDA_PARAMS, b)
    for name in ("pareto_frontier.csv", "corner_results.csv",
                 "config.json", "validation.json"):
        assert _digest(os.path.join(a, name)) == _digest(os.path.join(b, name))


def test_eda_rejects_empty_pdk_id():
    from toolpacks.eda_flow import simulate

    with pytest.raises(ValueError):
        simulate.validate_pdk("", "1.0")


def test_eda_rejects_missing_pdk_version():
    from toolpacks.eda_flow import simulate

    with pytest.raises(ValueError):
        simulate.validate_pdk("open_pdks_demo", "")


def test_eda_rejects_empty_corners():
    from toolpacks.eda_flow import simulate

    with pytest.raises(ValueError):
        simulate.validate_corners([])


def test_eda_rejects_duplicate_corner_name():
    from toolpacks.eda_flow import simulate

    corners = json.loads(json.dumps(EDA_PARAMS["corners"]))
    corners[2]["name"] = corners[0]["name"]
    with pytest.raises(ValueError):
        simulate.validate_corners(corners)


def test_eda_rejects_unregistered_strategy():
    from toolpacks.eda_flow import simulate

    with pytest.raises(ValueError):
        simulate.validate_strategy("not_registered")


def test_eda_rejects_nonpositive_clock_period():
    from toolpacks.eda_flow import simulate

    design = json.loads(json.dumps(EDA_PARAMS["design"]))
    design["clock_period_ns"] = 0.0
    with pytest.raises(ValueError):
        simulate.validate_design(design)


# ---------- 数值求解（tool_fem_solver） ----------

FEM_PARAMS = {
    "problem": {
        "name": "heat_1d_diffusion",
        "length_m": 1.0,
        "diffusivity": 0.01,
        "final_time_s": 0.5,
        "n_time_steps": 2000,
        "observation_x": 0.25,
        "mode": 2,
    },
    "mesh_family": [64, 128, 256],
    "time_step_family": [100, 200, 400],
    "scheme": "fourth_order",
    "solver": "theta_crank_nicolson",
    "seed": 20260101,
}

FEM_CRITERIA = {
    "observed_order_matches_theory",
    "mesh_refinement_change_below_threshold",
    "analytic_solution_agreement",
    "richardson_extrapolation_effective",
    "time_step_independence",
    "stability_interval_confirmed",
    "cross_path_agreement",
    "bitwise_identical_reproduction",
}


@pytest.fixture(scope="module")
def fem_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("fem"))
    code, results = _run_pack("toolpacks.fem_solver", FEM_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_fem_real_run_outputs(fem_run):
    _assert_outputs(fem_run["dir"], [
        "convergence.csv", "mesh_scan.csv", "field.csv", "solver_src.py",
        "field.png", "convergence.png", "report.docx", "config.json",
        "validation.json",
    ])
    assert fem_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in fem_run["results"])


def test_fem_validation_shape(fem_run):
    _assert_validation_shape(fem_run["results"], 8)
    assert {r["criterion"] for r in fem_run["results"]} == FEM_CRITERIA


def test_fem_observed_order_matches_theory(fem_run):
    """实测收敛阶必须与格式的理论阶一致。"""
    entry = [r for r in fem_run["results"]
             if r["criterion"] == "observed_order_matches_theory"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["observed_order"] >= \
        entry["actual"]["theoretical_order"] - 0.5


def test_fem_analytic_solution_agreement(fem_run):
    """与解析解的偏差必须在阈值内。"""
    entry = [r for r in fem_run["results"]
             if r["criterion"] == "analytic_solution_agreement"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["max_field_error"] <= \
        entry["actual"]["threshold"]


def test_fem_solver_source_is_runnable_python(fem_run):
    """交付的求解器源码得是能独立跑的 Python。"""
    path = os.path.join(fem_run["dir"], "solver_src.py")
    with open(path, encoding="utf-8") as fh:
        source = fh.read()
    compile(source, "solver_src.py", "exec")
    assert "def " in source


def test_fem_same_seed_same_output(tmp_path):
    a = os.path.join(str(tmp_path), "a")
    b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.fem_solver", FEM_PARAMS, a)
    _run_pack("toolpacks.fem_solver", FEM_PARAMS, b)
    for name in ("convergence.csv", "field.csv", "config.json",
                 "validation.json"):
        assert _digest(os.path.join(a, name)) == _digest(os.path.join(b, name))


def test_fem_rejects_non_object_problem():
    from toolpacks.fem_solver import simulate

    with pytest.raises(ValueError):
        simulate.validate_problem("not_an_object")


def test_fem_rejects_odd_mode():
    from toolpacks.fem_solver import simulate

    bad = json.loads(json.dumps(FEM_PARAMS["problem"]))
    bad["mode"] = 3
    with pytest.raises(ValueError):
        simulate.validate_problem(bad)


def test_fem_rejects_observation_outside_domain():
    from toolpacks.fem_solver import simulate

    bad = json.loads(json.dumps(FEM_PARAMS["problem"]))
    bad["observation_x"] = 5.0
    with pytest.raises(ValueError):
        simulate.validate_problem(bad)


def test_fem_rejects_unordered_mesh_family():
    from toolpacks.fem_solver import simulate

    with pytest.raises(ValueError):
        simulate.validate_mesh_family([256, 64, 128])


def test_fem_rejects_duplicate_mesh_family():
    from toolpacks.fem_solver import simulate

    with pytest.raises(ValueError):
        simulate.validate_mesh_family([64, 64, 128])


def test_fem_rejects_unregistered_scheme():
    from toolpacks.fem_solver import simulate

    with pytest.raises(ValueError):
        simulate.validate_scheme("not_registered")


def test_fem_rejects_unregistered_solver():
    from toolpacks.fem_solver import simulate

    with pytest.raises(ValueError):
        simulate.validate_solver("not_registered")


# ---------- 性质预测与适用域（tool_mol_property） ----------

MOL_PARAMS = {
    "property": "logp",
    "seeds": [20260101, 20260102, 20260103, 20260104, 20260105],
    "tau": 0.60,
    "bin_edges": [0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.001],
    "n_folds": 5,
    "cluster_threshold": 0.85,
    "seed": 20260101,
}

MOL_CRITERIA = {
    "binned_error_trend_monotonic",
    "domain_error_separation_significant",
    "model_weight_hash_bound_to_config",
    "model_weight_hash_seed_independent",
    "prediction_error_meaningful",
    "bitwise_identical_reproduction",
}


@pytest.fixture(scope="module")
def mol_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("mol"))
    code, results = _run_pack("toolpacks.mol_property", MOL_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_mol_real_run_outputs(mol_run):
    _assert_outputs(mol_run["dir"], [
        "error_by_bin.csv", "applicability.csv", "predictions.csv",
        "domain_plot.png", "trend_plot.png", "report.docx",
        "data_and_config.json", "config.json", "validation.json",
    ])
    assert mol_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in mol_run["results"])


def test_mol_validation_shape(mol_run):
    _assert_validation_shape(mol_run["results"], 6)
    assert {r["criterion"] for r in mol_run["results"]} == MOL_CRITERIA


def test_mol_domain_error_separation(mol_run):
    """适用域内的误差必须显著低于域外。"""
    entry = [r for r in mol_run["results"]
             if r["criterion"] == "domain_error_separation_significant"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["in_domain_error"] < \
        entry["actual"]["out_domain_error"]
    assert entry["actual"]["significant"] is True


def test_mol_model_weight_hash_bound_to_config(mol_run):
    """模型权重摘要与配置绑定：配置变了摘要必须变。"""
    entry = [r for r in mol_run["results"]
             if r["criterion"] == "model_weight_hash_bound_to_config"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["recorded_hash"] == entry["actual"]["weight_hash"]
    assert entry["actual"]["mutated_digest_prefix"] != \
        entry["actual"]["config_digest_prefix"]


def test_mol_same_seed_same_output(tmp_path):
    a = os.path.join(str(tmp_path), "a")
    b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.mol_property", MOL_PARAMS, a)
    _run_pack("toolpacks.mol_property", MOL_PARAMS, b)
    for name in ("error_by_bin.csv", "predictions.csv", "config.json",
                 "validation.json"):
        assert _digest(os.path.join(a, name)) == _digest(os.path.join(b, name))


def test_mol_rejects_too_few_seeds(tmp_path):
    """登记册要求不少于 3 个随机种子。"""
    with pytest.raises(ValueError):
        _run_pack("toolpacks.mol_property",
                  dict(MOL_PARAMS, seeds=[20260101, 20260102]),
                  os.path.join(str(tmp_path), "bad"))


def test_mol_rejects_tau_below_floor(tmp_path):
    from toolpacks.mol_property import simulate

    with pytest.raises(ValueError):
        _run_pack("toolpacks.mol_property",
                  dict(MOL_PARAMS, tau=0.0),
                  os.path.join(str(tmp_path), "bad2"))


def test_mol_rejects_unregistered_property():
    from toolpacks.mol_property import simulate

    with pytest.raises(ValueError):
        simulate.validate_dataset({"property": "not_registered",
                                   "molecules": []})


def test_mol_rejects_derived_property(tmp_path):
    """由结构直接导出的性质不走回归模型，必须明确拒绝。

    性质是数据集的属性，走 dataset 传参；顶层的 property 参数不生效。
    """
    with pytest.raises(ValueError):
        _run_pack("toolpacks.mol_property",
                  dict(MOL_PARAMS, dataset={
                      "property": "tpsa",
                      "molecules": [{"smiles": "CCO", "value": 1.0}] * 12,
                  }),
                  os.path.join(str(tmp_path), "bad"))


# ---------- 骨架跃迁（tool_scaffold_split） ----------

SCAFFOLD_PARAMS = {
    "seeds": [20260101, 20260102, 20260103, 20260104, 20260105],
    "n_folds": 5,
    "tau": 0.55,
    "bin_edges": [0.30, 0.45, 0.55, 0.65, 0.75, 0.85, 1.001],
    "n_anchors": 5,
    "min_similarity": 0.45,
    "min_activity": 0.0,
    "seed": 20260101,
}

SCAFFOLD_CRITERIA = {
    "scaffold_holdout_no_leakage",
    "candidates_filtered_by_structure_rules",
    "conclusion_distinguishes_prediction_from_validation",
    "scaffold_grouping_consistent",
    "extrapolation_error_exceeds_in_domain",
    "dataset_version_hash_bound_to_config",
    "structure_ruleset_version_bound_to_config",
    "bitwise_identical_reproduction",
}


@pytest.fixture(scope="module")
def scaffold_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("scaffold"))
    code, results = _run_pack("toolpacks.scaffold_split", SCAFFOLD_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_scaffold_real_run_outputs(scaffold_run):
    _assert_outputs(scaffold_run["dir"], [
        "scaffold_cv.csv", "transition_candidates.csv", "applicability.csv",
        "domain_plot.png", "report.docx", "config.json", "validation.json",
    ])
    assert scaffold_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in scaffold_run["results"])


def test_scaffold_validation_shape(scaffold_run):
    _assert_validation_shape(scaffold_run["results"], 8)
    assert {r["criterion"] for r in scaffold_run["results"]} == SCAFFOLD_CRITERIA


def test_scaffold_holdout_no_leakage(scaffold_run):
    """骨架留出折内不得出现同骨架的样本。"""
    entry = [r for r in scaffold_run["results"]
             if r["criterion"] == "scaffold_holdout_no_leakage"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["max_leakage"] == 0


def test_scaffold_extrapolation_error_higher(scaffold_run):
    """域外误差必须高于域内 —— 否则适用域没有意义。"""
    entry = [r for r in scaffold_run["results"]
             if r["criterion"] == "extrapolation_error_exceeds_in_domain"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["out_domain_error"] > \
        entry["actual"]["in_domain_error"]


def test_scaffold_conclusion_not_overclaimed(scaffold_run):
    """结论类型必须区分「预测」与「已验证」，不得混着说。"""
    entry = [r for r in scaffold_run["results"]
             if r["criterion"] ==
             "conclusion_distinguishes_prediction_from_validation"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["overclaimed"] == []
    assert entry["actual"]["invalid"] == []
    assert entry["actual"]["missing"] == []


def test_scaffold_same_seed_same_output(tmp_path):
    a = os.path.join(str(tmp_path), "a")
    b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.scaffold_split", SCAFFOLD_PARAMS, a)
    _run_pack("toolpacks.scaffold_split", SCAFFOLD_PARAMS, b)
    for name in ("scaffold_cv.csv", "transition_candidates.csv",
                 "config.json", "validation.json"):
        assert _digest(os.path.join(a, name)) == _digest(os.path.join(b, name))


def test_scaffold_rejects_too_few_seeds(tmp_path):
    with pytest.raises(ValueError):
        _run_pack("toolpacks.scaffold_split",
                  dict(SCAFFOLD_PARAMS, seeds=[1, 2]),
                  os.path.join(str(tmp_path), "bad"))


def test_scaffold_rejects_too_few_folds(tmp_path):
    with pytest.raises(ValueError):
        _run_pack("toolpacks.scaffold_split",
                  dict(SCAFFOLD_PARAMS, n_folds=1),
                  os.path.join(str(tmp_path), "bad2"))


def test_scaffold_rejects_nonmonotonic_bin_edges(tmp_path):
    with pytest.raises(ValueError):
        _run_pack("toolpacks.scaffold_split",
                  dict(SCAFFOLD_PARAMS, bin_edges=[0.3, 0.9, 0.5, 1.001]),
                  os.path.join(str(tmp_path), "bad3"))


def test_scaffold_rejects_zero_anchors(tmp_path):
    with pytest.raises(ValueError):
        _run_pack("toolpacks.scaffold_split",
                  dict(SCAFFOLD_PARAMS, n_anchors=0),
                  os.path.join(str(tmp_path), "bad4"))


# ---------- 证据分层（tool_evidence_tier） ----------

EVIDENCE_PARAMS = {
    "kappa_threshold": 0.60,
    "annotator_a": "annotator_A",
    "annotator_b": "annotator_B",
    "seed": 20260101,
}

EVIDENCE_CRITERIA = {
    "dual_annotation_kappa_meets_threshold",
    "annotation_direction_kappa_reported",
    "tier_assignment_rules_reviewable",
    "conflict_direction_traceable_to_literature",
    "conflict_rates_well_defined",
    "tier_statistics_cover_all_documents",
    "weakest_evidence_links_identified",
    "corpus_version_hash_bound_to_config",
    "tier_ruleset_version_bound_to_config",
    "bitwise_identical_reproduction",
}


@pytest.fixture(scope="module")
def evidence_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("evidence"))
    code, results = _run_pack("toolpacks.evidence_tier", EVIDENCE_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_evidence_real_run_outputs(evidence_run):
    _assert_outputs(evidence_run["dir"], [
        "tier_stats.csv", "conflicts.csv", "annotations.csv", "kappa.csv",
        "guideline.docx", "report.docx", "config.json", "validation.json",
    ])
    assert evidence_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in evidence_run["results"])


def test_evidence_validation_shape(evidence_run):
    _assert_validation_shape(evidence_run["results"], 10)
    assert {r["criterion"] for r in evidence_run["results"]} == EVIDENCE_CRITERIA


def test_evidence_dual_annotation_kappa(evidence_run):
    """双人标注一致性必须达到登记阈值。"""
    entry = [r for r in evidence_run["results"]
             if r["criterion"] == "dual_annotation_kappa_meets_threshold"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["tier_agreement"] >= entry["actual"]["threshold"]


def test_evidence_tier_statistics_cover_all_documents(evidence_run):
    """分层统计必须覆盖全部文献，不能漏算。"""
    entry = [r for r in evidence_run["results"]
             if r["criterion"] == "tier_statistics_cover_all_documents"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["unassigned"] == []
    assert entry["actual"]["counted"] == entry["actual"]["n_documents"]


def test_evidence_conflicts_traceable(evidence_run):
    """冲突必须有明确方向与文献依据。"""
    entry = [r for r in evidence_run["results"]
             if r["criterion"] ==
             "conflict_direction_traceable_to_literature"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["unknown_refs"] == []
    assert entry["actual"]["empty_sides"] == []
    assert entry["actual"]["bad_direction"] == []
    assert entry["actual"]["no_description"] == []


def test_evidence_same_seed_same_output(tmp_path):
    a = os.path.join(str(tmp_path), "a")
    b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.evidence_tier", EVIDENCE_PARAMS, a)
    _run_pack("toolpacks.evidence_tier", EVIDENCE_PARAMS, b)
    for name in ("tier_stats.csv", "conflicts.csv", "annotations.csv",
                 "config.json", "validation.json"):
        assert _digest(os.path.join(a, name)) == _digest(os.path.join(b, name))


def test_evidence_rejects_same_annotator(tmp_path):
    """两名标注者身份必须不同，否则不是双人独立标注。"""
    with pytest.raises(ValueError):
        _run_pack("toolpacks.evidence_tier",
                  dict(EVIDENCE_PARAMS, annotator_a="same",
                       annotator_b="same"),
                  os.path.join(str(tmp_path), "bad"))


def test_evidence_rejects_out_of_range_kappa_threshold(tmp_path):
    with pytest.raises(ValueError):
        _run_pack("toolpacks.evidence_tier",
                  dict(EVIDENCE_PARAMS, kappa_threshold=1.5),
                  os.path.join(str(tmp_path), "bad2"))


def test_evidence_rejects_unregistered_design():
    from toolpacks.evidence_tier import simulate

    with pytest.raises(ValueError):
        simulate.validate_corpus({"literatures": [
            {"ref_id": "L1", "design": "not_registered",
             "direction": "supports", "score": 5},
        ]})


def test_evidence_rejects_duplicate_ref_id():
    from toolpacks.evidence_tier import simulate

    with pytest.raises(ValueError):
        simulate.validate_corpus({"literatures": [
            {"ref_id": "L1", "design": "rct", "direction": "supports",
             "score": 5},
            {"ref_id": "L1", "design": "rct", "direction": "supports",
             "score": 5},
        ]})


# ---------- 登记一致性 ----------

MUJOCO_PARAMS = {
    "model_ref": "double_pendulum",
    "n_steps": 2000,
    "timestep": 0.002,
    "init_state": {"qpos": [0.3, 0.3], "qvel": [0.0, 0.0]},
}

TAICHI_PARAMS = {
    "problem": "advection_diffusion",
    "grid_points": 128,
    "n_steps": 512,
    "diffusivity": 0.005,
    "velocity": 1.0,
}

PYMUNK_PARAMS = {
    "drop_height_m": 3.0,
    "ball_mass_kg": 1.0,
    "restitution": 0.85,
    "gravity": 9.81,
    "n_steps": 2400,
}

PACK_PARAMS = {
    "tool_spice_pd": SPICE_PARAMS,
    "tool_eda_flow": EDA_PARAMS,
    "tool_fem_solver": FEM_PARAMS,
    "tool_mol_property": MOL_PARAMS,
    "tool_scaffold_split": SCAFFOLD_PARAMS,
    "tool_evidence_tier": EVIDENCE_PARAMS,
    "tool_mujoco_rigidbody": MUJOCO_PARAMS,
    "tool_taichi_numerics": TAICHI_PARAMS,
    "tool_pymunk_rigidbody2d": PYMUNK_PARAMS,
}


@pytest.mark.parametrize("tool_id,pack", DISCIPLINE_PACKS)
def test_manifest_outputs_match_actual_products(tool_id, pack, tmp_path):
    """manifest 登记的产物必须全部真实产出，且实际产物不得超出登记。"""
    from toolpacks.registry import load_toolpacks

    manifest = load_toolpacks()[tool_id]
    declared = set(manifest.outputs)

    params = PACK_PARAMS[tool_id]
    out = os.path.join(str(tmp_path), "out")
    code, _results = _run_pack("toolpacks." + pack, params, out)
    assert code == 0

    produced = set(os.listdir(out))
    missing = declared - produced
    assert not missing, "登记了但没产出: %s" % sorted(missing)
    extra = produced - declared
    assert not extra, "产出了但没登记: %s" % sorted(extra)


@pytest.mark.parametrize("tool_id,pack", DISCIPLINE_PACKS)
def test_manifest_artifact_outputs_are_registered(tool_id, pack):
    """artifact_outputs 每一条都要在 outputs 清单里登记。"""
    from toolpacks.registry import load_toolpacks

    manifest = load_toolpacks()[tool_id]
    declared = set(manifest.outputs)
    for item in manifest.artifact_outputs:
        assert item["file"] in declared, \
            "%s 的产物登记 %s 不在产物清单里" % (tool_id, item["file"])
        assert item.get("media_type"), "%s 缺 media_type" % item["file"]
        assert item.get("role"), "%s 缺 role" % item["file"]


# ---------- 叠层缺层定义与批次坐标 ----------

def test_normalize_stackup_falls_back_to_default_layers():
    """叠层缺层定义时回落到内建缺省叠层。

    模型常只给叠层里的一部分（板尺寸、过孔、端口），把层定义整个漏掉。
    那种情况下直接报错等于让任务因为「少写一层」而永久失败。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params({
        "stackup": {"board_size_m": [0.1, 0.08]},
    })

    layers = out["stackup"]["layers"]
    assert len(layers) == 2, "缺省叠层应有两层介质"
    assert out["copper_thickness_um"] == pytest.approx(105.0)
    assert out["media_total_thickness_m"] == pytest.approx(0.0004)
    # 介质层的损耗角不能丢 —— 丢了导体损耗就没了。
    for layer in layers:
        assert layer["tan_d"] == pytest.approx(0.02)


def test_normalize_stackup_layers_take_precedence_over_default():
    """给了层定义就用给的，不回落。"""
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params({
        "stackup": {"layers": [
            {"name": "D1", "type": "fr4", "thickness_mm": 0.3,
             "er": 4.2, "tan_d": 0.01},
        ]},
    })

    layers = out["stackup"]["layers"]
    assert len(layers) == 1
    assert layers[0]["thickness_m"] == pytest.approx(0.0003)
    assert layers[0]["eps_r"] == pytest.approx(4.2)
    assert layers[0]["tan_d"] == pytest.approx(0.01)


def test_normalize_cap_batch_coordinates_are_assigned_per_cap():
    """批次坐标数组一颗一坐标。

    模型把 8 颗 10uF 写成 `coordinates_mm: [[x, y], ...]` 加
    `quantity: 8`。坐标不落到各支路上，位置信息就整个丢了。
    """
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params({
        "decoupling": [{
            "type": "capacitor", "value": 1e-05, "esr_ohm": 0.02,
            "esl_h": 5e-10, "quantity": 3,
            "coordinates_mm": [[47, 38], [53, 38], [47, 42]],
        }],
    })

    caps = out["decoupling"]["caps"]
    assert len(caps) == 3
    assert caps[0]["xy_m"] == pytest.approx([0.047, 0.038])
    assert caps[1]["xy_m"] == pytest.approx([0.053, 0.038])
    assert caps[2]["xy_m"] == pytest.approx([0.047, 0.042])


def test_normalize_cap_single_coordinate_shared_by_batch():
    """只给一个坐标时整批共用那个位置。"""
    from toolpacks.spice_pd import normalize

    out = normalize.normalize_params({
        "decoupling": [{
            "type": "capacitor", "value": 1e-05, "quantity": 2,
            "coordinate_mm": [47, 38],
        }],
    })

    caps = out["decoupling"]["caps"]
    assert len(caps) == 2
    for cap in caps:
        assert cap["xy_m"] == pytest.approx([0.047, 0.038])
