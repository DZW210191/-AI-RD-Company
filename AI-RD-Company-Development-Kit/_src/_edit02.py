# -*- coding: utf-8 -*-
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _edit import *
from docx.oxml.ns import qn
import copy

doc = docx.Document(os.path.join(KIT, "02-technical-architecture.docx"))

# ============================================================
# 02-A: 核心实体与关联 —— 补六类实体
# ============================================================
t = find_table(doc, "实体集合")
t.rows[0].cells[0].paragraphs[0].paragraph_format.space_after = Pt(2)
rows = [
    ["能力与接入", "Tool、ToolVersion、ToolCapability、Lab、LabCapability、CapabilityAvailability、ProjectSettings、Milestone"],
    ["记忆与调度", "MemoryEntry、MemorySource、AgentProfile、DispatchDecision、JobLease；承载记忆分层、写入准入与岗位能力画像"],
]
for row in rows:
    cells = t.add_row().cells
    for i, val in enumerate(row):
        p = cells[i].paragraphs[0]
        p.style = 'Table Body'
        r = p.add_run(val)
        r.font.size = Pt(9)
        if i == 0:
            r.bold = True

n0 = note_para(doc,
    "能力与接入一组承载实验室能力登记：LabCapability 记录学科编号、核心研究问题、支持的输入输出、验证方式与缺口说明；"
    "CapabilityAvailability 记录接入状态（可用、待接入、阻塞）与未就绪原因。地图上的待接入标识与列表视图中的缺口说明均由该组实体驱动，不得由前端硬编码。"
    "ProjectSettings 承载按项目配置的预算、并发上限、最大执行时长与保留归档策略；Milestone 承载截止条件与里程碑。字段语义见 09 第四章。",
    t._tbl)

n1 = note_para(doc,
    "记忆与调度一组承载两条基础设施主线。MemoryEntry 与 MemorySource 对应记忆条目及其来源引用，"
    "承担四层记忆分层、写入准入、召回与失效的字段，规格见 10 记忆模型。"
    "AgentProfile 记录岗位能力画像，DispatchDecision 记录每次派发的候选集、被选者与落选原因，JobLease 记录作业租约代次，规格见 11 智能体调度。",
    n0._p)

n2 = note_para(doc,
    "上表实体名到关系库表名的映射、表结构、索引与约束见 13 数据模型与部署配置。"
    "本表实体集合为封闭清单，13 中 51 张表与本表一一对应，不增不减；"
    "表名、列名、主键前缀与枚举取值以 13 为准，实现不得另行命名。"
    "变更实体须先改 13 的表结构与 06 的契约，再改代码。",
    n1._p)

# ============================================================
# 02-F: 独立记忆与共享知识 —— 指向 10 记忆模型
# ============================================================
p = find_para(doc, "任务上下文为短期记忆", style='Normal')
new_para(doc, 'Normal',
    "记忆分为短期工作记忆、项目经历、长期带来源记忆与共享知识库四层，采用关系库为权威、向量索引为可选派生的混合存储。"
    "写入须通过来源可核验、无冲突未处理、敏感性已分级三项准入检查，任一不通过即拒绝并返回具名错误码，不允许先写后补来源。"
    "记忆条目在任何情况下都不作为事实来源，只能引用已带 source_refs 的条目，禁止把模型生成的推测写为事实或以事实呈现。"
    "条目状态为 active、superseded、expired、retracted 四种，纠正生成新版本并以 supersedes 链接，不就地改写历史。完整规格见 10 记忆模型。",
    p._p)

# ============================================================
# 02-G: 运行适配器 —— 指向 12 研究工具登记册
# ============================================================
p = find_para(doc, "ToolSpec 声明 capability", style='Normal')
new_para(doc, 'Normal',
    "工具统一登记为工具规格，分平台基础设施工具与学科研究工具两层，每项给出输入输出 schema、资源限制、网络策略、复现绑定与验证等级。"
    "availability 为 pending 的工具必须写明缺口说明，且不得被项目调度选用；工具版本升级须重跑准入验证并产生新的验证记录。"
    "登记册见 12 研究工具登记册。",
    p._p)

# ============================================================
# 02-B: 状态与职责 —— 统一复核结论枚举
# ============================================================
p = find_para(doc, "任务开始前满足依赖和权限", style='Normal')
sp = new_para(doc, 'Normal',
    "复核结论的枚举全库统一为 accepted、rework、blocked 三项，表示通过、返工与阻塞。不再使用并行的 pass 表述，"
    "岗位输出契约、复核接口与事件载荷使用同一组取值，见 06 契约。",
    p._p)

# 02-B2: 状态与职责 —— 指向 11 智能体调度
new_para(doc, 'Normal',
    "调度器只回答在什么时候由哪个岗位智能体以什么输入开始做哪一项工作，不判断复核结论、不产生签收决定、不修改验收条件。"
    "派发分硬过滤、软打分与落位三步；无匹配能力候选时任务转为阻塞，任何智能体不得代跑。"
    "产出者不得自签、上下级回避与异环境复算三项独立性约束由服务端强制，人工改派同样不得绕过。调度规格见 11 智能体调度。",
    sp._p)

# ============================================================
# 02-C: 事件信封 —— actor_id 类型前缀 + company_id 说明
# ============================================================
pp = find_para(doc, '"actor_id"', style='Prompt')
for r in pp.runs:
    if 'actor_id' in r.text:
        r.text = r.text.replace('"actor_id": "agent_qa"', '"actor_id": "agent:qa_reviewer"')
        break

p = find_para(doc, "项目内 seq 单调递增", style='Normal')
new_para(doc, 'Normal',
    "actor_id 带身份类型前缀，取值为 user、agent、service、auditor 之一，例如 user:ceo、agent:exec_comm_07、service:run_a1b2c3，"
    "用于区分人类签署、智能体执行、执行器提交与审计访问。company_id 在本平台为常量 org_1，用于未来演进，本期不参与路由、隔离或计费，"
    "平台为单用户自用形态，不实现多租户过滤。完整命名空间规则见 07 主体模型。",
    p._p)

# ============================================================
# 02-D: 执行隔离 —— 认证摘要与令牌固化输入输出
# ============================================================
p = find_para(doc, "工具作业使用独立非特权运行环境", style='Normal')
new_para(doc, 'Normal',
    "认证方案见 07 身份与认证章。人类使用会话凭据，智能体使用由服务端换取的短期工作负载令牌，执行器使用签发给单次运行的服务令牌。"
    "服务令牌在签发时固化本次运行的 input_refs 与 output_scope，使执行器在令牌层面即无法读取未授权输入或写入越界输出，"
    "而不是依赖运行时的路径检查。令牌不进入模型提示、普通日志或事件载荷。",
    p._p)

# ============================================================
# 02-E: 状态迁移与权限矩阵 —— 拆分三张状态机
# ============================================================
t = find_table(doc, "当前状态")

# 重命名表头，明确这是任务状态机；保留原底色与字体格式
for i, txt in enumerate(["任务状态", "动作及发起者", "条件与结果"]):
    c = t.rows[0].cells[i]
    rpr = None
    for r in c.paragraphs[0].runs:
        if rpr is None and r._element.rPr is not None:
            rpr = copy.deepcopy(r._element.rPr)
        r._element.getparent().remove(r._element)
    run = c.paragraphs[0].add_run(txt)
    if rpr is not None:
        run._element.insert(0, rpr)

# 原任务状态表中的 release.ready 行属于发布状态机，从任务状态机移除
for r in list(t.rows):
    if r.cells[0].text.strip() == "release.ready":
        r._tr.getparent().remove(r._tr)

rel_rows = [
    ["draft", "组装发布包，发布负责人", "链接固定的需求版本、产物版本与证据；强制验收项不齐则不得冻结"],
    ["frozen", "复验，总部验证", "按登记容差独立复算全部强制验收项；失败则退回 draft 并生成新版本"],
    ["release.ready", "签收或退回，CEO", "签收绑定冻结版本并记录结果与理由；退回不得改写已冻结内容"],
    ["signed", "归档并通知，总部", "写签收记录与发布通知；产物按保留策略归档"],
]

proj_rows = [
    ["planning", "立项与澄清，CEO", "形成方向与需求版本；验收条件逐条可判定"],
    ["scheduled", "派发与联调，调度器", "任务进入 accepted 后按依赖次序联调；依赖未满足则继续等待"],
    ["integration", "联调验证，总部", "按引用版本集成全部强制产物；发现问题时发起返工或新需求版本"],
    ["pending_signoff", "提交签收，总部", "发布进入 release.ready 且全部强制验收项通过"],
    ["signed", "签收，CEO", "记录签收结果与理由；作废或修改验收条件生成新版本与审批记录"],
    ["archived", "归档，总部", "按项目配置保留与归档；导出审计保留访问权限"],
]

anchor = t._tbl

# 追加：发布状态机（紧接任务状态表）
rel = new_table(doc,
    ["发布状态", "动作及发起者", "条件与结果"],
    rel_rows, anchor, widths=[3, 4, 9])

# 追加：项目状态机
proj = new_table(doc,
    ["项目状态", "动作及发起者", "进入下一状态的条件"],
    proj_rows, rel._tbl, widths=[3, 4, 9])

# 三表之后的说明
note_para(doc,
    "三张状态机彼此独立，不得混用。项目状态描述立项到签收的整体推进；任务状态描述单个任务的执行与复核；发布状态描述交付包的冻结、复验与签署。"
    "任务进入 accepted 后由项目状态决定是否推进联调；发布进入 release.ready 时对应项目状态转为待签收。"
    "每次状态迁移均记录触发者、前置条件与副作用，并以 expected_revision 做乐观并发校验，冲突返回 409。",
    proj._tbl)

# 清理链式插入产生的连续空段落
body = doc.element.body
prev_empty = False
for child in list(body):
    if child.tag == qn('w:p'):
        txt = ''.join(child.itertext()).strip()
        empty = (txt == '')
        if empty and prev_empty:
            body.remove(child)
            continue
        prev_empty = empty
    else:
        prev_empty = False

# 02-H: 并发 故障与保留 —— 指向 13 的迁移与部署
p = find_para(doc, "为每类错误定义重试上限", style='Normal')
new_para(doc, 'Normal',
    "表结构变更一律走迁移脚本，迁移规则、变更分类与兼容窗口见 13。"
    "破坏性变更必须先改 06 契约再改迁移脚本，顺序反了视为契约违规。"
    "部署形态、服务清单、环境变量、启动顺序与健康检查同样见 13；"
    "凭据从部署环境的秘密管理注入，不入库、不进镜像、不进日志。",
    p._p)

save(doc, "02-technical-architecture.docx")
