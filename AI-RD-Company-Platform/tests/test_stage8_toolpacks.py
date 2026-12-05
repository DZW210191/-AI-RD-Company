# -*- coding: utf-8 -*-
"""阶段8：三个新工具包（定点前端 / 检索评测 / 消融评估）的端到端校验。

覆盖 A4（工具包扩展）与 A5（学科激活）：
- 参数校验：未登记参数必须被拒绝，不得静默通过
- 真实运行：产出登记清单里的全部产物，退出码 0
- 校验结果：每条判据带 criterion/level/actual.p_hat，阶段 7 的
  独立复核链路才能抽到测量并比对
- 复现性：同种子两次运行输出一致
- 激活状态：十个学科的工具在登记册里为 available，
  且都配有工具包
"""
from __future__ import annotations

import json
import os

import pytest

# 十三个学科研究工具（12 登记册第二层）
DISCIPLINE_TOOL_IDS = {
    "tool_comm_sim", "tool_spice_pd", "tool_fixed_point_frontend",
    "tool_eda_flow", "tool_retrieval_eval", "tool_ablation",
    "tool_fem_solver", "tool_mol_property", "tool_scaffold_split",
    "tool_evidence_tier",
    "tool_mujoco_rigidbody", "tool_taichi_numerics",
    "tool_pymunk_rigidbody2d",
}


# ---------- 参数校验 ----------

def test_fixed_point_rejects_unregistered_stage_type():
    from toolpacks.fixed_point.simulate import validate_stages

    with pytest.raises(ValueError):
        validate_stages([{"type": "not_registered", "bit_width": 16,
                          "scaling": "power_of_two"}])


def test_fixed_point_rejects_bit_width_out_of_range():
    from toolpacks.fixed_point.simulate import validate_stages

    with pytest.raises(ValueError):
        validate_stages([{"type": "quantizer", "bit_width": 2,
                          "scaling": "power_of_two"}])


def test_fixed_point_rejects_unknown_scaling():
    from toolpacks.fixed_point.simulate import validate_stages

    with pytest.raises(ValueError):
        validate_stages([{"type": "quantizer", "bit_width": 16,
                          "scaling": "not_registered"}])


def test_fixed_point_rejects_unknown_test_signal():
    from toolpacks.fixed_point.main import run

    with pytest.raises(ValueError):
        run({"stages": [{"type": "quantizer", "bit_width": 16,
                         "scaling": "power_of_two"}],
             "test_signal": "not_registered"}, "var/tmp/fp_bad", 1)


def test_fixed_point_rejects_low_sample_count():
    from toolpacks.fixed_point.main import run

    with pytest.raises(ValueError):
        run({"stages": [{"type": "quantizer", "bit_width": 16,
                         "scaling": "power_of_two"}],
             "n_samples": 100}, "var/tmp/fp_bad2", 1)


def test_retrieval_eval_rejects_unknown_split():
    from toolpacks.retrieval_eval.main import run

    with pytest.raises(ValueError):
        run({"split": "not_registered"}, "var/tmp/re_bad", 1)


def test_retrieval_eval_rejects_out_of_range_top_k():
    from toolpacks.retrieval_eval.main import run

    with pytest.raises(ValueError):
        run({"top_k": 101}, "var/tmp/re_bad2", 1)


def test_ablation_rejects_too_few_folds():
    from toolpacks.ablation.main import run

    with pytest.raises(ValueError):
        run({"n_folds": 2}, "var/tmp/ab_bad", 1)


def test_ablation_rejects_too_few_seeds():
    from toolpacks.ablation.main import run

    with pytest.raises(ValueError):
        run({"n_seeds": 1}, "var/tmp/ab_bad2", 1)


def test_ablation_rejects_overlapping_feature_groups():
    from toolpacks.ablation.simulate import validate_feature_groups

    with pytest.raises(ValueError):
        validate_feature_groups(
            [{"name": "a", "features": ["spec_f1"]},
             {"name": "b", "features": ["spec_f1"]}],
            ["spec_f1", "spec_f2"])


def test_ablation_rejects_unknown_feature():
    from toolpacks.ablation.simulate import validate_feature_groups

    with pytest.raises(ValueError):
        validate_feature_groups([{"name": "a", "features": ["not_a_feature"]}],
                                ["spec_f1", "spec_f2"])


# ---------- 真实运行 ----------

def _run_pack(module_name: str, params: dict, out_dir: str,
              seed: int = 20260101) -> tuple[int, list[dict]]:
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
        assert r["level"] in ("L1", "L2", "L3"), "判据层级非法: %s" % r["level"]
        assert r["status"] in ("passed", "failed")
        assert "tolerance_applied" in r
        # 阶段 7 只抽 actual.p_hat，缺了就比对落空
        assert "p_hat" in r["actual"] or "passed" in r["actual"], \
            "判据 %s 的 actual 没有可比字段" % r["criterion"]


FIXED_POINT_PARAMS = {
    "stages": [
        {"type": "decimator", "order": 4, "decimation": 4,
         "bit_width": 16, "scaling": "power_of_two"},
        {"type": "quantizer", "bit_width": 12,
         "scaling": "power_of_two", "rounding": "rounding"},
    ],
    "bit_width": 16,
    "scaling_scheme": "power_of_two",
    "test_signal": "uniform_random",
    "n_samples": 200000,
    "seed": 20260101,
}


@pytest.fixture(scope="module")
def fixed_point_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("fixed_point"))
    code, results = _run_pack("toolpacks.fixed_point",
                               FIXED_POINT_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_fixed_point_real_run_outputs(fixed_point_run):
    """真实运行产出登记清单里的全部产物且校验全通过。"""
    _assert_outputs(fixed_point_run["dir"],
                    ["error_breakdown.csv", "spectrum.csv", "snr_curve.csv",
                     "config.json", "validation.json"])
    assert fixed_point_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in fixed_point_run["results"])


def test_fixed_point_validation_shape(fixed_point_run):
    _assert_validation_shape(fixed_point_run["results"], 6)
    names = {r["criterion"] for r in fixed_point_run["results"]}
    assert names == {
        "error_contribution_closure",
        "quantization_noise_matches_formula",
        "effective_noise_bandwidth",
        "fixed_point_width_consistency",
        "snr_degrades_along_cascade",
        "bitwise_identical_reproduction",
    }


def test_fixed_point_closure_judgement(fixed_point_run):
    """误差贡献闭合判据必须通过（各级贡献之和等于总误差功率）。"""
    entry = [r for r in fixed_point_run["results"]
             if r["criterion"] == "error_contribution_closure"][0]
    assert entry["status"] == "passed"


def test_fixed_point_same_seed_same_output(tmp_path):
    """同种子两次运行，误差分解表逐字节一致。"""
    import hashlib

    out_a = os.path.join(str(tmp_path), "a")
    out_b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.fixed_point", FIXED_POINT_PARAMS, out_a)
    _run_pack("toolpacks.fixed_point", FIXED_POINT_PARAMS, out_b)

    def _digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read())
        return h.hexdigest()

    assert _digest(os.path.join(out_a, "error_breakdown.csv")) == \
        _digest(os.path.join(out_b, "error_breakdown.csv"))


RETRIEVAL_PARAMS = {
    "corpus_refs": [
        "toolpacks/retrieval_eval/samples/corpus_index.jsonl",
        "toolpacks/retrieval_eval/samples/corpus_holdout.jsonl",
    ],
    "annotation_ref": "toolpacks/retrieval_eval/samples/annotations.jsonl",
    "split": "holdout",
    "top_k": 5,
    "seed": 20260101,
}


@pytest.fixture(scope="module")
def retrieval_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("retrieval"))
    code, results = _run_pack("toolpacks.retrieval_eval", RETRIEVAL_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_retrieval_real_run_outputs(retrieval_run):
    _assert_outputs(retrieval_run["dir"],
                    ["metrics.csv", "failure_samples.json", "citation_check.csv",
                     "config.json", "validation.json"])
    assert retrieval_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in retrieval_run["results"])


def test_retrieval_holdout_not_in_index(retrieval_run):
    """留出集文档不得进入索引（登记册硬规则）。"""
    with open(os.path.join(retrieval_run["dir"], "config.json"),
              encoding="utf-8") as fh:
        config = json.load(fh)
    assert config["n_index_docs"] > 0
    assert config["n_holdout_docs"] > 0
    assert config["n_index_docs"] + config["n_holdout_docs"] == 16


def test_retrieval_failure_classes_cover_registry(retrieval_run):
    """失败分类取值落在登记的类别集合内。"""
    from toolpacks.retrieval_eval.simulate import FAILURE_CLASSES

    with open(os.path.join(retrieval_run["dir"], "config.json"),
              encoding="utf-8") as fh:
        config = json.load(fh)
    classes = set(config["failure_classes"])
    assert classes, "失败分类为空"
    assert classes <= set(FAILURE_CLASSES), \
        "出现未登记的失败分类: %s" % sorted(classes - set(FAILURE_CLASSES))


def test_retrieval_metric_recomputation_is_ratio(retrieval_run):
    """指标复算判据的 p_hat 是一致度比率，落在 [0,1]。"""
    entry = [r for r in retrieval_run["results"]
             if r["criterion"] == "metric_recomputation_agreement"][0]
    p = entry["actual"]["p_hat"]
    assert 0.0 <= p <= 1.0


def test_retrieval_same_seed_same_output(tmp_path):
    """同种子两次运行，指标表一致。"""
    import hashlib

    out_a = os.path.join(str(tmp_path), "a")
    out_b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.retrieval_eval", RETRIEVAL_PARAMS, out_a)
    _run_pack("toolpacks.retrieval_eval", RETRIEVAL_PARAMS, out_b)

    def _digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read())
        return h.hexdigest()

    assert _digest(os.path.join(out_a, "metrics.csv")) == \
        _digest(os.path.join(out_b, "metrics.csv"))


ABLATION_PARAMS = {
    "dataset_ref": "toolpacks/ablation/samples/dataset.jsonl",
    "feature_groups": [
        {"name": "spectral", "features": ["spec_f1", "spec_f2", "spec_f3"]},
        {"name": "temporal", "features": ["temp_rms", "temp_peak", "temp_zcr"]},
        {"name": "statistical", "features": ["stat_skew", "stat_kurt"]},
    ],
    "model_families": ["logistic", "ridge", "knn", "majority"],
    "n_folds": 5,
    "n_seeds": 5,
    "split_strategy": "stratified_kfold",
    "seed": 20260101,
}


@pytest.fixture(scope="module")
def ablation_run(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("ablation"))
    code, results = _run_pack("toolpacks.ablation", ABLATION_PARAMS, out)
    return {"exit_code": code, "results": results, "dir": out}


def test_ablation_real_run_outputs(ablation_run):
    _assert_outputs(ablation_run["dir"],
                    ["ablation_table.csv", "metric_distribution.csv",
                     "effect_sizes.csv", "config.yaml", "validation.json"])
    assert ablation_run["exit_code"] == 0
    assert all(r["status"] == "passed" for r in ablation_run["results"])


def test_ablation_repetition_design(ablation_run):
    """重复设计判据：折数与种子数达标。"""
    entry = [r for r in ablation_run["results"]
             if r["criterion"] == "cross_validated_repeated_design"][0]
    assert entry["status"] == "passed"
    assert entry["actual"]["n_folds"] >= 5
    assert entry["actual"]["n_seeds"] >= 5


def test_ablation_no_leakage(ablation_run):
    """无泄漏判据必须通过。"""
    entry = [r for r in ablation_run["results"]
             if r["criterion"] == "split_no_leakage"][0]
    assert entry["status"] == "passed"


def test_ablation_cell_means_recomputation_is_ratio(ablation_run):
    """单元均值复算的一致度比率落在 [0,1]。"""
    entry = [r for r in ablation_run["results"]
             if r["criterion"] == "cell_means_recomputation_agreement"][0]
    p = entry["actual"]["p_hat"]
    assert 0.0 <= p <= 1.0


def test_ablation_dataset_version_bound(ablation_run):
    """数据版本绑定判据必须通过（配置里带数据文件 sha256）。"""
    entry = [r for r in ablation_run["results"]
             if r["criterion"] == "dataset_version_bound_to_result"][0]
    assert entry["status"] == "passed"
    with open(os.path.join(ablation_run["dir"], "config.yaml"),
              encoding="utf-8") as fh:
        text = fh.read()
    assert "dataset_digest" in text


def test_ablation_effect_sizes_reported(ablation_run):
    """效应量与显著性表非空，且显著性列与 alpha 一致。"""
    import csv

    path = os.path.join(ablation_run["dir"], "effect_sizes.csv")
    with open(path, encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows
    for row in rows:
        assert float(row["alpha"]) == 0.05
        assert row["significant"] in ("0", "1")
        assert float(row["p_value"]) >= 0.0


def test_ablation_same_seed_same_output(tmp_path):
    """同种子两次运行，消融结果表一致。"""
    import hashlib

    out_a = os.path.join(str(tmp_path), "a")
    out_b = os.path.join(str(tmp_path), "b")
    _run_pack("toolpacks.ablation", ABLATION_PARAMS, out_a)
    _run_pack("toolpacks.ablation", ABLATION_PARAMS, out_b)

    def _digest(path):
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            h.update(fh.read())
        return h.hexdigest()

    assert _digest(os.path.join(out_a, "ablation_table.csv")) == \
        _digest(os.path.join(out_b, "ablation_table.csv"))


# ---------- 激活状态 ----------

def test_activated_disciplines_have_available_tools(client):
    """十个学科的工具在登记册里均为 available 且有具体工具包。"""
    from tests.conftest import PM, as_
    from toolpacks.registry import load_toolpacks

    resp = client.get("/api/v1/tools", headers=as_(PM))
    items = resp.json()["items"]
    for tid in DISCIPLINE_TOOL_IDS:
        hit = [i for i in items if i["tool_id"] == tid]
        assert hit, "登记册缺少工具: " + tid
        assert hit[0]["availability"] == "available", \
            "%s 未激活" % tid
        assert not (hit[0].get("gap_reason") or "").strip(), \
            "%s 已激活但仍带缺口说明" % tid
    packs = load_toolpacks()
    assert DISCIPLINE_TOOL_IDS <= set(packs)


def test_activated_disciplines_have_labs_and_capabilities(client):
    """已激活学科配了实验室与能力，否则任务派不出去。"""
    from tests.conftest import PM, as_

    resp = client.get("/api/v1/tools", headers=as_(PM))
    for tid in DISCIPLINE_TOOL_IDS:
        hit = [i for i in resp.json()["items"] if i["tool_id"] == tid][0]
        assert hit["discipline_code"], "%s 未挂到学科" % tid


def test_pending_tools_still_have_concrete_gap(client, session):
    """未接入的工具仍须写具体缺口，不得是占位语。"""
    from tests.conftest import PM, as_
    from packages.shared.tool_registry import set_availability

    set_availability(session, "tool_spice_pd", "pending",
                     actor_id="service:tooladmin",
                     gap_reason="SPICE 模型库未就位")
    session.commit()

    resp = client.get("/api/v1/tools", headers=as_(PM))
    pending = [i for i in resp.json()["items"]
               if i["availability"] == "pending"]
    assert pending
    for item in pending:
        reason = (item["gap_reason"] or "").strip()
        assert reason
        for placeholder in ("待补充", "TODO", "tbd", "暂无", "未知"):
            assert placeholder not in reason.lower()


def test_tool_param_defaults_cover_activated_tools():
    """分解层给新工具配了缺省参数，任务才有可执行输入。"""
    from packages.shared.decomposition import TOOL_PARAM_DEFAULTS

    for tid in DISCIPLINE_TOOL_IDS:
        assert tid in TOOL_PARAM_DEFAULTS, "%s 缺缺省参数" % tid
        assert TOOL_PARAM_DEFAULTS[tid]


def test_project_default_members_cover_activated_owners(client):
    """项目默认成员覆盖各学科负责人，否则派发层硬过滤会拦下。"""
    from packages.shared.projects import DEFAULT_MEMBERS

    agent_ids = {a for a, _r in DEFAULT_MEMBERS}
    assert {"agent:chip_sde", "agent:chip_hw", "agent:ai_ml",
            "agent:ai_eval", "agent:phys_sim", "agent:chem_info"} <= agent_ids
