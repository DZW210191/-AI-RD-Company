# -*- coding: utf-8 -*-
"""tool_retrieval_eval 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.retrieval_eval.main --params <params.json> --out <dir> --seed <n>

产出（写入 --out 目录）：
    metrics.csv           检索指标表
    failure_samples.json  失败样本分析
    citation_check.csv    引用核验逐条结果
    config.json           参数与判定结果
    validation.json       校验结果条目

退出码：0 全部校验通过；2 校验不通过（产物仍然产出）；1 运行错误。

路径约定：语料与标注集的路径相对于仓库根目录（工具子进程的 cwd）。
样例数据在 `toolpacks/retrieval_eval/samples/`。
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
from toolpacks.retrieval_eval import simulate, validate  # noqa: E402

# 样例语料与标注集。相对仓库根目录。
SAMPLE_INDEX = "toolpacks/retrieval_eval/samples/corpus_index.jsonl"
SAMPLE_HOLDOUT = "toolpacks/retrieval_eval/samples/corpus_holdout.jsonl"
SAMPLE_ANNOTATIONS = "toolpacks/retrieval_eval/samples/annotations.jsonl"


def _write_csv(path: str, header, rows) -> None:
    _common.write_csv(path, header, rows)


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次检索评估。返回 (退出码, 校验结果条目列表)。"""
    _common.ensure_dir(out_dir)

    corpus_refs = list(params.get("corpus_refs") or
                       [SAMPLE_INDEX, SAMPLE_HOLDOUT])
    annotation_ref = str(params.get("annotation_ref") or SAMPLE_ANNOTATIONS)
    split = str(params.get("split") or "holdout").lower()
    top_k = int(params.get("top_k") or 5)
    seed = int(params.get("seed", seed))

    if split not in simulate.SPLITS:
        raise ValueError("未登记的数据划分: " + split)
    if top_k < 1 or top_k > 100:
        raise ValueError("top_k 必须在 1 至 100 之间")

    docs = simulate.read_corpus(corpus_refs, _ROOT)
    doc_roles = {d.doc_id: d.role for d in docs}
    queries = simulate.read_annotations(annotation_ref, _ROOT, doc_roles)

    index = simulate.build_index(docs, seed)
    result = simulate.evaluate(index, queries, docs, split, top_k, seed)

    # 同种子复算一次：L1 逐位一致。
    repeat = simulate.evaluate(index, queries, docs, split, top_k, seed)

    doc_text = {d.doc_id: d.text for d in docs}
    index_doc_ids = list(index.doc_ids)
    holdout_doc_ids = [d.doc_id for d in docs if d.role != "index"]

    results = [
        validate.judge_holdout_excluded(index_doc_ids, holdout_doc_ids),
        validate.judge_metrics_reported(result),
        validate.judge_metric_recomputation(result),
        validate.judge_citation_audit(result, doc_text),
        validate.judge_failure_classification(result),
        validate.judge_reproducibility(result.digest, repeat.digest),
    ]

    # ---- 产物写出 ----
    m = result.metrics
    _write_csv(os.path.join(out_dir, "metrics.csv"),
               ["metric", "value"],
               [[k, m[k]] for k in sorted(m)])

    _write_csv(os.path.join(out_dir, "citation_check.csv"),
               ["query_id", "cited_doc_id", "extraction_coverage",
                "citation_in_retrieved", "citation_verifiable",
                "support_sentence"],
               [[c.query_id, c.cited_doc_id, c.extraction_coverage,
                 int(c.citation_in_retrieved), int(c.citation_verifiable),
                 c.citation_support]
                for c in result.cases])

    failures = []
    for c in result.cases:
        if c.failure_class == "ok":
            continue
        failures.append({
            "query_id": c.query_id,
            "split": c.split,
            "failure_class": c.failure_class,
            "retrieved": list(c.retrieved),
            "relevant": list(c.relevant),
            "hits": c.hits,
            "precision": c.precision,
            "recall": c.recall,
            "f1": c.f1,
            "extraction_coverage": c.extraction_coverage,
            "cited_doc_id": c.cited_doc_id,
            "citation_verifiable": c.citation_verifiable,
        })
    _common.write_json(os.path.join(out_dir, "failure_samples.json"), {
        "split": split,
        "n_cases": len(result.cases),
        "n_failures": len(failures),
        "class_counts": dict(sorted(result.failure_classes.items())),
        "class_shares": {k: (v / len(result.cases) if result.cases else 0.0)
                         for k, v in sorted(result.failure_classes.items())},
        "samples": failures,
    })

    config = {
        "tool_id": "tool_retrieval_eval",
        "corpus_refs": corpus_refs,
        "annotation_ref": annotation_ref,
        "split": split,
        "top_k": top_k,
        "seed": seed,
        "rng_algorithm": "PCG64",
        "float_mode": "IEEE754",
        "thread_count": 1,
        "retrieval": "hybrid",
        "lexical_weight": simulate.LEXICAL_WEIGHT,
        "dense_weight": simulate.DENSE_WEIGHT,
        "dense_dim": simulate.DENSE_DIM,
        "n_index_docs": result.n_index_docs,
        "n_holdout_docs": result.n_holdout_docs,
        "metrics": dict(sorted(m.items())),
        "failure_classes": dict(sorted(result.failure_classes.items())),
        "eval_digest": result.digest,
    }
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_retrieval_eval")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_retrieval_eval 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_retrieval_eval 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
