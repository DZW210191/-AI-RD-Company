# -*- coding: utf-8 -*-
"""检索、抽取与引用可核验率评估的校验判据。

照 12 号登记册 tool_retrieval_eval 的四条校验规则落地：

1. 在留出标注集上给出精度、召回与 F1；
2. 引用可核验率逐条抽检；
3. 失败样本分类占比可复核；
4. 留出集不进入索引。

第 1、2 条不是「与某个阈值比大小」，而是**自洽性**判据：评测过程
累加出来的指标，与一份**独立实现**从逐条用例重新数出来的指标必须
一致。两处代码是分开写的 —— 评测侧累加命中数，复算侧从检索列表与相关
文档列表重新数 —— 命中判定写错时复算会暴露。这与「同一个自我累加
的数写两遍」不是一回事，那样的判据恒真。

第 4 条是离散事实：索引里不得出现留出语料的文档 id。

判据的 `actual` 里放比率型测量（`p_hat`），让阶段 7 的独立复核链路
能抽到并比对 —— 计数型不参与比对。
"""
from __future__ import annotations

from toolpacks._common import judge_binary, judge_ratio

from . import simulate

# 自洽性判据的容差。评测侧与复算侧应当逐位一致，给一点浮点余量。
CONSISTENCY_RELATIVE = 0.02
CONSISTENCY_ABS_FLOOR = 1e-3

# 逐条抽检：引用核验结论与独立复算结论不一致的比例上限。
CITATION_AUDIT_RELATIVE = 0.02
CITATION_AUDIT_ABS_FLOOR = 1e-3


def judge_holdout_excluded(index_doc_ids: list[str],
                            holdout_doc_ids: list[str]) -> dict:
    """留出集不进入索引（登记册第四条）。

    离散事实，用布尔判据表达。索引文档 id 集合与留出文档 id 集合不得
    有交集。
    """
    leaked = sorted(set(index_doc_ids) & set(holdout_doc_ids))
    ok = not leaked
    return judge_binary(
        "holdout_excluded_from_index", "L1", ok,
        "留出语料的文档进入了索引：%s" % ", ".join(leaked[:10]),
        detail={"n_index_docs": len(index_doc_ids),
                "n_holdout_docs": len(holdout_doc_ids),
                "leaked_doc_ids": leaked})


def judge_metrics_reported(result) -> dict:
    """在指定划分上给出了精度、召回与 F1（登记册第一条）。

    判据是「给全了且取值合法」，不是「够不够高」—— 登记册没有登记
    质量门槛，指标高低是结论不是缺陷。取值合法指：三个比率都在
    [0, 1]，查询条数与用例条数一致，top_k 与实际一致。
    """
    m = result.metrics or {}
    problems: list[str] = []
    for key in ("precision_at_k", "recall_at_k", "f1_at_k"):
        value = m.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            problems.append("指标 %s 缺失" % key)
        elif not (0.0 <= float(value) <= 1.0):
            problems.append("指标 %s 超出 [0,1]：%r" % (key, value))
    n_queries = m.get("n_queries")
    if not isinstance(n_queries, (int, float)) or int(n_queries or 0) != len(result.cases):
        problems.append("查询条数与用例条数不一致")
    if int(m.get("top_k") or 0) != int(result.top_k or 0):
        problems.append("登记的 top_k 与实际不一致")

    ok = not problems
    return judge_binary(
        "metrics_reported_on_split", "L2", ok,
        "；".join(problems) or "指标缺失或越界",
        detail={"split": result.cases[0].split if result.cases else "",
                "precision_at_k": m.get("precision_at_k"),
                "recall_at_k": m.get("recall_at_k"),
                "f1_at_k": m.get("f1_at_k"),
                "n_queries": m.get("n_queries"),
                "top_k": result.top_k,
                "problems": problems})


def judge_metric_recomputation(result) -> dict:
    """评测指标与独立复算一致（登记册第一条的自洽性部分）。

    `simulate.recompute_metrics` 用另一套代码从逐条用例重新数命中、重新
    算 P/R/F1。这里比对两者的最大相对偏差：偏差为零说明两处逻辑一致；
    偏差不为零说明有一处算错了 —— 无论哪一处，这个指标本身就不可信。

    实测量是「一致度」= 1 − 最大相对偏差，期望 1。
    """
    recomputed = simulate.recompute_metrics(result.cases, result.top_k)
    m = result.metrics or {}
    deviations: list[float] = []
    for key in ("precision_at_k", "recall_at_k", "f1_at_k"):
        a = float(m.get(key) or 0.0)
        b = float(recomputed.get(key) or 0.0)
        if abs(a) < 1e-12 and abs(b) < 1e-12:
            continue
        deviations.append(abs(a - b) / max(abs(a), 1e-12))
    max_dev = max(deviations) if deviations else 0.0
    agreement = 1.0 - min(1.0, max_dev)
    return judge_ratio(
        "metric_recomputation_agreement", "L2", agreement, 1.0,
        relative=CONSISTENCY_RELATIVE, abs_floor=CONSISTENCY_ABS_FLOOR,
        reason_text=("评测指标与独立复算不一致，最大相对偏差 %.6g"
                     % max_dev),
        extra_actual={"max_relative_deviation": max_dev,
                      "evaluated": {k: m.get(k) for k in
                                    ("precision_at_k", "recall_at_k",
                                     "f1_at_k")},
                      "recomputed": recomputed})


def judge_citation_audit(result, doc_by_id: dict[str, str]) -> dict:
    """引用可核验率逐条抽检（登记册第二条）。

    逐条重查：把每条用例登记的支撑句拿到被引文档原文里找，确认它确实
    出自该文档。评测侧登记的 `citation_verifiable` 与这次独立重查不一致
    的比例，就是「抽检没抽准」的部分。

    实测量是「抽检一致度」，期望 1。
    """
    checked = 0
    disagreements: list[dict] = []
    for case in result.cases:
        if not case.citation_support or not case.cited_doc_id:
            continue
        checked += 1
        text = doc_by_id.get(case.cited_doc_id, "")
        verified = case.citation_support in text
        if verified != bool(case.citation_verifiable):
            disagreements.append({
                "query_id": case.query_id,
                "cited_doc_id": case.cited_doc_id,
                "reported_verifiable": bool(case.citation_verifiable),
                "rechecked_verifiable": verified,
            })
    agreement = 1.0 - (len(disagreements) / checked if checked else 0.0)
    return judge_ratio(
        "citation_audit_consistency", "L2", agreement, 1.0,
        relative=CITATION_AUDIT_RELATIVE, abs_floor=CITATION_AUDIT_ABS_FLOOR,
        reason_text=("引用抽检与登记结论不一致：%d/%d 条不符"
                     % (len(disagreements), checked)),
        extra_actual={"n_checked": checked,
                      "n_disagreements": len(disagreements),
                      "disagreements": disagreements[:20],
                      "citation_verifiable_rate":
                          result.metrics.get("citation_verifiable_rate"),
                      "n_cited": result.metrics.get("n_cited")})


def judge_failure_classification(result) -> dict:
    """失败样本分类占比可复核（登记册第三条）。

    两条：分类集合是登记项（不得出现未登记的分类）；各类计数之和等于
    用例总数（不得有漏记或重复计数）。占比可复核就是这两条的等价物 ——
    分母与分子都能对上，占比就能复核。
    """
    counts = dict(result.failure_classes or {})
    unregistered = sorted(set(counts) - set(simulate.FAILURE_CLASSES))
    total = sum(counts.values())
    n_cases = len(result.cases)
    reasons: list[str] = []
    if unregistered:
        reasons.append("出现未登记的失败分类：%s" % ", ".join(unregistered))
    if total != n_cases:
        reasons.append("分类计数之和 %d 与用例总数 %d 不一致" % (total, n_cases))
    ok = not reasons
    return judge_binary(
        "failure_classification_reconcilable", "L2", ok,
        "；".join(reasons),
        detail={"class_counts": counts, "n_cases": n_cases,
                "class_shares": {k: (v / n_cases if n_cases else 0.0)
                                 for k, v in sorted(counts.items())},
                "registered_classes": list(simulate.FAILURE_CLASSES),
                "unregistered_classes": unregistered})


def judge_reproducibility(first_digest: str, second_digest: str) -> dict:
    """同种子两次运行的评测摘要必须完全相同（L1 逐位一致）。"""
    ok = first_digest == second_digest
    return judge_binary(
        "bitwise_identical_reproduction", "L1", ok,
        "同种子两次运行的评测结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
