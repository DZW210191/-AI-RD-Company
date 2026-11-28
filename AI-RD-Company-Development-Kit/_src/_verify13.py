# -*- coding: utf-8 -*-
"""全库一致性校验：枚举、计数、交叉引用、编号。"""
import sys, os, io, glob, re
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import docx

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
files = sorted(glob.glob(os.path.join(KIT, "*.docx")))


def alltext(doc):
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for r in t.rows:
            for c in r.cells:
                parts.append(c.text)
    return "\n".join(parts)


docs = {}
for f in files:
    docs[os.path.basename(f)] = docx.Document(f)

print("=== 1 枚举残留: 平行 pass 表述 ===")
for n, d in docs.items():
    tx = alltext(d)
    for m in re.finditer(r'(?<![a-z_])pass(?![a-z_])', tx):
        seg = tx[max(0, m.start()-50):m.start()+50].replace("\n", "/")
        print("  %s: ...%s..." % (n, seg))
print("  (以上为空即通过)")

print()
print("=== 2 计数一致性 ===")
tx06 = alltext(docs['06-api-and-event-contract.docx'])
tx00 = alltext(docs['00-decision-register.docx'])
tx13 = alltext(docs['13-data-model-and-deployment-spec.docx'])
# 只校验权威计数表述：带「共/全部」限定的端点数、以及类事件/错误码/张表/字段的总数。
# 句中的局部数字（如「扩充 6 个端点」）不是权威计数，一律不校验。
for pat, expect in [(r'(?:共|全部)\s*(\d+)\s*个端点', 84),
                    (r'06 列出的\s*(\d+)\s*个端点', 84),
                    (r'(\d+)\s*类事件', 50),
                    (r'(\d+)\s*个错误码', 35),
                    (r'(\d+)\s*张表', 51),
                    (r'(\d+)\s*个字段', 483)]:
    for n, tx in [('00', tx00), ('06', tx06), ('13', tx13)]:
        for m in re.finditer(pat, tx):
            v = int(m.group(1))
            if v == expect:
                continue
            # 局部增量表述（如「新增 8 类事件与 6 个错误码」）不是权威计数，跳过
            lead = tx[max(0, m.start() - 30):m.start()]
            if any(k in lead for k in ("新增", "扩充", "补登记")):
                continue
            print("  WARN %s: %s = %d (期望 %d)  ctx=%s" % (n, m.group(0), v, expect,
                  tx[max(0,m.start()-30):m.end()+30].replace("\n", "/")))
print("  (以上为空即通过)")

print()
print("=== 3 交叉引用：提到的编号是否存在 ===")
nums = set()
for n in docs:
    m = re.match(r'(\d\d[b]?)', n)
    if m:
        nums.add(m.group(1))
print("  存在的文档编号:", sorted(nums))
missing = {}
for n, d in docs.items():
    tx = alltext(d)
    refs = set(re.findall(r'(?<![0-9A-Za-z])(0[0-9]|1[0-3])(?:[ 　]*(?:文档|章|节))?', tx))
    # 只取明确的文档引用形式
    refs2 = set(re.findall(r'(?:见|指向|参见|见 0|对应)\s*(\d\d)\b(?!\d)', tx))
    bad = sorted(r for r in refs2 if r not in nums)
    if bad:
        missing[n] = bad
for n, bad in missing.items():
    print("  WARN %s 引用了不存在的文档编号: %s" % (n, bad))
if not missing:
    print("  (无失效引用)")

print()
print("=== 4 13 表结构与 02 实体一致性 ===")
tx02 = alltext(docs['02-technical-architecture.docx'])
import _db_schema as DB
tables = []
for g, tabs in DB.TABLES:
    tables += [t[0] for t in tabs]
print("  13 的表数:", len(tables))
ents = re.findall(r'(?:Organization|Department|Agent|Role|Membership|ModelProfile|Project|Direction|'
                  r'RequirementVersion|AcceptanceCriterion|Task|TaskDependency|Job|Run|ToolInvocation|'
                  r'ModelInvocation|Evidence|Artifact|ArtifactVersion|Thread|Message|Meeting|Decision|'
                  r'ActionItem|KnowledgeSource|Citation|MemoryEntry|Approval|Review|TestResult|Release|'
                  r'ReleaseItem|Signoff|Event|AuditEntry|Outbox|Tool|ToolVersion|ToolCapability|Lab|'
                  r'LabCapability|CapabilityAvailability|ProjectSettings|Milestone|MemorySource|'
                  r'AgentProfile|DispatchDecision|JobLease)\b', tx02)
uniq = sorted(set(ents))
print("  02 实体数(去重):", len(uniq))
missing_in_13 = []
for e in uniq:
    snake = re.sub(r'(?<!^)(?=[A-Z])', '_', e).lower()
    if snake not in tables:
        missing_in_13.append((e, snake))
print("  02 有但 13 无对应表:", missing_in_13 if missing_in_13 else "无")

print()
print("=== 5 06 端点目录与附录一致性 ===")
d06 = docs['06-api-and-event-contract.docx']
dir_paths = []
for t in d06.tables:
    hdr = [c.text for c in t.rows[0].cells]
    if hdr[:2] == ['方法与路径', '用途']:
        for r in t.rows[1:]:
            dir_paths.append(r.cells[0].text.strip())
app_paths = [p.text.strip() for p in d06.paragraphs
             if p.style.name == 'Heading 3' and '/v1/' in p.text]
print("  端点目录:", len(dir_paths), " 附录:", len(app_paths))
print("  仅目录有:", sorted(set(dir_paths) - set(app_paths)))
print("  仅附录有:", sorted(set(app_paths) - set(dir_paths)))
# 附录响应表数
resp_tables = sum(1 for t in d06.tables
                  if [c.text for c in t.rows[0].cells] == ['字段', '类型', '必填', '约束'])
print("  字段表总数:", resp_tables)

print()
print("=== 6 关键常量出现分布 ===")
for kw in ["accepted", "rework", "blocked", "org_1", "image_digest",
           "toolchain_lock_sha256", "Wilson", "pending", "10 记忆模型",
           "11 智能体调度", "12 研究工具登记册", "13 数据模型"]:
    row = []
    for n in sorted(docs):
        c = alltext(docs[n]).count(kw)
        if c:
            row.append("%s:%d" % (n[:2], c))
    print("  %-22s %s" % (kw, "  ".join(row)))
