# -*- coding: utf-8 -*-
import sys, os, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import docx
from docx.oxml.ns import qn
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
name = sys.argv[1]
doc = docx.Document(os.path.join(KIT, name))
body = doc.element.body
ti = 0
for child in body:
    if child.tag == qn('w:p'):
        for p in doc.paragraphs:
            if p._p is child:
                st = p.style.name
                print("[P|%s] %s" % (st, p.text))
                break
    elif child.tag == qn('w:tbl'):
        t = doc.tables[ti]; ti += 1
        print("[TABLE %d] hdr=%s" % (ti, [c.text for c in t.rows[0].cells]))
        for r in t.rows[1:]:
            print("    | " + " || ".join(c.text.replace("\n"," / ") for c in r.cells))
