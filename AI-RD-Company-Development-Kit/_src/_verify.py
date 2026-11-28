# -*- coding: utf-8 -*-
import sys, os, io, glob, re
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import docx
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def alltext(doc):
    parts = []
    for p in doc.paragraphs:
        parts.append(p.text)
    for t in doc.tables:
        for r in t.rows:
            for c in r.cells:
                parts.append(c.text)
    return "\n".join(parts)

files = sorted(glob.glob(os.path.join(KIT, "*.docx")))
print("=== 文件完整性 ===")
for f in files:
    n = os.path.basename(f)
    try:
        d = docx.Document(f)
        print("  OK  %-45s 段=%3d 表=%2d" % (n, len(d.paragraphs), len(d.tables)))
    except Exception as e:
        print("  ERR %-45s %s" % (n, e))

print()
print("=== 枚举一致性: pass 残留 ===")
for f in files:
    d = docx.Document(f)
    tx = alltext(d)
    hits = []
    for m in re.finditer(r'\bpass\b', tx):
        hits.append(tx[max(0,m.start()-40):m.start()+40].replace("\n","/"))
    if hits:
        print("  %s: %d 处" % (os.path.basename(f), len(hits)))
        for h in hits:
            print("      ...%s..." % h)

print()
print("=== 关键枚举出现分布 ===")
for kw in ["accepted", "rework", "blocked", "user:", "agent:", "service:", "auditor:", "org_1", "L1", "L2", "L3", "Wilson", "image_digest", "toolchain_lock_sha256", "03b", "08", "09"]:
    row = []
    for f in files:
        d = docx.Document(f)
        tx = alltext(d)
        row.append("%s:%d" % (os.path.basename(f)[:2], tx.count(kw)))
    print("  %-24s %s" % (kw, "  ".join(row)))
