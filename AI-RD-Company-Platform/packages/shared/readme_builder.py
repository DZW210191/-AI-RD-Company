# -*- coding: utf-8 -*-
"""交付包 README.docx 生成。

04 文档要求 README.docx 说明「打开方式、运行流程和验证范围」，
并与 manifest.json 一同放在包根。它由结构化数据生成，不依赖外部模板，
因此在任何环境都能重现同一份文档。
"""
from __future__ import annotations

import io

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

from packages.shared.core import iso, now


def _set_cn_font(run, name: str = "微软雅黑", size: float = 10.5) -> None:
    run.font.name = name
    run.font.size = Pt(size)
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia",
        name)


def build_readme(*, release_id: str, requirement_version: str, target_os: str,
                 entries: list[dict], toolchain: dict, tests: list[dict],
                 known_issues: list[str], verification_notes: str = "",
                 title: str = "AI 研发公司交付包") -> bytes:
    """生成 README.docx 的字节内容。"""
    doc = docx.Document()
    style = doc.styles["Normal"]
    style.font.name = "微软雅黑"
    style.font.size = Pt(10.5)

    h = doc.add_heading(title, level=0)
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p = doc.add_paragraph()
    _set_cn_font(p.add_run("交付版本 %s ｜ 需求版本 %s ｜ 目标环境 %s" % (
        release_id, requirement_version, target_os)))

    doc.add_heading("一 打开方式", level=1)
    doc.add_paragraph(
        "本包为 ZIP 冻结文件。解压后根目录含 README.docx（本文档）与 "
        "manifest.json（清单）。其余目录按下列角色归置："
        "report 为研究报告与图表，design 为原生设计与预览，src 为源代码与"
        "依赖锁文件，data 为数据、参数与结果，tests 为验收矩阵与复验说明。")
    table = doc.add_table(rows=1, cols=4)
    table.style = "Table Grid"
    for i, head in enumerate(["目录", "角色", "打开方式", "说明"]):
        cell = table.rows[0].cells[i]
        cell.text = head
        for run in cell.paragraphs[0].runs:
            _set_cn_font(run, size=9.5)
    dir_roles = {
        "report": ("report", "文档阅读器"),
        "design": ("design / preview", "原生软件或图像查看器"),
        "src": ("source / lock", "文本编辑器 / 集成开发环境"),
        "data": ("data", "电子表格或文本编辑器"),
        "tests": ("test / log", "文本编辑器"),
    }
    for name, (role, opener) in dir_roles.items():
        row = table.add_row().cells
        for i, value in enumerate([name, role, opener, "见 manifest.json 的 entries"]):
            row[i].text = value
            for run in row[i].paragraphs[0].runs:
                _set_cn_font(run, size=9.5)

    doc.add_heading("二 运行流程", level=1)
    doc.add_paragraph(
        "复验方按 manifest.json 的 toolchain 字段重建与执行方一致的环境：")
    for line in [
        "1. 核对包外记录的 ZIP 哈希与 manifest.json 的 release_id 一致。",
        "2. 按 toolchain.image_digest 拉取镜像，按 toolchain.toolchain_lock_sha256 "
        "校验 src 下的依赖锁文件。",
        "3. 按 toolchain.rng_algorithm 与 toolchain.seed 运行 src 内的执行脚本。",
        "4. 用 data 下的参数与结果按 tests 内的验收矩阵逐项复算。",
    ]:
        doc.add_paragraph(line)

    doc.add_heading("三 验证范围", level=1)
    if tests:
        table = doc.add_table(rows=1, cols=4)
        table.style = "Table Grid"
        for i, head in enumerate(["验收项", "期望", "实测", "结论"]):
            cell = table.rows[0].cells[i]
            cell.text = head
            for run in cell.paragraphs[0].runs:
                _set_cn_font(run, size=9.5)
        for t in tests:
            row = table.add_row().cells
            values = [str(t.get("criterion_id", "")), str(t.get("expected", "")),
                      str(t.get("actual", "")), str(t.get("status", ""))]
            for i, value in enumerate(values):
                row[i].text = value
                for run in row[i].paragraphs[0].runs:
                    _set_cn_font(run, size=9.5)
    else:
        doc.add_paragraph("本包未附逐项验收结果，验收矩阵见 tests 目录。")

    if verification_notes:
        doc.add_heading("四 复验说明", level=1)
        doc.add_paragraph(verification_notes)

    doc.add_heading("遗留限制", level=1)
    if known_issues:
        for issue in known_issues:
            doc.add_paragraph("· " + issue)
    else:
        doc.add_paragraph("无。")

    doc.add_heading("版本信息", level=1)
    p = doc.add_paragraph()
    _set_cn_font(p.add_run(
        "生成时间 %s ｜ 复现绑定：rng_algorithm=%s，seed=%s，image_digest=%s，"
        "thread_count=%s，float_mode=%s" % (
            iso(now()), toolchain.get("rng_algorithm", ""),
            toolchain.get("seed", ""), toolchain.get("image_digest", ""),
            toolchain.get("thread_count", ""), toolchain.get("float_mode", ""))))

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
