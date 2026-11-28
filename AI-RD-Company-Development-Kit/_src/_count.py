# -*- coding: utf-8 -*-
import sys, os, io, re
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import docx
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
d = docx.Document(os.path.join(KIT, '06-api-and-event-contract.docx'))
# endpoint tables are those whose header starts with 方法与路径
eps = []
evs = []
errs = []
for t in d.tables:
    h = [c.text.strip() for c in t.rows[0].cells]
    if h and h[0] == '方法与路径':
        for r in t.rows[1:]:
            eps.append(r.cells[0].text.strip())
    if h and h[0] == '事件类型':
        for r in t.rows[1:]:
            evs.append(r.cells[0].text.strip())
    if h and h[0] == '错误码':
        for r in t.rows[1:]:
            errs.append(r.cells[0].text.strip())
print("端点数 =", len(eps))
print("事件数 =", len(evs))
print("错误码数 =", len(errs))
print("--- 端点 ---")
for e in eps: print("   ", e)
