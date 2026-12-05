# -*- coding: utf-8 -*-
"""tool_scaffold_split 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.scaffold_split.main --params <params.json> \
        --out <dir> --seed <n>

产出（写入 --out 目录）：
    scaffold_cv.csv        骨架交叉验证逐样本结果
    transition_candidates.csv  跃迁候选表与评分
    applicability.csv      适用域分析逐样本明细
    domain_plot.png        适用域分析图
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

import numpy as np  # noqa: E402

from toolpacks import _common  # noqa: E402
from toolpacks.mol_property import simulate as chem  # noqa: E402
from toolpacks.scaffold_split import simulate, validate  # noqa: E402

# 缺省的种子组。登记册要求「不少于 3 个随机种子」，这里用 5 个。
DEFAULT_SEEDS = [20260101, 20260102, 20260103, 20260104, 20260105]

# 缺省的折数。
DEFAULT_N_FOLDS = 5

# 缺省的适用域阈值。
DEFAULT_TAU = 0.55

# 缺省的分箱边界。
DEFAULT_BIN_EDGES = [0.30, 0.45, 0.55, 0.65, 0.75, 0.85, 1.001]

# 缺省的锚点数。
DEFAULT_N_ANCHORS = 5


def _write_domain_plot(path: str, summary, candidates: list) -> None:
    """适用域分析图：相似度-误差散点 + 分箱趋势 + 候选分布。"""
    def draw(ax):
        import numpy as np
        sims = np.asarray([r["nearest_similarity"] for r in summary.rows])
        errs = np.asarray([r["absolute_error"] for r in summary.rows])
        ax.scatter(sims, errs, s=16, color="#8899aa", alpha=0.55,
                   label="骨架留出折外样本", zorder=2)
        kept = [c for c in candidates
                if c.conclusion_type != "rejected_by_rules"]
        if kept:
            ax.scatter([c.similarity for c in kept],
                       [abs(c.measured_activity - c.predicted_activity)
                        if c.measured_activity is not None else 0.05
                        for c in kept],
                       s=34, marker="*", color="#c0392b", alpha=0.85,
                       label="跃迁候选", zorder=4)
        rows = [r for r in summary.bin_rows if r["count"] >= 5]
        if rows:
            ax.plot([r["mean_similarity"] for r in rows],
                    [max(r["mean_abs_error"], 1e-9) for r in rows],
                    color="#2e8b57", marker="o", linewidth=1.6,
                    label="分箱平均绝对误差", zorder=3)
        ax.set_xlabel("到训练集的最近邻结构相似度")
        ax.set_ylabel("绝对误差")
        ax.set_yscale("log")
        ax.set_title("骨架留出下的适用域分析（%d 个骨架，秩相关 %.3f）"
                     % (summary.scaffold_count, summary.rho))
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def _dataset_section(dataset: simulate.ActivityDataset) -> list[str]:
    """数据与配置说明。"""
    series_names = sorted(set(dataset.series))
    return [
        "数据集名称：%s" % (dataset.name or "未命名"),
        "许可与使用条件：%s"
        % (dataset.license_note or "调用方未声明，工具不代为假定"),
        "样本数：%d，系列数：%d（%s）"
        % (len(dataset.smiles), len(series_names), "、".join(series_names)),
        "数据集版本：%s" % dataset.version,
        "数据集版本哈希：%s" % dataset.digest(),
        "骨架标识方案：%s（Bemis-Murcko 骨架 + Weisfeiler-Lehman 图哈希）"
        % simulate.SCAFFOLD_VERSION,
        "活性值的真实来源：合成数据集按「骨架基线 + 取代基贡献 + "
        "确定性抖动」的生成规则构造，规则随产物输出，可逐条复算；"
        "其中 %d 条标注了注入的异常值。"
        % sum(1 for n in dataset.notes if n),
        "描述符版本：%s（与 tool_mol_property 共用同一份分子感知层）"
        % chem.DESCRIPTOR_VERSION,
        "分子描述符为自研近似值，不是完整的 Ertl 原子类型分类；"
        "立体化学与同位素被忽略；相似度定义在本工具的描述符族上，"
        "不能替代 Morgan 指纹这类成熟的分子指纹。",
    ]


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次骨架留出交叉验证与跃迁候选筛选。"""
    _common.ensure_dir(out_dir)

    raw_dataset = params.get("dataset")
    if raw_dataset is None:
        dataset = simulate.build_demo_dataset()
    else:
        dataset = simulate.validate_dataset(raw_dataset)

    seeds = [int(s) for s in (params.get("seeds") or DEFAULT_SEEDS)]
    if len(seeds) < 3:
        raise ValueError("登记册要求不少于 3 个随机种子")
    n_folds = int(params.get("n_folds", DEFAULT_N_FOLDS))
    if n_folds < 2:
        raise ValueError("折数至少为 2")
    tau = float(params.get("tau", DEFAULT_TAU))
    if tau < 0.05:
        raise ValueError("适用域阈值不得低于 0.05")
    edges = [float(e) for e in
             (params.get("bin_edges") or DEFAULT_BIN_EDGES)]
    if list(edges) != sorted(edges):
        raise ValueError("分箱边界必须单调")
    n_anchors = int(params.get("n_anchors", DEFAULT_N_ANCHORS))
    if n_anchors < 1:
        raise ValueError("锚点数至少为 1")
    alpha = float(params.get("alpha", chem.RIDGE_ALPHA))
    min_similarity = float(params.get("min_similarity",
                                      simulate.MIN_TRANSITION_SIMILARITY))
    min_activity = float(params.get("min_activity",
                                     simulate.MIN_TRANSITION_ACTIVITY))
    base_seed = int(params.get("seed", seed))

    # ---- 分子感知层（与 tool_mol_property 共用）----
    molecules = [chem.parse_smiles(s) for s in dataset.smiles]
    vectors = np.array([chem.descriptor_vector(m) for m in molecules])
    targets = np.array(dataset.values, dtype=np.float64)
    scaffold_keys = [simulate.scaffold_key(m) for m in molecules]
    proposal_pool = simulate.build_proposal_pool()

    # ---- 骨架留出交叉验证 ----
    summary = simulate.run_scaffold_holdout(
        molecules, vectors, targets, scaffold_keys, seeds, n_folds, alpha,
        tau, edges, proposed_smiles=proposal_pool)

    # ---- 跃迁候选 ----
    anchors = simulate.select_anchors(targets, n_anchors)
    context = simulate.CandidateContext(
        molecules=molecules, vectors=vectors, targets=targets,
        summary=summary, anchors=anchors,
        min_similarity=min_similarity, min_activity=min_activity)
    candidates = simulate.generate_candidates(context)

    # ---- 配置与摘要 ----
    dataset_hash = dataset.digest()
    ruleset_version = simulate.ruleset_version()
    config_payload = {
        "tool_id": "tool_scaffold_split",
        "dataset": {
            "name": dataset.name,
            "license_note": dataset.license_note,
            "version": dataset.version,
            "version_hash": dataset_hash,
            "n_molecules": len(dataset.smiles),
            "series": sorted(set(dataset.series)),
        },
        "scaffold_version": simulate.SCAFFOLD_VERSION,
        "ruleset": {
            "version": ruleset_version,
            "rules": [{"rule_id": r.rule_id,
                       "description": r.description,
                       "parameter": float(r.parameter)}
                      for r in simulate.DEFAULT_RULES],
        },
        "seeds": seeds,
        "n_folds": n_folds,
        "tau": tau,
        "bin_edges": edges,
        "n_anchors": n_anchors,
        "alpha": alpha,
        "min_similarity": min_similarity,
        "min_activity": min_activity,
        "descriptor_version": chem.DESCRIPTOR_VERSION,
        "n_scaffolds": summary.scaffold_count,
        "oof_mae": summary.mae,
        "binned_rho": summary.rho,
        "in_domain_error": summary.in_domain_error,
        "out_domain_error": summary.out_domain_error,
        "in_domain_count": summary.in_domain_count,
        "out_domain_count": summary.out_domain_count,
        "n_candidates": len(candidates),
        "conclusion_type_counts": {
            key: sum(1 for c in candidates
                     if c.conclusion_type == key)
            for key in validate.CONCLUSION_TYPES},
    }
    config_digest = chem.digest_of(config_payload)
    config_payload["config_digest"] = config_digest

    # 主动篡改数据集内容，数据集版本哈希必须随之改变。
    mutated_dataset = simulate.ActivityDataset(
        smiles=list(dataset.smiles),
        values=list(dataset.values),
        series=list(dataset.series),
        notes=list(dataset.notes),
        name=dataset.name, license_note=dataset.license_note,
        version=dataset.version)
    mutated_dataset.values[0] = mutated_dataset.values[0] + 0.01
    mutated_dataset_hash = mutated_dataset.digest()

    # 主动改动一条规则的参数，规则集版本必须随之改变。
    mutated_rules = (simulate.DEFAULT_RULES[0].__class__(
        simulate.DEFAULT_RULES[0].rule_id,
        simulate.DEFAULT_RULES[0].description,
        simulate.DEFAULT_RULES[0].parameter + 1.0,
        simulate.DEFAULT_RULES[0].check),) + simulate.DEFAULT_RULES[1:]
    mutated_ruleset_version = simulate.ruleset_version(mutated_rules)

    # ---- 复现性 ----
    repeat_summary = simulate.run_scaffold_holdout(
        molecules, vectors, targets, scaffold_keys, seeds, n_folds, alpha,
        tau, edges, proposed_smiles=proposal_pool)
    repeat_anchors = simulate.select_anchors(targets, n_anchors)
    repeat_context = simulate.CandidateContext(
        molecules=molecules, vectors=vectors, targets=targets,
        summary=repeat_summary, anchors=repeat_anchors,
        min_similarity=min_similarity, min_activity=min_activity)
    repeat_candidates = simulate.generate_candidates(repeat_context)
    repeat_payload = dict(config_payload)
    repeat_payload.pop("config_digest", None)
    repeat_payload["oof_mae"] = repeat_summary.mae
    repeat_payload["binned_rho"] = repeat_summary.rho
    repeat_payload["in_domain_error"] = repeat_summary.in_domain_error
    repeat_payload["out_domain_error"] = repeat_summary.out_domain_error
    repeat_payload["in_domain_count"] = repeat_summary.in_domain_count
    repeat_payload["out_domain_count"] = repeat_summary.out_domain_count
    repeat_payload["conclusion_type_counts"] = {
        key: sum(1 for c in repeat_candidates
                 if c.conclusion_type == key)
        for key in validate.CONCLUSION_TYPES}
    repeat_digest = chem.digest_of(repeat_payload)

    # ---- 校验 ----
    results = [
        validate.judge_scaffold_holdout(summary, summary.folds),
        validate.judge_candidate_rule_filtering(candidates),
        validate.judge_conclusion_distinguishes_prediction(candidates),
        validate.judge_scaffold_grouping_consistent(molecules, scaffold_keys),
        validate.judge_extrapolation_error_higher(summary),
        validate.judge_dataset_digest_bound(
            dataset_hash, config_payload, mutated_dataset_hash),
        validate.judge_ruleset_version_bound(
            ruleset_version, config_payload, mutated_ruleset_version),
        validate.judge_reproducibility(config_digest, repeat_digest),
    ]

    # ---- 产物 ----
    _common.write_csv(
        os.path.join(out_dir, "scaffold_cv.csv"),
        ["seed", "fold", "sample_index", "smiles", "scaffold_key",
         "predicted_activity", "measured_activity", "absolute_error",
         "nearest_similarity", "nearest_scaffold_key",
         "nearest_scaffold_similarity", "domain"],
        [[r["seed"], r["fold"], r["sample_index"],
          dataset.smiles[r["sample_index"]],
          scaffold_keys[r["sample_index"]],
          r["predicted_activity"], r["measured_activity"],
          r["absolute_error"], r["nearest_similarity"],
          r["nearest_scaffold_key"], r["nearest_scaffold_similarity"],
          r["domain"]]
         for r in summary.rows])

    _common.write_csv(
        os.path.join(out_dir, "applicability.csv"),
        ["sample_index", "smiles", "scaffold_key", "series",
         "nearest_similarity", "nearest_scaffold_similarity",
         "absolute_error", "domain", "oof_prediction_spread"],
        [[index, dataset.smiles[index], scaffold_keys[index],
          dataset.series[index],
          max(r["nearest_similarity"] for r in summary.rows
              if r["sample_index"] == index),
          max(r["nearest_scaffold_similarity"] for r in summary.rows
              if r["sample_index"] == index),
          max(r["absolute_error"] for r in summary.rows
              if r["sample_index"] == index),
          "in_domain" if max(r["nearest_similarity"]
                              for r in summary.rows
                              if r["sample_index"] == index) >= tau
          else "out_of_domain",
          summary.oof_spread.get(index, 0.0)]
         for index in range(len(dataset.smiles))])

    _common.write_csv(
        os.path.join(out_dir, "transition_candidates.csv"),
        ["smiles", "scaffold_key", "anchor_smiles", "anchor_scaffold_key",
         "similarity", "scaffold_similarity", "predicted_activity",
         "measured_activity", "novelty", "score", "conclusion_type",
         "rule_results", "rejected_reasons"],
        [[c.smiles, c.scaffold_key, c.anchor_smiles, c.anchor_scaffold_key,
          c.similarity, c.scaffold_similarity, c.predicted_activity,
          "" if c.measured_activity is None else c.measured_activity,
          c.novelty, c.score, c.conclusion_type,
          "；".join("%s:%s" % (r["rule_id"], "pass" if r["passed"]
                               else "fail") for r in c.rule_results),
          "；".join(c.rejected_reasons)]
         for c in candidates])

    _write_domain_plot(os.path.join(out_dir, "domain_plot.png"), summary,
                       candidates)

    config = dict(config_payload)
    config["seed"] = base_seed
    config["rng_algorithm"] = "PCG64"
    config["float_mode"] = "IEEE754"
    config["thread_count"] = 1
    config["output_digest"] = config_digest
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "骨架留出交叉验证与跃迁候选分析报告",
        [
            ("数据与配置", _dataset_section(dataset)),
            ("骨架划分方案", [
                "骨架定义：Bemis-Murcko 骨架（环系 + 连接环系的链段，"
                "侧链一律剪掉），标识用 Weisfeiler-Lehman 图哈希，"
                "版本 %s。" % simulate.SCAFFOLD_VERSION,
                "数据集中共 %d 个骨架组；每组的成员数与骨架键见 "
                "scaffold_cv.csv 的 scaffold_key 列。"
                % summary.scaffold_count,
                "骨架留出：整骨架作为不可分割的组分配到训练集或测试集。"
                "同骨架若被拆到两边，测试就变成「见过邻居」，"
                "测出的是插值精度而不是外推精度。",
                "折数 %d，种子 %s。" % (n_folds, seeds),
                "每一折的训练集骨架集合与测试集骨架集合的交集大小"
                "（泄漏计数）见 validation.json 的 "
                "scaffold_holdout_no_leakage 条目，逐折列出。",
            ]),
            ("交叉验证结果", [
                "折外平均绝对误差 %.4f（分箱误差与相似度的秩相关 %.4f，"
                "负值表示越近误差越小）。"
                % (summary.mae, summary.rho),
                "适用域按到训练集的最近邻结构相似度界定，阈值 τ = %.2f。"
                % tau,
                "域内平均绝对误差 %.4f（%d 个折外样本），"
                "域外 %.4f（%d 个），比值 %.4f。"
                % (summary.in_domain_error, summary.in_domain_count,
                   summary.out_domain_error, summary.out_domain_count,
                   summary.out_domain_error / summary.in_domain_error
                   if summary.in_domain_error > 0 else float("inf")),
                "逐样本明细见 scaffold_cv.csv 与 applicability.csv。",
            ]),
            ("跃迁候选", [
                "锚点：数据集中活性最高的 %d 个分子（%s）。"
                % (n_anchors, "、".join(dataset.smiles[a] for a in anchors)),
                "候选构成条件：与锚点相似度 ≥ %.2f、骨架不同于锚点、"
                "预测活性 ≥ %.2f、且通过全部结构合理性规则。"
                % (min_similarity, min_activity),
                "评分 = %.2f×相似度 + %.2f×归一化预测活性 + "
                "%.2f×骨架新颖度。"
                % (simulate.SCORE_WEIGHT_SIMILARITY,
                   simulate.SCORE_WEIGHT_ACTIVITY,
                   simulate.SCORE_WEIGHT_NOVELTY),
                "结构合理性规则集共 %d 条，版本 %s，逐条判定结果记录在 "
                "transition_candidates.csv 的 rule_results 列。"
                % (len(simulate.DEFAULT_RULES), ruleset_version),
                "候选表共 %d 行，结论类型分布：%s。"
                % (len(candidates),
                   "、".join("%s %d" % (key, config_payload[
                       "conclusion_type_counts"][key])
                             for key in validate.CONCLUSION_TYPES
                             if config_payload["conclusion_type_counts"][key])),
            ]),
            ("结论的边界", [
                "候选表中每一行都带 conclusion_type："
                "predicted_consistent（有实测值且与预测一致）、"
                "predicted_contradicted（有实测值但与预测矛盾 —— "
                "这是发现，不是失败，原样报出）、"
                "requires_experimental_validation（无实测值，"
                "结论只是预测，必须走实验验证）。",
                "**没有实测值的行不得被标成已下结论** —— "
                "把预测当结论报出去是研究里最常见的越界。",
                "候选的预测活性取自**折外**预测，不是全量模型的样本内"
                "预测；用样本内预测排序等于拿模型背下来的东西当证据。",
                "本工具的相似度与骨架描述符是自研近似值，不替代成熟"
                "的分子指纹与官能团判定；结构合理性规则是结构性代理，"
                "不是完整的反应性或成药性评估。",
                "演示数据集为平台自建合成数据，活性值按可复算的生成"
                "规则构造，不构成真实实验结论；接入已授权数据集时"
                "接口不变。",
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        images=[
            (os.path.join(out_dir, "domain_plot.png"),
             "图 1　骨架留出交叉验证的适用域分析图。"),
        ])

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_scaffold_split")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_scaffold_split 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_scaffold_split 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
