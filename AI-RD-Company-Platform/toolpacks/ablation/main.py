# -*- coding: utf-8 -*-
"""tool_ablation 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.ablation.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    ablation_table.csv       消融结果表
    metric_distribution.csv  指标分布
    effect_sizes.csv         效应量与显著性
    config.yaml              数据版本与配置
    validation.json          校验结果条目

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

from toolpacks import _common  # noqa: E402
from toolpacks.ablation import simulate, validate  # noqa: E402

# 样例数据集。相对仓库根目录。
SAMPLE_DATASET = "toolpacks/ablation/samples/dataset.jsonl"

# 默认特征组与模型族。参数里给了就以参数为准。
DEFAULT_FEATURE_GROUPS = [
    {"name": "spectral", "features": ["spec_f1", "spec_f2", "spec_f3"]},
    {"name": "temporal", "features": ["temp_rms", "temp_peak", "temp_zcr"]},
    {"name": "statistical", "features": ["stat_skew", "stat_kurt"]},
]
DEFAULT_MODEL_FAMILIES = ["logistic", "ridge", "knn", "majority"]


def _write_csv(path: str, header, rows) -> None:
    _common.write_csv(path, header, rows)


def _write_yaml(path: str, payload: dict) -> None:
    """写 YAML。优先用 PyYAML；没有就退化成 JSON 语法（JSON 是 YAML 的子集）。"""
    try:
        import yaml
        text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=True)
    except ImportError:
        text = json.dumps(payload, ensure_ascii=False, indent=2,
                          sort_keys=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次消融评估。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    dataset_ref = str(params.get("dataset_ref") or SAMPLE_DATASET)
    feature_groups = params.get("feature_groups") or DEFAULT_FEATURE_GROUPS
    model_families = list(params.get("model_families") or DEFAULT_MODEL_FAMILIES)
    n_folds = int(params.get("n_folds") or 5)
    n_seeds = int(params.get("n_seeds") or 5)
    split_strategy = str(params.get("split_strategy")
                         or "stratified_kfold").lower()
    seed = int(params.get("seed", seed))

    dataset = simulate.read_dataset(dataset_ref, _ROOT)
    groups = simulate.validate_feature_groups(feature_groups, dataset.features)
    result = simulate.run_ablation(dataset, groups, model_families, n_folds,
                                   n_seeds, split_strategy, seed)

    # 同种子复算一次：L1 逐位一致。
    repeat = simulate.run_ablation(dataset, groups, model_families, n_folds,
                                   n_seeds, split_strategy, seed)

    results = [
        validate.judge_repetition_design(result),
        validate.judge_effect_and_significance_reported(result),
        validate.judge_dataset_version_bound(result, dataset.digest),
        validate.judge_no_leakage(result, dataset.labels, seed),
        validate.judge_cell_means_recomputation(result),
        validate.judge_significance_conclusion_stable(result),
        validate.judge_reproducibility(result.digest, repeat.digest),
    ]

    # ---- 产物写出 ----
    _write_csv(os.path.join(out_dir, "ablation_table.csv"),
               ["model_family", "feature_group", "full_accuracy",
                "ablated_accuracy", "mean_delta", "std_delta", "n_pairs"],
               [[c.model_family, c.feature_group, c.full_mean,
                 c.ablated_mean, c.mean_delta, c.std_delta, c.n_pairs]
                for c in result.cells])

    _write_csv(os.path.join(out_dir, "metric_distribution.csv"),
               ["model_family", "seed", "fold", "feature_group",
                "full_accuracy", "ablated_accuracy", "delta",
                "n_train", "n_test"],
               [[r.model_family, r.seed, r.fold, r.feature_group,
                 r.full_accuracy, r.ablated_accuracy, r.delta,
                 r.n_train, r.n_test] for r in result.repeats])

    _write_csv(os.path.join(out_dir, "effect_sizes.csv"),
               ["model_family", "feature_group", "effect_size_dz",
                "t_stat", "p_value", "alpha", "significant", "n_pairs"],
               [[c.model_family, c.feature_group, c.effect_size, c.t_stat,
                 c.p_value, simulate.ALPHA, int(c.significant), c.n_pairs]
                for c in result.cells])

    _write_yaml(os.path.join(out_dir, "config.yaml"), {
        "tool_id": "tool_ablation",
        "dataset_ref": dataset_ref,
        "dataset_digest": dataset.digest,
        "dataset_path": dataset.path,
        "n_samples": len(dataset.ids),
        "features": list(dataset.features),
        "feature_groups": groups,
        "model_families": model_families,
        "n_folds": n_folds,
        "n_seeds": n_seeds,
        "split_strategy": split_strategy,
        "seed": seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "alpha": simulate.ALPHA,
        "model_family_scores": result.model_family_scores,
        "metrics": dict(sorted(result.metrics.items())),
        "result_digest": result.digest,
    })

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_ablation")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_ablation 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_ablation 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
