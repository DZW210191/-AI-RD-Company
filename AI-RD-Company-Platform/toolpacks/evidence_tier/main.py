# -*- coding: utf-8 -*-
"""tool_evidence_tier 工具包入口。

命令行契约（由 packages/adapters/tool_runtime.py 调用）：
    python -m toolpacks.evidence_tier.main --params <params.json> \
        --out <dir> --seed <n>

产出（写入 --out 目录）：
    tier_stats.csv      证据分层统计
    conflicts.csv       冲突案例集与说明
    annotations.csv     双人标注记录
    kappa.csv           一致性（Kappa）统计
    guideline.docx      标注指南（含规则集与层级定义）
    report.docx         系统评价报告
    config.json         参数与判定结果
    validation.json     校验结果条目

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
from toolpacks.evidence_tier import simulate, validate  # noqa: E402

# 缺省的一致性阈值。登记册把阈值列为输入（「一致性阈值：登记值」），
# 缺省取系统评价里的常用下限 0.60，调用方可用参数覆盖。
DEFAULT_KAPPA_THRESHOLD = validate.DEFAULT_KAPPA_THRESHOLD

# 缺省的两位标注者标识。登记册要求「两名独立标注者，身份不同」——
# 标识不同只是最低限度的形式区分，真实场景下应当是两个真实的人。
DEFAULT_ANNOTATOR_A = "annotator_A"
DEFAULT_ANNOTATOR_B = "annotator_B"

# 薄弱环节的判定阈值：主题的最高可用证据层级低于 L3 记为层级薄弱；
# 层级对的最大冲突比例超过该值记为冲突薄弱。
WEAK_TIER_RANK = 2
WEAK_CONFLICT_RATE = 0.30


def _guideline_lines(rules, ruleset_version: str,
                     kappa_threshold: float,
                     annotator_a: str, annotator_b: str) -> list[str]:
    """标注指南正文。这是「标注规则集未成文」这条缺口的直接交付物。"""
    lines = [
        "本指南是 tool_evidence_tier 的等级判定规则集。规则集版本 %s；"
        "版本一变，同一批文献的等级即判定为不同规则下得出，历史标注"
        "不再可比。" % ruleset_version,
        "",
        "一、等级判定流程",
        "1. 对每篇文献逐条打分（下列 T1–T6），得分相加为总分；",
        "2. 按层级下限落级：总分达到某层下限即落入该层（自 L1 向下"
        "取第一个满足的层）；低于 L4 下限的一律记 L5；",
        "3. 逐条得分与判定说明写入文献的 rule_trace，任何人可独立复算。",
        "",
        "二、层级定义与分数下限",
    ]
    for row in simulate.tier_bounds():
        floor = "无下限（兜底层）" if row["min_score"] is None \
            else "总分 ≥ %.2f" % row["min_score"]
        lines.append("%s：%s；%s。" % (row["tier"], floor, row["meaning"]))
    lines.extend(["", "三、逐条规则"])
    for rule in rules:
        lines.append("%s %s（参数 %.2f）：%s" % (rule.rule_id,
                                                rule.description,
                                                rule.parameter,
                                                _rule_detail(rule)))
    lines.extend([
        "",
        "四、结论方向取值",
        "、".join(simulate.LITERATURE_DIRECTIONS) + "。",
        "冲突方向取值：" + "、".join(simulate.CONFLICT_DIRECTIONS) + "。",
        "",
        "五、双人标注与一致性",
        "两位标注者：%s 与 %s，身份不同，各自独立完成标注。"
        % (annotator_a, annotator_b),
        "一致性以 Cohen Kappa 报告（不是一致率）：一致率会被"
        "「碰巧一致」抬高，Kappa 扣掉了这一部分。",
        "登记阈值：Kappa ≥ %.2f。" % kappa_threshold,
        "层级判定与结论方向的一致性分开报告 —— 方向分歧与层级分歧是"
        "两种不同的错误，混在一个数里会掩盖问题。",
        "",
        "六、冲突的判定与方向",
        "冲突单位是同一临床问题内、跨证据层级、结论方向不一致的文献对。",
        "同层级内部不统计冲突（同层级内部本就该一致）。",
        "冲突方向归属高层级一侧：高层级与低层级方向不一致时，方向记在"
        "高层级那一边，这才有指导价值。",
        "每个冲突案例必须列出参与冲突的具体文献编号与各自层级与方向；"
        "只报「有冲突」而不指出是哪几篇，冲突统计无法复核。",
        "",
        "七、薄弱环节的识别",
        "两个维度：（1）层级薄弱 —— 该临床问题上现有最高证据层级低于 "
        "L3，结论建在弱证据上；（2）冲突薄弱 —— 层级对的最大冲突比例"
        "超过 %.2f，结论建在不稳的证据上。每项都带支撑计数。"
        % WEAK_CONFLICT_RATE,
        "",
        "八、边界与免责",
        "本指南的等级判定是**规则化**的，不替代临床专业判断，也不"
        "替代系统评价常用的 GRADE 工具（后者含域外因素如偏倚体量、"
        "间接性、一致性等判断，本规则集只覆盖可由文献属性机械判定的"
        "部分）。",
        "演示文献集为平台自建合成数据，结论方向由生成规则产生，"
        "不构成真实临床证据；临床数据授权尚未取得，工具不代为假定。",
    ])
    return lines


def _rule_detail(rule) -> str:
    """规则的判定口径说明（写进标注指南，可复核）。"""
    details = {
        "T1_design": "按研究设计取分：系统评价/荟萃分析 3.5、随机对照"
                     "试验 2.0、前瞻队列 1.5、回顾队列 1.25、病例对照 "
                     "1.0、横断面 0.75、病例系列 0.5、专家意见与前临床 0。",
        "T2_sample_size": "按样本量分档：≥1000 记 1.0，≥300 记 0.7，"
                          "≥100 记 0.4，其余 0。",
        "T3_blinding": "双盲记 0.5，单盲记 0.25，无盲法记 0。"
                       "非试验设计一律记 0。",
        "T4_followup": "随访 ≥3 年记 0.5，≥1 年记 0.25，其余 0。",
        "T5_outcome_objectivity": "客观结局记 0.5，替代终点记 0.25，"
                                  "主观结局记 0。",
        "T6_bias_risk": "低偏倚风险记 0.5，中等记 0，高记 −0.5。",
    }
    return details.get(rule.rule_id, "")


def run(params: dict, out_dir: str, seed: int) -> tuple[int, list[dict]]:
    """执行一次证据分层、冲突量化与薄弱环节识别。"""
    _common.ensure_dir(out_dir)

    raw_corpus = params.get("literature_refs")
    if raw_corpus is None:
        corpus = simulate.build_demo_corpus()
    else:
        corpus = simulate.validate_corpus(raw_corpus)

    kappa_threshold = float(params.get("kappa_threshold",
                                       DEFAULT_KAPPA_THRESHOLD))
    if not 0.0 < kappa_threshold <= 1.0:
        raise ValueError("一致性阈值必须落在 (0, 1] 内")
    annotator_a = str(params.get("annotator_a") or DEFAULT_ANNOTATOR_A)
    annotator_b = str(params.get("annotator_b") or DEFAULT_ANNOTATOR_B)
    if annotator_a == annotator_b:
        raise ValueError("两名标注者的身份必须不同")
    base_seed = int(params.get("seed", seed))

    # ---- 双人独立标注 ----
    annotation = simulate.run_dual_annotation(
        corpus.literatures, simulate.DEFAULT_RULES, annotator_a, annotator_b)

    # ---- 冲突与分层统计 ----
    conflicts = simulate.build_conflicts(corpus.literatures)
    pair_stats = simulate.tier_pair_statistics(corpus.literatures)
    tier_rows = simulate.tier_statistics(corpus.literatures)
    weak_rows = simulate.weakest_links(corpus.literatures, conflicts,
                                       pair_stats)

    # ---- 配置与摘要 ----
    corpus_hash = corpus.digest()
    ruleset_version = simulate.ruleset_version()
    config_payload = {
        "tool_id": "tool_evidence_tier",
        "corpus": {
            "name": corpus.name,
            "license_note": corpus.license_note,
            "version": corpus.version,
            "version_hash": corpus_hash,
            "n_documents": len(corpus.literatures),
            "n_topics": len({lit.topic for lit in corpus.literatures}),
            "sources": sorted({lit.source for lit in corpus.literatures
                               if lit.source}),
        },
        "ruleset": {
            "version": ruleset_version,
            "rules": [{"rule_id": r.rule_id, "description": r.description,
                       "parameter": float(r.parameter)}
                      for r in simulate.DEFAULT_RULES],
            "tier_bounds": simulate.tier_bounds(),
        },
        "annotators": {"a": annotator_a, "b": annotator_b},
        "kappa_threshold": kappa_threshold,
        "tier_kappa": annotation.tier_kappa,
        "direction_kappa": annotation.direction_kappa,
        "tier_agreement": annotation.tier_agreement,
        "direction_agreement": annotation.direction_agreement,
        "n_tier_disagreements": len(annotation.disagreements),
        "n_conflicts": len(conflicts),
        "n_tier_pairs": len(pair_stats),
        "n_weak_links": len(weak_rows),
        "tier_counts": {row["tier"]: row["n_documents"]
                        for row in tier_rows},
        "conflict_direction_counts": {
            direction: sum(1 for c in conflicts if c.direction == direction)
            for direction in simulate.CONFLICT_DIRECTIONS},
    }
    config_digest = simulate.digest_of(config_payload)
    config_payload["config_digest"] = config_digest

    # 主动篡改文献内容，文献集版本哈希必须随之改变。
    mutated = simulate.Corpus(
        literatures=[simulate.Literature(**vars(lit))
                     for lit in corpus.literatures],
        name=corpus.name, license_note=corpus.license_note,
        version=corpus.version)
    mutated.literatures[0].direction = "unclear" \
        if mutated.literatures[0].direction != "unclear" else "no_difference"
    mutated_hash = mutated.digest()

    # 主动改动一条规则的参数，规则集版本必须随之改变。
    mutated_rules = (simulate.TierRule(
        simulate.DEFAULT_RULES[0].rule_id,
        simulate.DEFAULT_RULES[0].description,
        simulate.DEFAULT_RULES[0].parameter + 1.0,
        simulate.DEFAULT_RULES[0].check),) + simulate.DEFAULT_RULES[1:]
    mutated_ruleset_version = simulate.ruleset_version(mutated_rules)

    # ---- 复现性 ----
    repeat_annotation = simulate.run_dual_annotation(
        corpus.literatures, simulate.DEFAULT_RULES, annotator_a, annotator_b)
    repeat_conflicts = simulate.build_conflicts(corpus.literatures)
    repeat_pair_stats = simulate.tier_pair_statistics(corpus.literatures)
    repeat_tier_rows = simulate.tier_statistics(corpus.literatures)
    repeat_weak = simulate.weakest_links(corpus.literatures,
                                         repeat_conflicts, repeat_pair_stats)
    repeat_payload = dict(config_payload)
    repeat_payload.pop("config_digest", None)
    repeat_payload["tier_kappa"] = repeat_annotation.tier_kappa
    repeat_payload["direction_kappa"] = repeat_annotation.direction_kappa
    repeat_payload["tier_agreement"] = repeat_annotation.tier_agreement
    repeat_payload["direction_agreement"] = \
        repeat_annotation.direction_agreement
    repeat_payload["n_tier_disagreements"] = \
        len(repeat_annotation.disagreements)
    repeat_payload["n_conflicts"] = len(repeat_conflicts)
    repeat_payload["n_tier_pairs"] = len(repeat_pair_stats)
    repeat_payload["n_weak_links"] = len(repeat_weak)
    repeat_payload["tier_counts"] = {row["tier"]: row["n_documents"]
                                     for row in repeat_tier_rows}
    repeat_payload["conflict_direction_counts"] = {
        direction: sum(1 for c in repeat_conflicts
                       if c.direction == direction)
        for direction in simulate.CONFLICT_DIRECTIONS}
    repeat_digest = simulate.digest_of(repeat_payload)

    # ---- 校验 ----
    results = [
        validate.judge_dual_annotation_kappa(annotation, kappa_threshold),
        validate.judge_direction_agreement(annotation, kappa_threshold),
        validate.judge_tier_rules_reviewable(
            corpus.literatures,
            [r.rule_id for r in simulate.DEFAULT_RULES]),
        validate.judge_conflict_direction_traceable(
            conflicts, corpus.literatures, simulate.CONFLICT_DIRECTIONS),
        validate.judge_conflict_rates_valid(pair_stats),
        validate.judge_tier_statistics_complete(corpus.literatures, tier_rows),
        validate.judge_weakest_links_identified(weak_rows),
        validate.judge_corpus_digest_bound(corpus_hash, config_payload,
                                           mutated_hash),
        validate.judge_ruleset_version_bound(
            ruleset_version, config_payload, mutated_ruleset_version),
        validate.judge_reproducibility(config_digest, repeat_digest),
    ]

    # ---- 产物 ----
    _common.write_csv(
        os.path.join(out_dir, "tier_stats.csv"),
        ["tier", "meaning", "n_documents", "n_topics",
         "favours_intervention", "no_difference", "favours_control",
         "unclear", "mean_score"],
        [[row["tier"], row["meaning"], row["n_documents"], row["n_topics"],
          row["favours_intervention"], row["no_difference"],
          row["favours_control"], row["unclear"], row["mean_score"]]
         for row in tier_rows])

    _common.write_csv(
        os.path.join(out_dir, "conflicts.csv"),
        ["conflict_id", "topic", "tier_high", "tier_low", "direction",
         "n_pairs", "high_refs", "low_refs", "high_direction",
         "high_direction_mixed", "low_direction", "low_direction_mixed",
         "member_refs", "member_tiers", "member_directions",
         "description"],
        [[c.conflict_id, c.topic, c.tier_high, c.tier_low, c.direction,
          c.n_pairs, "、".join(c.high_refs), "、".join(c.low_refs),
          c.high_direction, "是" if c.high_direction_mixed else "否",
          c.low_direction, "是" if c.low_direction_mixed else "否",
          "、".join(c.member_refs),
          "、".join(c.member_tiers), "、".join(c.member_directions),
          c.description]
         for c in conflicts])

    _common.write_csv(
        os.path.join(out_dir, "annotations.csv"),
        ["ref_id", "topic", "annotator_id", "tier", "tier_score",
         "direction", "rule_trace", "boundary_note"],
        [[r["ref_id"], r["topic"], r["annotator_id"], r["tier"],
          r["tier_score"], r["direction"], r["rule_trace"],
          r["boundary_note"]]
         for r in annotation.records])

    _common.write_csv(
        os.path.join(out_dir, "kappa.csv"),
        ["scope", "topic", "n_documents", "tier_kappa",
         "direction_kappa", "tier_agreement", "direction_agreement"],
        [["overall", "ALL", len(corpus.literatures),
          annotation.tier_kappa, annotation.direction_kappa,
          annotation.tier_agreement, annotation.direction_agreement]]
        + [["per_topic", row["topic"], row["n_documents"],
            row["tier_kappa"], "", "", ""]
           for row in annotation.per_topic_kappa])

    config = dict(config_payload)
    config["seed"] = base_seed
    config["rng_algorithm"] = "PCG64"
    config["float_mode"] = "IEEE754"
    config["thread_count"] = 1
    config["output_digest"] = config_digest
    _common.write_json(os.path.join(out_dir, "config.json"), config)

    _common.write_docx(
        os.path.join(out_dir, "guideline.docx"),
        "证据等级判定标注指南",
        [("标注指南", _guideline_lines(
            simulate.DEFAULT_RULES, ruleset_version, kappa_threshold,
            annotator_a, annotator_b))])

    _common.write_docx(
        os.path.join(out_dir, "report.docx"),
        "临床证据分层与冲突分析报告",
        [
            ("数据与来源", [
                "文献集名称：%s" % (corpus.name or "未命名"),
                "许可与使用条件：%s"
                % (corpus.license_note or "调用方未声明，工具不代为假定"),
                "文献数 %d，临床问题数 %d。"
                % (len(corpus.literatures),
                   len({lit.topic for lit in corpus.literatures})),
                "文献集版本：%s" % corpus.version,
                "文献集版本哈希：%s" % corpus_hash,
                "网络策略：登记册要求「仅允许经适配器的文献源」。工具"
                "**不发起网络请求** —— 文献由调用方经适配器取回后内联"
                "传入，每篇文献的来源标识原样记入产物。来源标识：%s。"
                % ("、".join(sorted({lit.source for lit in corpus.literatures
                                   if lit.source})) or "调用方未提供"),
                "等级判定规则集版本：%s。规则与阈值表的完整表述见 "
                "guideline.docx。" % ruleset_version,
            ]),
            ("双人标注与一致性", [
                "标注者 %s 与 %s，身份不同，各自独立完成标注。"
                % (annotator_a, annotator_b),
                "层级判定 Cohen Kappa %.4f，登记阈值 %.2f；层级一致率 "
                "%.4f。" % (annotation.tier_kappa, kappa_threshold,
                            annotation.tier_agreement),
                "结论方向 Cohen Kappa %.4f，方向一致率 %.4f。"
                % (annotation.direction_kappa, annotation.direction_agreement),
                "层级判定分歧 %d 处，逐条记录见 annotations.csv 的 "
                "boundary_note 列与 kappa.csv 的逐主题分项。"
                % len(annotation.disagreements),
                "用 Kappa 而不是一致率：一致率会被「碰巧一致」抬高"
                "（两人都把九成文献标成同一档，一致率就有九成，"
                "但这个一致毫无信息），Kappa 扣掉了这一部分。",
            ]),
            ("证据分层统计", [
                "各层文献数：%s。"
                % "、".join("%s %d" % (row["tier"], row["n_documents"])
                           for row in tier_rows if row["tier"] != "ALL"),
                "逐层的结论方向分布见 tier_stats.csv。",
                "方向取值：%s。"
                % "、".join(simulate.LITERATURE_DIRECTIONS),
            ]),
            ("冲突量化", [
                "共识别 %d 个跨层级冲突案例，涉及 %d 个层级对。"
                % (len(conflicts), len(pair_stats)),
                "各层级对的冲突比例（分母为该层级对上的全部跨层级"
                "文献对数）：%s。"
                % ("；".join("%s↔%s %d/%d = %.3f"
                            % (s.tier_high, s.tier_low, s.n_conflict_pairs,
                               s.n_pairs, s.conflict_rate)
                            for s in pair_stats) or "无"),
                "冲突方向分布：%s。"
                % ("、".join("%s %d" % (direction, count) for direction, count
                            in config_payload[
                                "conflict_direction_counts"].items()
                            if count) or "无"),
                "冲突方向归属高层级一侧：高层级与低层级给出不一致方向时，"
                "方向记在高层级那一边 —— 这才有指导价值。",
                "每个冲突案例列出的具体文献编号见 conflicts.csv 的 "
                "member_refs / high_refs / low_refs 列，可逐条复核。",
            ]),
            ("证据链最薄弱的环节", [
                "识别出 %d 个薄弱环节。" % len(weak_rows),
            ] + [
                "主题 %s：%s（最高可用证据 %s 级，文献 %d 篇，"
                "冲突案例 %d 个，层级对最大冲突比例 %.3f）。"
                % (row["topic"], row["weakness_type"], row["highest_tier"],
                   row["n_documents"], row["n_conflict_cases"],
                   row["max_pair_conflict_rate"])
                for row in weak_rows
            ] or ["未识别出薄弱环节。"]),
            ("结论的边界", [
                "等级判定是**规则化**的：每篇文献的 rule_trace 记录逐条"
                "得分与判定说明，任何人可独立复算总分并重落等级。"
                "校验条目 tier_assignment_rules_reviewable 逐一重算并"
                "比对。",
                "本规则集只覆盖可由文献属性机械判定的部分，不替代 GRADE "
                "的域外因素判断（偏倚体量、间接性、一致性、精确性、"
                "发表偏倚）—— 那些需要人工判断，工具不代为假定。",
                "演示文献集为平台自建合成数据：文献属性与结论方向均由"
                "可复算的生成规则产生，**不构成真实临床证据**。"
                "接入经适配器取得的已授权文献时接口不变。",
                "临床数据授权尚未取得，工具不代为假定授权状态。",
            ]),
            ("校验结论", [
                "%s：%s" % (r["criterion"],
                            "通过" if r["status"] == "passed" else "未通过")
                for r in results
            ]),
        ],
        tables=[
            ("表 1　证据分层统计（逐层文献数、主题数与结论方向分布）",
             ["层级", "含义", "文献数", "主题数", "倾向干预", "无差异",
              "倾向对照", "不明确", "平均分"],
             [[row["tier"], row["meaning"], row["n_documents"],
               row["n_topics"], row["favours_intervention"],
               row["no_difference"], row["favours_control"], row["unclear"],
               round(float(row["mean_score"]), 4)]
              for row in tier_rows]),
        ])

    code = _common.write_validation(os.path.join(out_dir, "validation.json"),
                                    results)
    return code, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_evidence_tier")
    parser.add_argument("--params", required=True, help="参数 JSON 文件路径")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--seed", type=int, default=0, help="本次运行随机种子")
    args = parser.parse_args(argv)

    with open(args.params, encoding="utf-8") as fh:
        params = json.load(fh)

    try:
        code, results = run(params, args.out, args.seed)
    except Exception as exc:  # 运行错误：不产出产物，退出码 1
        sys.stderr.write("tool_evidence_tier 执行失败: %s\n" % exc)
        return 1

    failed = [r for r in results if r.get("status") != "passed"]
    sys.stdout.write("tool_evidence_tier 完成，校验条目 %d，未通过 %d\n"
                     % (len(results), len(failed)))
    for r in failed:
        sys.stdout.write("  未通过: %s %s\n"
                         % (r.get("criterion"), r.get("reasons")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
