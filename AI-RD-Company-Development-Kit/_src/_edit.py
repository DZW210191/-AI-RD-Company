# -*- coding: utf-8 -*-
"""In-place surgical edits to the five original kit documents."""
import copy, os, sys
import docx
from docx.shared import Pt, RGBColor, Emu
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACCENT = "214E5A"


def find_para(doc, needle, style=None):
    for p in doc.paragraphs:
        if needle in p.text and (style is None or p.style.name == style):
            return p
    raise KeyError("paragraph not found: " + needle)


def find_table(doc, header_cell):
    for t in doc.tables:
        if t.rows[0].cells[0].text.strip() == header_cell:
            return t
    raise KeyError("table not found: " + header_cell)


def new_para(doc, style, text, after_el):
    """Create a paragraph element and insert it after `after_el`."""
    p = doc.add_paragraph(text, style=style)
    body = doc.element.body
    body.remove(p._p)
    after_el.addnext(p._p)
    return p


def new_table(doc, header, rows, after_el, widths=None, fs=9):
    t = doc.add_table(rows=1, cols=len(header))
    t.style = 'Normal Table'
    t.autofit = False
    layout = OxmlElement('w:tblLayout')
    layout.set(qn('w:type'), 'fixed')
    t._tbl.tblPr.append(layout)
    hr = t.rows[0]
    trPr = hr._tr.get_or_add_trPr()
    trPr.append(OxmlElement('w:cantSplit'))
    trPr.append(OxmlElement('w:tblHeader'))
    for i, txt in enumerate(header):
        c = hr.cells[i]
        tcPr = c._tc.get_or_add_tcPr()
        shd = OxmlElement('w:shd')
        shd.set(qn('w:val'), 'clear')
        shd.set(qn('w:fill'), ACCENT)
        tcPr.append(shd)
        p = c.paragraphs[0]
        p.style = 'Table Head'
        p.add_run(txt)
    for row in rows:
        cells = t.add_row().cells
        for i, val in enumerate(row):
            for j, part in enumerate(str(val).split("\n")):
                para = cells[i].paragraphs[0] if j == 0 else cells[i].add_paragraph()
                para.style = 'Table Body'
                r = para.add_run(part)
                r.font.size = Pt(fs)
                if i == 0 and j == 0:
                    r.bold = True
    if widths:
        for r in t.rows:
            for i, c in enumerate(r.cells):
                c.width = Emu(int(9360 * widths[i] / sum(widths)) * 635)
    # move into position
    body = doc.element.body
    body.remove(t._tbl)
    after_el.addnext(t._tbl)
    # trailing spacer paragraph, matching original doc convention
    sp = doc.add_paragraph(style='Normal')
    body.remove(sp._p)
    t._tbl.addnext(sp._p)
    return t


def append_to_para(p, text):
    """Append a run to an existing paragraph."""
    p.add_run(text)
    return p


def note_para(doc, text, after_el):
    p = doc.add_paragraph(style='Normal')
    ppr = p._p.get_or_add_pPr()
    ind = OxmlElement('w:ind')
    ind.set(qn('w:left'), '340')
    ppr.append(ind)
    r = p.add_run(text)
    r.bold = True
    r.font.color.rgb = RGBColor(0x21, 0x4E, 0x5A)
    body = doc.element.body
    body.remove(p._p)
    after_el.addnext(p._p)
    return p


def save(doc, name):
    doc.save(os.path.join(KIT, name))
    print("updated", name)
