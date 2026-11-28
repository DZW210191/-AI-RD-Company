# -*- coding: utf-8 -*-
"""从 06 文档抽取契约数据，产出 packages/contracts/contract_data.json。

这是契约的唯一权威来源转换器：06 是人类可读规范，contract_data.json 是机器可读基线，
build_contracts.py 由它生成 openapi.yaml、events.yaml、errors.yaml 与客户端类型。
三者必须由同一次构建产出。
"""
import io, os, re, sys, json
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import docx

PLATFORM = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.dirname(PLATFORM)
DOC = os.path.join(KIT, "AI-RD-Company-Development-Kit", "06-api-and-event-contract.docx")
OUT = os.path.join(PLATFORM, "packages", "contracts", "contract_data.json")

doc = docx.Document(DOC)

# ---------- 端点目录 ----------
groups = []
cur = None
for t in doc.tables:
    hdr = [c.text.strip() for c in t.rows[0].cells]
    if hdr[:2] == ["方法与路径", "用途"]:
        items = []
        for r in t.rows[1:]:
            path = r.cells[0].text.strip()
            method, _, p = path.partition(" ")
            items.append({
                "method": method.strip(),
                "path": p.strip(),
                "summary": r.cells[1].text.strip(),
                "key_params": r.cells[2].text.strip(),
                "permission": r.cells[3].text.strip(),
                "source": r.cells[4].text.strip() if len(r.cells) > 4 else "",
            })
        groups.append({"name": cur, "endpoints": items})

# 端点目录按文档顺序出现，但组名在表之间。改用标题顺序重建。
# 文档中每个组先出现 h2 标题再出现表，此处按表的相对顺序 + 已知组名对齐。
GROUP_ORDER = ["项目与指令", "需求 任务与验收", "运行 证据与产物",
               "复核 会议与知识", "记忆", "交付 签收与审计", "调度与工具"]
for g, name in zip(groups, GROUP_ORDER):
    g["name"] = name

# ---------- 端点契约附录 ----------
appendix = {}
body = doc.element.body
from docx.text.paragraph import Paragraph
from docx.table import Table

children = list(body)
cur_path = None
mode = None
i = 0
while i < len(children):
    el = children[i]
    if el.tag.endswith('}p'):
        p = Paragraph(el, doc)
        if p.style.name == "Heading 3" and "/v1/" in p.text:
            cur_path = p.text.strip()
            appendix[cur_path] = {"request": [], "response": []}
            mode = None
        elif cur_path and p.text.startswith("请求字段："):
            mode = "request"
        elif cur_path and p.text.startswith("响应字段"):
            mode = "response"
        elif cur_path and p.text.startswith("请求字段：无请求体"):
            mode = None
    elif el.tag.endswith('}tbl'):
        t = Table(el, doc)
        hdr = [c.text.strip() for c in t.rows[0].cells]
        if hdr == ["字段", "类型", "必填", "约束"] and cur_path and mode:
            rows = []
            for r in t.rows[1:]:
                rows.append({
                    "name": r.cells[0].text.strip(),
                    "type": r.cells[1].text.strip(),
                    "required": r.cells[2].text.strip(),
                    "constraint": r.cells[3].text.strip(),
                })
            appendix[cur_path][mode] = rows
    i += 1

# ---------- 事件目录 ----------
events = []
for t in doc.tables:
    hdr = [c.text.strip() for c in t.rows[0].cells]
    if hdr[:2] == ["事件类型", "触发时机"]:
        for r in t.rows[1:]:
            events.append({
                "type": r.cells[0].text.strip(),
                "trigger": r.cells[1].text.strip(),
                "payload": [x.strip() for x in r.cells[2].text.split("、") if x.strip()],
            })

# ---------- 错误码 ----------
errors = []
for t in doc.tables:
    hdr = [c.text.strip() for c in t.rows[0].cells]
    if hdr[:2] == ["错误码", "HTTP"]:
        for r in t.rows[1:]:
            errors.append({
                "code": r.cells[0].text.strip(),
                "http": int(r.cells[1].text.strip()),
                "meaning": r.cells[2].text.strip(),
                "retryable": r.cells[3].text.strip(),
                "ui_action": r.cells[4].text.strip(),
            })

# ---------- 装配 ----------
flat = []
for g in groups:
    for e in g["endpoints"]:
        key = "%s %s" % (e["method"], e["path"])
        ap = appendix.get(key)
        if ap is None:
            raise SystemExit("附录缺少端点: " + key)
        e["request_fields"] = ap["request"]
        e["response_fields"] = ap["response"]
        flat.append(e)

data = {
    "schema_version": 1,
    "source": "AI-RD-Company-Development-Kit/06-api-and-event-contract.docx",
    "groups": groups,
    "events": events,
    "errors": errors,
}

os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

print("endpoints %d  events %d  errors %d" % (len(flat), len(events), len(errors)))
missing_req = sum(1 for e in flat if not e["request_fields"])
print("无请求体端点 %d" % missing_req)
print("写出", OUT)
