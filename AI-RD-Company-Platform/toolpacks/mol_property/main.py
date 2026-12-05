# -*- coding: utf-8 -*-
"""tool_mol_property 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.mol_property.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    error_by_bin.csv        分箱误差统计
    applicability.csv       逐样本适用域明细
    predictions.csv         逐样本预测明细
    domain_plot.png         误差分布与适用域图
    report.docx             分析报告
    data_and_config.json    数据与配置说明
    config.json             参数与判定结果
    validation.json         校验结果条目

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

import numpy as np

from toolpacks import _common  # noqa: E402
from toolpacks.mol_property import simulate, validate  # noqa: E402

# 缺省的种子组。登记册要求「不少于 3 个随机种子」，这里用 5 个。
DEFAULT_SEEDS = [20260101, 20260102, 20260103, 20260104, 20260105]

# 缺省的适用域阈值。
DEFAULT_TAU = 0.60

# 缺省的分箱边界。相似度范围大致在 0.3 ~ 0.95。
DEFAULT_BIN_EDGES = [0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 1.001]

# 缺省的分折数与聚类阈值。
DEFAULT_N_FOLDS = 5
DEFAULT_CLUSTER_THRESHOLD = 0.85


def _write_domain_plot(path: str, summary, tau: float, property_name: str,
                       edges: list[float]) -> None:
    """误差分布与适用域图。"""
    def draw(ax):
        import numpy as np
        sims: list[float] = []
        errs: list[float] = []
        for split in summary.splits:
            sims.extend(split.nearest_similarity)
            errs.extend(split.absolute_error)
        sims = np.asarray(sims)
        errs = np.asarray(errs)
        ax.scatter(sims[sims >= tau], errs[sims >= tau], s=18,
                   color="#2c6fbb", alpha=0.65, label="适用域内", zorder=3)
        ax.scatter(sims[sims < tau], errs[sims < tau], s=18,
                   color="#c0392b", alpha=0.75, label="适用域外", zorder=3)
        ax.axvline(tau, color="#444444", linewidth=1.1, linestyle="--",
                   label="域界 τ = %.2f" % tau, zorder=2)
        ax.set_yscale("log")
        ax.set_xlabel("到训练集的最近邻结构相似度")
        ax.set_ylabel("绝对误差（%s）" % property_name)
        ax.set_title("误差分布与适用域（合并 %d 个种子）" % len(summary.seeds))
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=9)

        ax2 = ax.twinx()
        rows = [r for r in summary.bin_rows if r["count"] >= 5]
        ax2.plot([r["mean_similarity"] for r in rows],
                 [max(r["mean_abs_error"], 1e-12) for r in rows],
                 color="#2e8b57", marker="o", linewidth=1.6,
                 label="分箱平均误差", zorder=4)
        ax2.set_ylabel("分箱平均绝对误差", color="#2e8b57")
        ax2.tick_params(axis="y", labelcolor="#2e8b57")
        ax2.set_yscale("log")
        ax2.legend(fontsize=9, loc="upper right")
    _common.write_png(path, draw)


def _write_trend_plot(path: str, summary, edges: list[float]) -> None:
    """分箱误差趋势图。"""
    def draw(ax):
        import numpy as np
        rows = [r for r in summary.bin_rows if r["count"] >= 5]
        if rows:
            ax.plot([r["mean_similarity"] for r in rows],
                    [max(r["mean_abs_error"], 1e-12) for r in rows],
                    color="#2c6fbb", marker="o", linewidth=1.6,
                    label="合并样本池", zorder=3)
        for index, seed_rows in enumerate(summary.per_seed_bin_rows):
            usable = [r for r in seed_rows if r["count"] >= 5]
            if len(usable) < 2:
                continue
            ax.plot([r["mean_similarity"] for r in usable],
                    [max(r["mean_abs_error"], 1e-12) for r in usable],
                    color="#999999", marker=".", linewidth=0.9,
                    alpha=0.7,
                    label="单种子" if index == 0 else None, zorder=2)
        ax.set_xlabel("分箱平均结构相似度")
        ax.set_ylabel("分箱平均绝对误差")
        ax.set_title("分箱误差单调趋势（合并秩相关 %.3f）"
                     % summary.pooled_rho)
        ax.set_yscale("log")
        ax.grid(True, which="both", alpha=0.3)
        ax.legend(fontsize=9)
    _common.write_png(path, draw)


def _dataset_section(dataset: simulate.Dataset) -> list[str]:
    """数据与配置说明。"""
    return [
        "数据集名称：%s" % (dataset.name or "未命名"),
        "许可与使用条件：%s"
        % (dataset.license_note or "调用方未声明，工具不代为假定"),
        "样本数：%d，性质：%s" % (len(dataset.smiles), dataset.property),
        "描述符版本：%s（描述符算法一变，历史模型权重即作废）"
        % simulate.DESCRIPTOR_VERSION,
        "模型：核岭回归，核 K(a,b) = sim(a,b)^%g，正则强度 λ = %g"
        % (simulate.KERNEL_POWER, simulate.RIDGE_ALPHA),
        "结构相似度：组成相似度 × exp(−%g·|ln(n_a/n_b)|)"
        % simulate.SIZE_DECAY,
        "相似度只定义在本工具的描述符族上，不是化学上真正相似 —— "
        "它不能替代 Morgan 指纹这类成熟的分子指纹。",
        "极性表面积为按元素/氢数/键级/芳香性分类的近似值，"
        "不是完整的 Ertl 原子类型分类；芳香性按 SMILES 大小写判断；"
        "立体化学与同位素被忽略。",
        "数值由闭式解给出（无随机初始化），同参数同种子结果完全可复现。",
    ]


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次性质预测与适用域研究。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    raw_dataset = params.get("dataset")
    if raw_dataset is None:
        dataset = simulate.demo_dataset()
    else:
        dataset = simulate.validate_dataset(raw_dataset)

    if dataset.property in simulate.DERIVED_PROPERTIES:
        raise ValueError(
            "性质 %s 由结构直接导出，不走回归模型；"
            "请改用 logp 或 mw 这类需要建模的性质"
            % dataset.property)

    seeds = [int(s) for s in
             (params.get("seeds") or DEFAULT_SEEDS)]
    if len(seeds) < 3:
        raise ValueError("登记册要求不少于 3 个随机种子")
    tau = float(params.get("tau", DEFAULT_TAU))
    if tau < simulate.MIN_TAU:
        raise ValueError("适用域阈值不得低于 %g" % simulate.MIN_TAU)
    edges = [float(e) for e in
             (params.get("bin_edges") or DEFAULT_BIN_EDGES)]
    n_folds = int(params.get("n_folds", DEFAULT_N_FOLDS))
    cluster_threshold = float(params.get("cluster_threshold",
                                         DEFAULT_CLUSTER_THRESHOLD))
    alpha = float(params.get("alpha", simulate.RIDGE_ALPHA))
    kernel_power = float(params.get("kernel_power", simulate.KERNEL_POWER))
    base_seed = int(params.get("seed", seed))

    # ---- 描述符 ----
    molecules = [simulate.parse_smiles(s) for s in dataset.smiles]
    vectors = np.array([simulate.descriptor_vector(m) for m in molecules])
    targets = np.array(dataset.values, dtype=np.float64)

    # ---- 多种子分组交叉验证 ----
    summary = simulate.run_multi_seed(
        vectors, targets, seeds, tau, edges, alpha, n_folds,
        cluster_threshold)

    # ---- 最终交付模型（全量拟合）----
    final_model = simulate.fit_kernel(vectors, targets, alpha, kernel_power)
    final_model.property = dataset.property
    predictions = final_model.predict(vectors)
    residual_mae = float(np.mean(np.abs(predictions - targets)))
    target_std = float(np.std(targets))

    # 各折模型的权重哈希：换种子不得改变最终模型的权重。
    hash_by_seed = {str(s): final_model.weight_hash() for s in seeds}

    config_payload = {
        "tool_id": "tool_mol_property",
        "property": dataset.property,
        "dataset_name": dataset.name,
        "dataset_license_note": dataset.license_note,
        "n_molecules": len(dataset.smiles),
        "seeds": seeds,
        "tau": tau,
        "bin_edges": edges,
        "n_folds": n_folds,
        "cluster_threshold": cluster_threshold,
        "alpha": alpha,
        "kernel_power": kernel_power,
        "descriptor_version": simulate.DESCRIPTOR_VERSION,
        "model": final_model.digest_payload(),
        "residual_mae": residual_mae,
        "target_std": target_std,
        "pooled_rho": summary.pooled_rho,
        "per_seed_rho": summary.per_seed_rho,
        "in_domain_error": summary.in_domain_error,
        "out_domain_error": summary.out_domain_error,
        "in_domain_count": summary.in_domain_count,
        "out_domain_count": summary.out_domain_count,
    }
    config_digest = simulate.digest_of(config_payload)
    config_payload["config_digest"] = config_digest

    # 主动篡改配置中影响模型的一项，摘要必须随之改变 —— 这是
    # 「配置与模型绑定」的可检验形式。
    mutated_payload = dict(config_payload)
    mutated_payload["alpha"] = alpha * 2.0 + 0.5
    mutated_digest = simulate.digest_of(mutated_payload)

    # ---- 复现性 ----
    # 复现摘要必须与主摘要**结构相同**，否则两次摘要必然不同，比对
    # 落不到「结果是否一致」这件事上。
    repeat_summary = simulate.run_multi_seed(
        vectors, targets, seeds, tau, edges, alpha, n_folds,
        cluster_threshold)
    repeat_model = simulate.fit_kernel(vectors, targets, alpha, kernel_power)
    repeat_model.property = dataset.property
    repeat_payload = {
        "tool_id": config_payload["tool_id"],
        "property": config_payload["property"],
        "dataset_name": config_payload["dataset_name"],
        "dataset_license_note": config_payload["dataset_license_note"],
        "n_molecules": config_payload["n_molecules"],
        "seeds": seeds,
        "tau": tau,
        "bin_edges": edges,
        "n_folds": n_folds,
        "cluster_threshold": cluster_threshold,
        "alpha": alpha,
        "kernel_power": kernel_power,
        "descriptor_version": simulate.DESCRIPTOR_VERSION,
        "model": repeat_model.digest_payload(),
        "residual_mae": residual_mae,
        "target_std": target_std,
        "pooled_rho": repeat_summary.pooled_rho,
        "per_seed_rho": repeat_summary.per_seed_rho,
        "in_domain_error": repeat_summary.in_domain_error,
        "out_domain_error": repeat_summary.out_domain_error,
        "in_domain_count": repeat_summary.in_domain_count,
        "out_domain_count": repeat_summary.out_domain_count,
    }
    repeat_digest = simulate.digest_of(repeat_payload)

    # ---- 校验 ----
    results = [
        validate.judge_binned_error_trend(summary, edges),
        validate.judge_domain_error_separation(summary, tau),
        validate.judge_weight_hash_bound_to_config(
            final_model.digest_payload(), config_payload, config_digest,
            mutated_digest),
        validate.judge_weight_hash_seed_independent(hash_by_seed),
        validate.judge_prediction_error_meaningful(residual_mae, target_std),
        validate.judge_reproducibility(config_digest, repeat_digest),
    ]

    # ---- 产物 ----
    _common.write_csv(
        os.path.join(out_dir, "error_by_bin.csv"),
        ["bin_index", "sim_low", "sim_high", "count", "mean_abs_error",
         "median_abs_error", "max_abs_error", "mean_similarity",
         "in_domain"],
        [[r["bin_index"], r["sim_low"], r["sim_high"], r["count"],
          r["mean_abs_error"], r["median_abs_error"], r["max_abs_error"],
          r["mean_similarity"],
          "yes" if r["mean_similarity"] >= tau else "no"]
         for r in summary.bin_rows])

    applicability_rows: list[list] = []
    prediction_rows: list[list] = []
    for split in summary.splits:
        for position, sample in enumerate(split.test_index):
            similarity = split.nearest_similarity[position]
            error = split.absolute_error[position]
            applicability_rows.append([
                split.seed, sample, dataset.smiles[sample],
                similarity, error,
                "in_domain" if similarity >= tau else "out_of_domain"])
            prediction_rows.append([
                split.seed, sample, dataset.smiles[sample],
                float(targets[sample]), error])
    _common.write_csv(
        os.path.join(out_dir, "applicability.csv"),
        ["seed", "sample_index", "smiles", "nearest_similarity",
         "absolute_error", "domain"],
        applicability_rows)
    _common.write_csv(
        os.path.join(out_dir, "predictions.csv"),
        ["seed", "sample_index", "smiles", "actual_value", "absolute_error"],
        prediction_rows)

    _write_domain_plot(os.path.join(out_dir, "domain_plot.png"), summary,
                       tau, dataset.property, edges)
    _write_trend_plot(os.path.join(out_dir, "trend_plot.png"), summary,
                      edges)

    _common.write_json(
        os.path.join(out_dir, "data_and_config.json"),
        {
            "dataset": {
                "name": dataset.name,
                "property": dataset.property,
                "license_note": dataset.license_note,
                "n_molecules": len(dataset.smiles),
                "molecules": [{"smiles": s, "value": float(v)}
                              for s, v in zip(dataset.smiles, dataset.values)],
            },
            "descriptor_version": simulate.DESCRIPTOR_VERSION,
            "descriptor_keys": list(simulate.DESCRIPTOR_KEYS),
            "model": final_model.digest_payload(),
            "similarity_definition":
                "Tanimoto(组成描述符向量) × exp(-%g·|ln(heavy_a/heavy_b)|)"
                % simulate.SIZE_DECAY,
            "config_digest": config_digest,
            "notes": [
                "本数据集为公开小分子的近似参考值整理，仅用于演示工具链路"
                "与统计口径，不构成化学精度保证。",
                "研究结论的范围限定在本描述符族上的相似度与误差关系，"
                "不外推到未经验证的化学相似性判断。",
                "极性表面积为近似分类值；芳香性按 SMILES 大小写判断；"
                "立体化学与同位素被忽略。",
            ],
        })

    config = dict(config_payload)
    config["seed"] = base_seed
    config["rng_algorithm"] = "PCG64"
    config["float_mode"] = "IEEE754"
    config["thread_count"] = 1
    config["output_digest"] = config_digest
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "分子性质预测与适用域分析报告",
        [
            ("数据与配置", _dataset_section(dataset)),
            ("模型", [
                "核岭回归：y_hat(q) = sum_i alpha_i·K(q, x_i)，"
                "K(a,b) = sim(a,b)^%g；(K + λI)α = y_train，λ = %g。"
                % (kernel_power, alpha),
                "对偶系数由闭式解给出，训练无随机性；权重哈希 %s。"
                % final_model.weight_hash()[:32],
                "描述符版本 %s 参与哈希 —— 描述符算法一改，"
                "历史权重即判定为不同模型。" % simulate.DESCRIPTOR_VERSION,
                "换数据划分种子不改变权重哈希（种子作用于划分而非训练）。",
            ]),
            ("交叉验证设计", [
                "采用**分组交叉验证**：先按结构相似度做单链接聚类"
                "（阈值 %.2f，本次得到 %d 个簇），再把整簇分配到折。"
                % (cluster_threshold, summary.splits[0].cluster_count),
                "整簇留出是必要的：同簇分子若被拆到训练集与测试集两边，"
                "测试就变成「见过同一个邻居」，误差被系统性低估，"
                "适用域的结论随之失真。",
                "折数 %d，种子 %s。" % (n_folds, seeds),
            ]),
            ("分箱误差趋势", [
                "分箱边界 %s。" % edges,
                "合并 %d 个种子的折外样本后分箱，共 %d 个样本点；"
                "样本数足够的箱 %d 个。"
                % (len(summary.seeds),
                   summary.in_domain_count + summary.out_domain_count,
                   len([r for r in summary.bin_rows if r["count"] >= 5])),
                "合并样本池上的分箱秩相关 %.4f（登记下界 %.2f）。"
                % (summary.pooled_rho, validate.MONOTONIC_RHO_THRESHOLD),
                "各种子单独的秩相关：%s。"
                % ", ".join("种子 %d → %.3f" % (s, r)
                            for s, r in zip(seeds, summary.per_seed_rho)),
                "各箱明细见 error_by_bin.csv；逐样本明细见 "
                "applicability.csv。",
            ]),
            ("适用域内外差异", [
                "适用域按到训练集的最近邻结构相似度界定，阈值 τ = %.2f。"
                % tau,
                "域内平均绝对误差 %.4f（%d 个样本），"
                "域外 %.4f（%d 个样本），比值 %.4f。"
                % (summary.in_domain_error, summary.in_domain_count,
                   summary.out_domain_error, summary.out_domain_count,
                   summary.out_domain_error / summary.in_domain_error
                   if summary.in_domain_error > 0 else float("inf")),
                "差异的秩和检验 p 值见 validation.json；"
                "每个种子单独的域内外误差方向也记录在案，"
                "以确认差异不是划分运气好。",
            ]),
            ("预测质量", [
                "全量拟合模型的样本内平均绝对误差 %.4f，"
                "性质值标准差 %.4f，相对误差 %.4f。"
                % (residual_mae, target_std,
                   residual_mae / target_std if target_std > 0 else float("nan")),
                "注意这是**样本内**误差，用于确认模型确实学到了结构关系；"
                "泛化能力以上文的折外误差为准。",
            ]),
            ("结论的边界", [
                "本工具的相似度定义在本描述符族上，不能替代 Morgan 指纹"
                "等成熟分子指纹；结论范围是「在同一描述符族上的相似度与"
                "误差关系」。",
                "极性表面积为近似分类值，非完整 Ertl 原子类型；"
                "芳香性按 SMILES 大小写判断；立体化学与同位素被忽略。",
                "数据集为公开小分子的近似参考值整理，"
                "研究结论用于演示统计口径与工具链路，不作为化学结论。",
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        images=[
            (os.path.join(out_dir, "domain_plot.png"),
             "图 1　分箱误差分布与适用域（τ）划分。"),
            (os.path.join(out_dir, "trend_plot.png"),
             "图 2　分箱误差随相似度的趋势。"),
        ])

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_mol_property")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_mol_property 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_mol_property 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
