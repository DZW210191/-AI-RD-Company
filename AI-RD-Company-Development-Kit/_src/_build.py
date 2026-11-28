# -*- coding: utf-8 -*-
"""Shared docx builder that reuses an existing kit document as a style template."""
import copy, shutil, os
import docx
from docx.shared import Pt, RGBColor, Emu
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(KIT, "02-technical-architecture.docx")

ACCENT = "214E5A"
CODE_BG = "F2F5F7"


def _clear_body(doc):
    body = doc.element.body
    for child in list(body):
        if child.tag == qn('w:sectPr'):
            continue
        body.remove(child)


def _num_id(doc):
    """Create a fresh numbering instance so each list restarts at 1."""
    numbering = doc.part.numbering_part.element
    used = [int(n.get(qn('w:numId'))) for n in numbering.findall(qn('w:num'))]
    new_id = max(used) + 1 if used else 1
    num = OxmlElement('w:num')
    num.set(qn('w:numId'), str(new_id))
    an = OxmlElement('w:abstractNumId')
    an.set(qn('w:val'), '7')
    num.append(an)
    ov = OxmlElement('w:lvlOverride')
    ov.set(qn('w:ilvl'), '0')
    so = OxmlElement('w:startOverride')
    so.set(qn('w:val'), '1')
    ov.append(so)
    num.append(ov)
    numbering.append(num)
    return new_id


class Builder:
    def __init__(self, title, tag, lead=None):
        shutil.copy(TEMPLATE, os.path.join(KIT, "_tmp.docx"))
        self.doc = docx.Document(os.path.join(KIT, "_tmp.docx"))
        _clear_body(self.doc)
        self.t(title, tag, lead)

    # ---- paragraphs -------------------------------------------------
    def t(self, title, tag, lead=None):
        p = self.doc.add_paragraph(title, style='Title')
        p = self.doc.add_paragraph(tag, style='Doc Tag')
        if lead:
            self.p(lead)

    def p(self, text):
        return self.doc.add_paragraph(text, style='Normal')

    def h1(self, text):
        return self.doc.add_paragraph(text, style='Heading 1')

    def h2(self, text):
        return self.doc.add_paragraph(text, style='Heading 2')

    def h3(self, text):
        return self.doc.add_paragraph(text, style='Heading 3')

    def li(self, items):
        nid = _num_id(self.doc)
        for it in items:
            p = self.doc.add_paragraph(it, style='List Number')
            ppr = p._p.get_or_add_pPr()
            npr = ppr.find(qn('w:numPr'))
            if npr is None:
                npr = OxmlElement('w:numPr')
                ppr.append(npr)
            for ch in list(npr):
                npr.remove(ch)
            ilvl = OxmlElement('w:ilvl'); ilvl.set(qn('w:val'), '0')
            numid = OxmlElement('w:numId'); numid.set(qn('w:val'), str(nid))
            npr.append(ilvl); npr.append(numid)

    def bullet(self, items):
        for it in items:
            p = self.doc.add_paragraph(style='Normal')
            ppr = p._p.get_or_add_pPr()
            ind = OxmlElement('w:ind')
            ind.set(qn('w:left'), '340')
            ind.set(qn('w:hanging'), '170')
            ppr.append(ind)
            r = p.add_run("· " + it)

    def prompt(self, text):
        return self.doc.add_paragraph(text, style='Prompt')

    def code(self, text):
        for line in text.split("\n"):
            p = self.doc.add_paragraph(style='Prompt')
            ppr = p._p.get_or_add_pPr()
            shd = OxmlElement('w:shd')
            shd.set(qn('w:val'), 'clear')
            shd.set(qn('w:fill'), CODE_BG)
            ppr.append(shd)
            r = p.add_run(line)
            r.font.name = 'Consolas'
            r._element.rPr.rFonts.set(qn('w:eastAsia'), 'Consolas')
            r.font.size = Pt(8.5)
        return p

    def note(self, text):
        p = self.doc.add_paragraph(style='Normal')
        ppr = p._p.get_or_add_pPr()
        ind = OxmlElement('w:ind')
        ind.set(qn('w:left'), '340')
        ppr.append(ind)
        r = p.add_run(text)
        r.bold = True
        r.font.color.rgb = RGBColor(0x21, 0x4E, 0x5A)
        return p

    # ---- tables -----------------------------------------------------
    def table(self, header, rows, widths=None, fs=9):
        t = self.doc.add_table(rows=1, cols=len(header))
        t.style = 'Normal Table'
        t.autofit = False
        tblPr = t._tbl.tblPr
        layout = OxmlElement('w:tblLayout')
        layout.set(qn('w:type'), 'fixed')
        tblPr.append(layout)
        if widths:
            total = sum(widths)
            usable = 9360
            for r in t.rows:
                for i, c in enumerate(r.cells):
                    c.width = Emu(int(usable * widths[i] / total) * 635)
        # header row
        hr = t.rows[0]
        trPr = hr._tr.get_or_add_trPr()
        trPr.append(OxmlElement('w:cantSplit'))
        trPr.append(OxmlElement('w:tblHeader'))
        for i, txt in enumerate(header):
            c = hr.cells[i]
            _shade(c, ACCENT)
            _set_text(c, txt, 'Table Head')
        for row in rows:
            cells = t.add_row().cells
            for i, val in enumerate(row):
                parts = str(val).split("\n")
                c = cells[i]
                for j, part in enumerate(parts):
                    para = c.paragraphs[0] if j == 0 else c.add_paragraph()
                    para.style = self.doc.styles['Table Body']
                    r = para.add_run(part)
                    r.font.size = Pt(fs)
                    if i == 0 and j == 0:
                        r.bold = True
        if widths:
            for r in t.rows:
                for i, c in enumerate(r.cells):
                    c.width = Emu(int(9360 * widths[i] / sum(widths)) * 635)
        self.doc.add_paragraph(style='Normal')
        return t

    # ---- output -----------------------------------------------------
    def save(self, filename):
        out = os.path.join(KIT, filename)
        self.doc.save(out)
        os.remove(os.path.join(KIT, "_tmp.docx"))
        return out


def _shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement('w:shd')
    shd.set(qn('w:val'), 'clear')
    shd.set(qn('w:fill'), fill)
    tcPr.append(shd)


def _set_text(cell, text, style):
    p = cell.paragraphs[0]
    p.style = style
    p.add_run(text)
