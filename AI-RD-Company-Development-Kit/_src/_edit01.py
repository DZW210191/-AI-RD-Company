# -*- coding: utf-8 -*-
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _edit import *

doc = docx.Document(os.path.join(KIT, "01-product-organization.docx"))

# --- 01-A: 组织架构与职责 —— 单用户自用形态说明 ---
p = find_para(doc, "采购或新增仪器、仿真插件、授权数据时", style='Normal')
note_para(doc,
    "平台为单用户自用形态，使用者一人同时担任需求提出者、CEO 与最终签收人。组织结构的作用是承载学科能力分工与责任归属，而非权限隔离边界；"
    "跨部门协作不设障碍，但跨项目与跨能力域的访问隔离仍然生效。研究诚信不依赖人际制约，由服务端强制的独立性控制保障，见 07 第五章。",
    p._p)

# --- 01-B: 岗位与汇报关系 —— CEO 的人类身份与智能体身份分离 ---
p = find_para(doc, "固定身份使用 agent_id", style='Normal')
new_para(doc, 'Normal',
    "CEO 在系统中同时具有人类身份与智能体身份，二者权限分离。人类身份用于签收、批示范围与预算、答复澄清等体现本人意志的动作；"
    "智能体身份负责起草、检索与流程推进，可以代为准备签收请求，但不能提交签署。任何身份下的签收都必须由人类身份执行，"
    "服务端强制校验，不依赖界面隐藏按钮。事件与审计中的 actor_id 带有身份类型前缀，用于区分二者，见 07 主体模型。",
    p._p)

# --- 01-C: 可扩展的一期范围 —— 指向 09 学科登记表 ---
p = find_para(doc, "地图预留所有研究院", style='Normal')
new_para(doc, 'Normal',
    "学科范围与接入顺序见 09 学科范围与研究增量登记表。十个学科各自对应一个实验室能力位，一期仅通信工程实际执行并产出交付物，"
    "其余九个学科登记为待接入并在地图与列表中显示缺口说明。登记与执行分离，使平台从第一天起呈现完整学科能力地图，同时把工程投入集中在一条链路上。",
    p._p)

save(doc, "01-product-organization.docx")
