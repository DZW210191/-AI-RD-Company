# -*- coding: utf-8 -*-
"""02 补丁：ToolInvocation 并入 Run 表说明；实体清单与 13 表的对应表述改为可核验口径。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _edit import *

doc = docx.Document(os.path.join(KIT, "02-technical-architecture.docx"))

# ============================================================
# 02-I: 核心实体表 —— 运行证据行去掉无对应表的 ToolInvocation
# ============================================================
t = find_table(doc, "实体集合")
fixed = False
for r in t.rows:
    c = r.cells[1]
    if "ToolInvocation" in c.text:
        for p in c.paragraphs:
            if "ToolInvocation" in p.text:
                for run in p.runs:
                    if "ToolInvocation" in run.text:
                        run.text = run.text.replace("ToolInvocation、", "")
                        fixed = True
assert fixed, "未找到 ToolInvocation 单元格"

# ============================================================
# 02-J: 实体到表的映射说明 —— 工具调用记录落在 Run 表
# ============================================================
p = find_para(doc, "上表实体名到关系库表名的映射", style='Normal')
new_para(doc, 'Normal',
    "工具调用记录不单独设表，统一落在 Run 运行记录表内，由 tool_id、tool_version、runtime_digest、"
    "exit_code、failure_reason 与 retryable 字段承载一次工具调用的完整语义，"
    "因此核心实体清单中不单列工具调用实体。模型调用另有 ModelInvocation 表，与工具调用分开记录。",
    p._p)

# ============================================================
# 02-K: 修正封闭清单表述 —— 13 的 51 张表并非与核心实体一一对应
# ============================================================
p = find_para(doc, "本表实体集合为封闭清单", style='Normal')
for run in p.runs:
    run.text = run.text.replace(
        "本表实体集合为封闭清单，13 中 51 张表与本表一一对应，不增不减；",
        "本表实体集合为核心业务实体的封闭清单，不增不减；13 中 51 张表在此基础上另含澄清项、"
        "学科登记、会议发言记录与验收项关联等明细表，属一对多的展开，不另在本表重复登记；")

save(doc, "02-technical-architecture.docx")
