# -*- coding: utf-8 -*-
"""工具包共用的判据与写出工具。

三个新工具包（定点前端、检索评测、消融评估）的校验结果必须与
tool_comm_sim 同口径，否则阶段 7 的独立复核链路比对不了：

- validation.json 是一个**列表**，每条形如
    {"criterion", "level", "expected", "actual", "status",
     "tolerance_applied", "verdict", "reasons"}
- actual 里只放**比率型**测量（`p_hat`）。阶段 7 的 `extract_measurements`
  只抽 `p_hat`/`ber` 并按 `tolerance_applied.effective` 比对，计数型
  字段（误差个数、样本数）没有登记容差可比，放进去会得出荒谬结论。
- `tolerance_applied.effective` 是判据实际用的容差。

容差口径沿用登记册的相对容差 + 绝对下限：expected 为 1.0 的比率取
相对容差，expected 为 0 的比率取绝对下限。

**绝对下限要按判据取**：相对容差乘以接近 0 的期望值会塌到 0，
那就没有容差了。因此每个判据显式给出自己的绝对下限。
"""
from __future__ import annotations

import csv
import json
import os
from typing import Any

# 复核结论只用 accepted / rework / blocked。
ACCEPTED = "accepted"
REWORK = "rework"

# 登记容差：相对容差与绝对下限。
DEFAULT_RELATIVE = 0.05
DEFAULT_ABS_FLOOR = 1e-3


def write_csv(path: str, header: list[str], rows: list[list[Any]]) -> None:
    """写 CSV。UTF-8 无 BOM，Windows 下 Excel 也能直开。"""
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def write_json(path: str, payload: Any) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)


def write_docx(path: str, title: str,
               sections: list[tuple[str, list[str]]]) -> None:
    """写 DOCX 报告。sections 是 (小节标题, 段落列表) 的序列。

    DOCX 是登记册要求的报告产物类型（工具规格里 outputs 写着 DOCX），
    不能拿 Markdown 顶替 —— 交付时按媒体类型校验，扩展名与内容必须
    一致。

    依赖 python-docx。平台本身的交付包 README 生成已经依赖它，
    工具进程与平台进程用的是同一个解释器，装不上就是平台装不上。
    """
    import docx
    from docx.shared import Pt

    doc = docx.Document()
    style = doc.styles["Normal"]
    style.font.name = "微软雅黑"
    style.font.size = Pt(10.5)

    heading = doc.add_heading(title, level=0)
    for section_title, lines in sections:
        doc.add_heading(section_title, level=1)
        for line in lines:
            doc.add_paragraph(line)
    doc.save(path)


def use_cjk_font() -> None:
    """让 matplotlib 的默认字体能显示中文。

    登记册要求出 PNG 图。图里的中文标题若是方块，图就等于废掉了。
    平台环境是 Windows，微软雅黑基本都在；找不到就退回 DejaVu Sans，
    中文会变方块但不会崩。
    """
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager, rcParams

    for candidate in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
                      "WenQuanYi Micro Hei", "Source Han Sans SC"):
        try:
            path = font_manager.findfont(candidate, fallback_to_default=False)
        except Exception:
            continue
        if path:
            rcParams["font.sans-serif"] = [candidate]
            rcParams["axes.unicode_minus"] = False
            return
    rcParams["axes.unicode_minus"] = False


def write_png(path: str, draw) -> None:
    """写 PNG。draw 接收一个 matplotlib 的 Axes，负责画。

    依赖 matplotlib。登记册把 PNG 列为产出产物类型，工具规格里也
    写着 —— 图不是装饰，缺了图交付物就不完整。
    """
    import matplotlib.pyplot as plt

    use_cjk_font()
    fig, ax = plt.subplots(figsize=(9, 5.5), dpi=140)
    try:
        draw(ax)
        fig.tight_layout()
        fig.savefig(path, format="png")
    finally:
        plt.close(fig)


def judge_ratio(criterion: str, level: str, measured: float, expected: float,
                *, relative: float = DEFAULT_RELATIVE,
                abs_floor: float = DEFAULT_ABS_FLOOR,
                mode: str = "abs",
                reason_text: str = "",
                extra_actual: dict | None = None) -> dict:
    """判定一个比率型测量。

    mode="abs"：|measured - expected| ≤ 容差（实测与期望一致）。
    mode="upper"：measured ≤ expected + 容差（实测不得超过期望，容差给
                  边界留余量）。
    mode="lower"：measured ≥ expected - 容差（实测不得低于期望下界，容差
                  给边界留余量）。用于「差异须显著」「一致性须达阈值」
                  这类下限型判据 —— 它们的期望值不是 1，是登记阈值本身。

    容差取 max(abs_floor, relative * |expected|)。expected 为 0 时
    relative 项为 0，容差完全由 abs_floor 决定 —— 相对容差乘以 0 没有
    意义，必须由绝对下限兜底。

    返回的条目 `actual` 里放 `p_hat`（实测比率）。这是阶段 7 的独立复核
    链路唯一会抽的字段名 —— 换一个名字，复核侧就抽不到测量，比对落空。
    """
    measured = float(measured)
    expected = float(expected)
    tolerance = max(float(abs_floor), float(relative) * abs(expected))
    delta = measured - expected

    if mode == "upper":
        ok = measured <= expected + tolerance
    elif mode == "lower":
        ok = measured >= expected - tolerance
    else:
        ok = abs(delta) <= tolerance

    reasons: list[str] = []
    if not ok:
        reasons.append(reason_text or ("实测比率 %.6g 与期望 %.6g 超出登记容差 %.6g"
                                       % (measured, expected, tolerance)))
    actual: dict[str, Any] = {"p_hat": measured}
    if extra_actual:
        actual.update(extra_actual)
    return {
        "criterion": criterion,
        "level": level,
        "expected": {"p_hat": expected, "mode": mode},
        "actual": actual,
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"abs_floor": float(abs_floor),
                              "relative": float(relative),
                              "effective": tolerance},
        "verdict": ACCEPTED if ok else REWORK,
        "reasons": reasons,
    }


def judge_binary(criterion: str, level: str, ok: bool, reason_text: str,
                 *, detail: dict | None = None) -> dict:
    """判定一个布尔结论（无数值测量）。

    这类条目走阶段 7 的 `compare_binary_results`：两次运行都必须给出
    同样的结论，不一致即失配。
    """
    actual = dict(detail or {})
    actual["passed"] = bool(ok)
    return {
        "criterion": criterion,
        "level": level,
        "expected": {"passed": True},
        "actual": actual,
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"exact": True},
        "verdict": ACCEPTED if ok else REWORK,
        "reasons": [] if ok else [reason_text],
    }


def write_validation(path: str, results: list[dict]) -> int:
    """写 validation.json。返回退出码：0 全部通过，2 有未通过条目。

    validation.json 必须是列表 —— 执行层（tool_runtime._read_validation）
    只认列表，字典会被静默丢弃，产出侧就会「跑完了却没留下校验结果」。
    """
    write_json(path, results)
    failed = [r for r in results if r.get("status") != "passed"]
    return 0 if not failed else 2


def ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)
