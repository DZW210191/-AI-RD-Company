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

# WordprocessingML 命名空间前缀，写 eastAsia 属性时必须带。
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# 中文字体候选。Windows 开发机与 Linux 镜像上的字体名不同，
# DOCX 里必须填**目标平台上真实存在**的字体名 —— Word 找不到该字体
# 就退回系统默认，中文可能变方块。
CJK_FONT_CANDIDATES = ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
                       "WenQuanYi Micro Hei", "Source Han Sans SC")

# 候选族名 → Word 认得的字体名。Windows 上「微软雅黑」的英文族名是
# Microsoft YaHei，但 Word 匹配的是本地化名；matplotlib 那边用英文
# 族名找文件，DOCX 这边用 Word 名写进 rFonts。
DOCX_FONT_NAMES = {
    "Microsoft YaHei": "微软雅黑",
    "SimHei": "黑体",
    "Noto Sans CJK SC": "Noto Sans CJK SC",
    "WenQuanYi Micro Hei": "WenQuanYi Micro Hei",
    "Source Han Sans SC": "Source Han Sans SC",
}
DOCX_FONT_FALLBACK = "微软雅黑"


def write_csv(path: str, header: list[str], rows: list[list[Any]]) -> None:
    """写 CSV。UTF-8 无 BOM，Windows 下 Excel 也能直开。"""
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def write_json(path: str, payload: Any) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)


def detect_cjk_font_family() -> str | None:
    """探测本机可用的中文字体族名。

    返回 matplotlib 认得的族名（英文，如 "Microsoft YaHei"），或
    None。找不到时调用方应退回 DOCX_FONT_FALLBACK，而不是崩掉 ——
    报告总要出得来。
    """
    try:
        from matplotlib import font_manager
    except Exception:
        return None
    for candidate in CJK_FONT_CANDIDATES:
        try:
            path = font_manager.findfont(candidate, fallback_to_default=False)
        except Exception:
            continue
        if path:
            return candidate
    return None


def docx_cjk_font_name() -> str:
    """本机上 DOCX 该填的中文字体名。

    字体族名 → Word 字体名的映射见 DOCX_FONT_NAMES。探测不到就用
    兜底名「微软雅黑」—— Windows 上一定存在。
    """
    family = detect_cjk_font_family()
    if family is None:
        return DOCX_FONT_FALLBACK
    return DOCX_FONT_NAMES.get(family, family)


def write_docx(path: str, title: str,
               sections: list[tuple[str, list[str]]],
               *, images: list[tuple[str, str]] | None = None,
               tables: list[tuple[str, list[str], list[list[Any]]]] | None = None
               ) -> None:
    """写 DOCX 报告。sections 是 (小节标题, 段落列表) 的序列。

    DOCX 是登记册要求的报告产物类型（工具规格里 outputs 写着 DOCX），
    不能拿 Markdown 顶替 —— 交付时按媒体类型校验，扩展名与内容必须
    一致。

    images 是 (图片路径, 图注) 的序列，插在**全部小节之后**；tables 是
    (表标题, 表头行, 数据行) 的序列，同样跟在后面。两者都是可选的 ——
    早期工具包只写段落，签名保持向后兼容。

    为什么必须嵌图：各工具包都产出 PNG 图（场分布、阻抗曲线、帕累托
    前沿……），但图只作为独立产物落盘，从未进报告。CEO 拿到的报告
    正文写着「见 field.png」，图却躺在包的数据目录里 —— 交付物残缺。
    报告引用了图，图就得在报告里。

    依赖 python-docx。平台本身的交付包 README 生成已经依赖它，
    工具进程与平台进程用的是同一个解释器，装不上就是平台装不上。
    """
    import docx
    from docx.shared import Inches, Pt

    font_name = docx_cjk_font_name()

    doc = docx.Document()
    style = doc.styles["Normal"]
    style.font.name = font_name
    style.font.size = Pt(10.5)
    # 只设 style.font.name 是不够的：Word 对中日韩字形走 rFonts 的
    # eastAsia 属性，缺了它中文会退回默认字体。
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(_W_NS + "eastAsia", font_name)

    doc.add_heading(title, level=0)
    for section_title, lines in sections:
        doc.add_heading(section_title, level=1)
        for line in lines:
            doc.add_paragraph(line)

    for image_path, caption in (images or []):
        if not os.path.exists(image_path):
            # 图没了不能静默跳过 —— 报告里会引用它，缺图比缺段更糟。
            raise FileNotFoundError("报告引用的图片不存在: %s" % image_path)
        doc.add_picture(image_path, width=Inches(6.0))
        if caption:
            doc.add_paragraph(caption)

    for table_title, header, rows in (tables or []):
        if table_title:
            doc.add_paragraph(table_title)
        table = doc.add_table(rows=1, cols=len(header))
        try:
            table.style = "Table Grid"
        except KeyError:
            # 模板里没有 Table Grid 样式时退回无样式表格，
            # 内容仍完整，不因装饰缺失而丢数据。
            pass
        for idx, name in enumerate(header):
            table.rows[0].cells[idx].text = str(name)
        for row in rows:
            cells = table.add_row().cells
            for idx, value in enumerate(row):
                cells[idx].text = "" if value is None else str(value)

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

    family = detect_cjk_font_family()
    if family:
        rcParams["font.sans-serif"] = [family]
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
