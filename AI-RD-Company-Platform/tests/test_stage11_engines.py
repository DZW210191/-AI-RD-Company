# -*- coding: utf-8 -*-
"""阶段11：三个开源数值引擎工具包的端到端校验。

覆盖 B 部分（接 MuJoCo / Taichi / Pymunk 三个引擎）与 A 部分
（DOCX 嵌图与平台工具写实缺口）：

- 参数校验：未登记参数必须被拒绝，不得静默通过
- 真实运行：产出登记清单里的全部产物，退出码 0
- 校验结果：每条判据带 criterion/level/actual.p_hat，阶段 7 的
  独立复核链路才能抽到测量并比对
- 复现性：同种子两次运行的 CSV/JSON 逐字节一致
- 引擎缺失时优雅降级：importorskip 跳过而不是让全量回归变红
"""
from __future__ import annotations

import hashlib
import json
import os

import pytest

ENGINE_TOOL_IDS = [
    "tool_mujoco_rigidbody",
    "tool_taichi_numerics",
    "tool_pymunk_rigidbody2d",
]

ENGINE_PACKS = {
    "tool_mujoco_rigidbody": "mujoco_rigidbody",
    "tool_taichi_numerics": "taichi_numerics",
    "tool_pymunk_rigidbody2d": "pymunk_rigidbody2d",
}

ENGINE_MODULE = {
    "tool_mujoco_rigidbody": "mujoco",
    "tool_taichi_numerics": "taichi",
    "tool_pymunk_rigidbody2d": "pymunk",
}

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
    "tool_mujoco_rigidbody": MUJOCO_PARAMS,
    "tool_taichi_numerics": TAICHI_PARAMS,
    "tool_pymunk_rigidbody2d": PYMUNK_PARAMS,
}


# ---------- 助手 ----------

def _require_engine(tool_id: str) -> None:
    """引擎未安装就跳过该用例，而不是让回归整体变红。"""
    pytest.importorskip(ENGINE_MODULE[tool_id],
                        reason="引擎 %s 未安装，跳过 %s 的用例"
                               % (ENGINE_MODULE[tool_id], tool_id))


def _run_pack(tool_id: str, params: dict, out_dir: str,
              seed: int = 20260101) -> tuple[int, list[dict]]:
    """进程内跑一次工具包。

    不用 subprocess 抓 stdout：Windows 下中文输出是 GBK，
    进程内调用才能按 UTF-8 读产物。
    """
    import importlib

    mod = importlib.import_module("toolpacks." + ENGINE_PACKS[tool_id] + ".main")
    return mod.run(dict(params), out_dir, seed)


def _digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def _assert_outputs(out_dir: str, names: list[str]) -> None:
    for name in names:
        path = os.path.join(out_dir, name)
        assert os.path.exists(path), "缺少产物: " + name
        assert os.path.getsize(path) > 0, "产物为空: " + name


def _assert_validation_shape(results: list[dict], min_count: int) -> None:
    assert len(results) >= min_count
    for r in results:
        assert r["criterion"], "判据缺 criterion"
        assert r["level"] in ("L1", "L2", "L3"), "判据层级非法: %s" % r["level"]
        assert r["status"] in ("passed", "failed")
        assert "tolerance_applied" in r
        # 阶段 7 只抽 actual.p_hat / actual.passed，缺了就比对落空
        assert "p_hat" in r["actual"] or "passed" in r["actual"], \
            "判据 %s 的 actual 没有可比字段" % r["criterion"]


# ---------- 参数校验 ----------

def test_mujoco_rejects_unregistered_model_ref():
    _require_engine("tool_mujoco_rigidbody")
    from toolpacks.mujoco_rigidbody.simulate import validate_model_ref

    with pytest.raises(ValueError):
        validate_model_ref("not_registered")


def test_mujoco_rejects_out_of_range_timestep():
    _require_engine("tool_mujoco_rigidbody")
    from toolpacks.mujoco_rigidbody.simulate import validate_timestep

    with pytest.raises(ValueError):
        validate_timestep(1.0)


def test_mujoco_rejects_init_state_wrong_dof_length():
    _require_engine("tool_mujoco_rigidbody")
    from toolpacks.mujoco_rigidbody.simulate import validate_init_state

    with pytest.raises(ValueError):
        validate_init_state({"qpos": [0.3, 0.3, 0.3]}, 2)


def test_taichi_rejects_unknown_problem():
    _require_engine("tool_taichi_numerics")
    from toolpacks.taichi_numerics.simulate import validate_problem

    with pytest.raises(ValueError):
        validate_problem("not_registered")


def test_taichi_rejects_out_of_range_grid_points():
    _require_engine("tool_taichi_numerics")
    from toolpacks.taichi_numerics.simulate import validate_grid_points

    with pytest.raises(ValueError):
        validate_grid_points(8)


def test_taichi_rejects_negative_diffusivity():
    _require_engine("tool_taichi_numerics")
    from toolpacks.taichi_numerics.simulate import validate_diffusivity

    with pytest.raises(ValueError):
        validate_diffusivity(-1.0)


def test_pymunk_rejects_out_of_range_restitution():
    _require_engine("tool_pymunk_rigidbody2d")
    from toolpacks.pymunk_rigidbody2d.simulate import validate_restitution

    with pytest.raises(ValueError):
        validate_restitution(1.5)


def test_pymunk_rejects_out_of_range_gravity():
    _require_engine("tool_pymunk_rigidbody2d")
    from toolpacks.pymunk_rigidbody2d.simulate import validate_gravity

    with pytest.raises(ValueError):
        validate_gravity(0.0)


# ---------- 真实运行 ----------

@pytest.fixture(scope="module")
def engine_runs(tmp_path_factory):
    """三个引擎各跑一次，产出与校验结果收在这里给各用例断言。"""
    runs = {}
    for tool_id in ENGINE_TOOL_IDS:
        _require_engine(tool_id)
        out = str(tmp_path_factory.mktemp(ENGINE_PACKS[tool_id]))
        code, results = _run_pack(tool_id, PACK_PARAMS[tool_id], out)
        runs[tool_id] = {"exit_code": code, "results": results, "dir": out}
    return runs


@pytest.mark.parametrize("tool_id", ENGINE_TOOL_IDS)
def test_engine_real_run_outputs(engine_runs, tool_id):
    """真实运行产出登记清单里的全部产物且校验全通过。"""
    from toolpacks.registry import load_toolpacks

    run = engine_runs[tool_id]
    manifest = load_toolpacks()[tool_id]
    _assert_outputs(run["dir"], list(manifest.outputs))
    assert run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in run["results"])


@pytest.mark.parametrize("tool_id", ENGINE_TOOL_IDS)
def test_engine_validation_shape(engine_runs, tool_id):
    """每条判据都带可比的 actual 字段，阶段 7 的复核链路才抽得到。"""
    _assert_validation_shape(engine_runs[tool_id]["results"], 3)


@pytest.mark.parametrize("tool_id", ENGINE_TOOL_IDS)
def test_engine_same_seed_same_output(engine_runs, tool_id, tmp_path):
    """同种子两次运行，CSV/JSON 产物逐字节一致（docx/PNG 不参与比对）。"""
    out_a = os.path.join(str(tmp_path), "a")
    out_b = os.path.join(str(tmp_path), "b")
    params = PACK_PARAMS[tool_id]
    _run_pack(tool_id, params, out_a)
    _run_pack(tool_id, params, out_b)

    for name in sorted(os.listdir(out_a)):
        if not name.endswith((".csv", ".json")):
            continue
        assert _digest(os.path.join(out_a, name)) == \
            _digest(os.path.join(out_b, name)), \
            "%s 的 %s 两次运行不一致" % (tool_id, name)


# ---------- 各引擎的判据口径 ----------

def test_mujoco_energy_conservation_judgement(engine_runs):
    """能量守恒判据必须通过（无外力时总能量漂移在登记容差内）。"""
    run = engine_runs["tool_mujoco_rigidbody"]
    entry = [r for r in run["results"]
             if r["criterion"] == "energy_conservation_within_tolerance"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["p_hat"] <= 1.0


def test_mujoco_final_state_converges(engine_runs):
    """阻尼单摆末态速度必须趋零。"""
    run = engine_runs["tool_mujoco_rigidbody"]
    entry = [r for r in run["results"]
             if r["criterion"] == "final_state_converges"][0]
    assert entry["status"] == "passed"


def test_mujoco_trajectory_reproducible(engine_runs):
    """双摆混沌：同种子两次运行必须逐位一致。"""
    run = engine_runs["tool_mujoco_rigidbody"]
    entry = [r for r in run["results"]
             if r["criterion"] == "trajectory_reproducible"][0]
    assert entry["status"] == "passed"


def test_taichi_observed_order(engine_runs):
    """观测收敛阶必须贴近理论二阶。"""
    run = engine_runs["tool_taichi_numerics"]
    entry = [r for r in run["results"]
             if r["criterion"] == "observed_order_matches_theory"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["p_hat"] > 0.0


def test_taichi_analytic_agreement(engine_runs):
    """数值解与解析解的一致度比率落在 [0,1]。"""
    run = engine_runs["tool_taichi_numerics"]
    entry = [r for r in run["results"]
             if r["criterion"] == "analytic_solution_agreement"][0]
    assert entry["status"] == "passed"
    assert 0.0 <= entry["actual"]["p_hat"] <= 1.0


def test_taichi_particle_stationarity(engine_runs):
    """粒子稳态位置方差实测与理论之比落在登记区间。"""
    run = engine_runs["tool_taichi_numerics"]
    entry = [r for r in run["results"]
             if r["criterion"] == "particle_stationarity"][0]
    assert entry["status"] == "passed"
    assert 0.9 <= entry["actual"]["p_hat"] <= 1.1


def test_pymunk_restitution_within_range(engine_runs):
    """等效恢复系数落在登记区间内。"""
    run = engine_runs["tool_pymunk_rigidbody2d"]
    entry = [r for r in run["results"]
             if r["criterion"] == "restitution_within_registered_range"][0]
    assert entry["status"] == "passed"
    assert 0.0 <= entry["actual"]["p_hat"] <= 1.0


def test_pymunk_no_energy_gain(engine_runs):
    """碰撞后动能不得超过碰撞前。"""
    run = engine_runs["tool_pymunk_rigidbody2d"]
    entry = [r for r in run["results"]
             if r["criterion"] == "no_energy_gain_on_bounce"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["p_hat"] <= 1.0


# ---------- 交付物形态 ----------

@pytest.mark.parametrize("tool_id", ENGINE_TOOL_IDS)
def test_engine_report_embeds_images(engine_runs, tool_id):
    """报告必须内嵌 PNG —— 图在包里躺着不叫报告（阶段 11 A-1 的核心）。"""
    import docx

    run = engine_runs[tool_id]
    doc = docx.Document(os.path.join(run["dir"], "report.docx"))
    assert len(doc.inline_shapes) >= 1, \
        "%s 的报告没有内嵌任何图片" % tool_id


def test_engine_report_has_cjk_font(engine_runs):
    """报告正文必须挂 eastAsia 字体，否则中文在 Word 里变方块。"""
    import docx
    from docx.oxml.ns import qn

    run = engine_runs["tool_mujoco_rigidbody"]
    doc = docx.Document(os.path.join(run["dir"], "report.docx"))
    fonts = doc.styles["Normal"].element.rPr.rFonts
    assert fonts.get(qn("w:eastAsia")), "Normal 样式没设 eastAsia 字体"


# ---------- 登记册一致性 ----------

@pytest.mark.parametrize("tool_id", ENGINE_TOOL_IDS)
def test_engine_registered_in_registry(tool_id):
    """三个引擎在登记册里均为 available、挂在 DS-07、有工具包。"""
    from packages.db.tool_specs import DISCIPLINE_SPECS
    from toolpacks.registry import load_toolpacks

    spec = [s for s in DISCIPLINE_SPECS if s["tool_id"] == tool_id]
    assert spec, "登记册缺少工具: " + tool_id
    assert spec[0]["availability"] == "available", "%s 未激活" % tool_id
    assert not (spec[0].get("gap_reason") or "").strip(), \
        "%s 已激活但仍带缺口说明" % tool_id
    assert spec[0]["discipline_code"] == "DS-07"
    assert tool_id in load_toolpacks(), "%s 没有工具包" % tool_id


def test_engine_param_defaults_registered():
    """分解器给三个引擎配了缺省参数，任务才有可执行输入。"""
    from packages.shared.decomposition import TOOL_PARAM_DEFAULTS

    for tool_id in ENGINE_TOOL_IDS:
        assert tool_id in TOOL_PARAM_DEFAULTS, "%s 缺缺省参数" % tool_id
        assert TOOL_PARAM_DEFAULTS[tool_id]


def test_engine_param_defaults_pass_registry_validation():
    """缺省参数按登记册的输入字段裁剪后必须通过参数校验。"""
    from packages.db.tool_specs import DISCIPLINE_SPECS
    from packages.shared.decomposition import TOOL_PARAM_DEFAULTS
    from packages.shared.tool_registry import validate_params

    for tool_id in ENGINE_TOOL_IDS:
        spec = [s for s in DISCIPLINE_SPECS if s["tool_id"] == tool_id][0]
        fields = {f["field"] for f in spec["input_schema"]["fields"]}
        params = {k: v for k, v in TOOL_PARAM_DEFAULTS[tool_id].items()
                  if k in fields}
        errors = validate_params(spec["input_schema"], params)
        assert not errors, "%s 的缺省参数过不了校验: %s" % (tool_id, errors)


def test_engine_schema_registers_seed():
    """登记册必须登记 seed —— 阶段 7 的独立复核链路要靠它派生复算种子。

    复核任务会被注入换过种子的输入副本，seed 不在登记字段里，
    复算就会被参数校验以「未登记的输入字段: seed」拒掉，
    复核链路静默断在那一步。
    """
    from packages.db.tool_specs import DISCIPLINE_SPECS

    for tool_id in ENGINE_TOOL_IDS:
        spec = [s for s in DISCIPLINE_SPECS if s["tool_id"] == tool_id][0]
        fields = {f["field"] for f in spec["input_schema"]["fields"]}
        assert "seed" in fields, "%s 的登记字段里没有 seed" % tool_id


def test_engine_review_chain_accepts_injected_seed():
    """复核任务注入换种子的输入后，参数校验必须放行。

    复核链路的做法是照抄产出任务的输入、只把种子换掉。种子换掉之后
    参数仍要过登记校验，否则复算被「未登记的输入字段」拒掉，
    复核链路静默断在那一步 —— 平台看不出哪里出了问题。
    """
    from packages.db.tool_specs import DISCIPLINE_SPECS
    from packages.shared.decomposition import TOOL_PARAM_DEFAULTS
    from packages.shared.tool_registry import validate_params

    for tool_id in ENGINE_TOOL_IDS:
        spec = [s for s in DISCIPLINE_SPECS if s["tool_id"] == tool_id][0]
        fields = {f["field"] for f in spec["input_schema"]["fields"]}
        params = {k: v for k, v in TOOL_PARAM_DEFAULTS[tool_id].items()
                  if k in fields}
        params["seed"] = 20268020
        errors = validate_params(spec["input_schema"], params)
        assert not errors, "%s 的复核输入过不了校验: %s" % (tool_id, errors)


def test_engine_tool_params_defaults_match_registration():
    """缺省参数只填登记册里的字段，不夹带。"""
    from packages.db.tool_specs import DISCIPLINE_SPECS
    from packages.shared.decomposition import TOOL_PARAM_DEFAULTS

    for tool_id in ENGINE_TOOL_IDS:
        spec = [s for s in DISCIPLINE_SPECS if s["tool_id"] == tool_id][0]
        fields = {f["field"] for f in spec["input_schema"]["fields"]}
        extra = set(TOOL_PARAM_DEFAULTS[tool_id]) - fields
        assert not extra, "%s 的缺省参数夹带了未登记字段: %s" % (tool_id, extra)


def test_platform_tools_have_concrete_gap_reason(client):
    """7 个平台工具是空壳，登记册必须写实说明缺口，不得宣称无缺口。"""
    from tests.conftest import PM, as_

    resp = client.get("/api/v1/tools", headers=as_(PM))
    items = resp.json()["items"]
    platform = [i for i in items if i.get("layer") == "platform"]
    assert len(platform) == 7, "平台工具数不对: %d" % len(platform)
    for item in platform:
        reason = (item.get("gap_reason") or "").strip()
        assert reason, "%s 没有缺口说明" % item["tool_id"]
        for placeholder in ("待补充", "TODO", "tbd", "暂无", "未知"):
            assert placeholder not in reason.lower(), \
                "%s 的缺口说明是占位语" % item["tool_id"]
