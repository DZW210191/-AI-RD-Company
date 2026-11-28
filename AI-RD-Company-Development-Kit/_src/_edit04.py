# -*- coding: utf-8 -*-
import sys, os, copy
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _edit import *
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from docx.shared import Emu

doc = docx.Document(os.path.join(KIT, "04-implementation-acceptance.docx"))

# ============================================================
# 04-A: 第一单 —— 增补容差登记表引用与复现级别声明
# ============================================================
p = find_para(doc, "采用无噪声回环、预设基准", style='Normal')
p1 = new_para(doc, 'Normal',
    "复现级别按三级制判定：参考信号与固定种子噪声序列为 L1 逐位一致，误码率等统计量为 L2 统计一致，"
    "仿真曲线与理论曲线对比为 L3 区间包含。每一级对应的必须绑定要素、判定公式与不通过时的处理，见 08 复现分级章。"
    "复现级别在立项时写入验收条件并随需求版本冻结；首次复验失败后不得通过降低复现级别或放宽容差使失败转通过。",
    p._p)

p2 = new_para(doc, 'Normal',
    "误码率的统计容差按 08 的容差登记表逐项登记，置信水平 99%，绝对容差下限 1e-4，相对容差 0.15。"
    "低误码率区间使用 Wilson 区间，样本内零误码时以单侧上界 3/N 判定，不得直接判为零误差。"
    "Eb/N0 与 Es/N0 的换算系数、Q 函数约定与噪声方差归一方式必须写明并随参数登记。"
    "实测显著优于理论值时判定为不通过并排查，因为理论值是性能上界，优于理论通常意味着实现或参数有误。"
    "容差登记表的当前取值见 08 第三章，未登记项一律视为未通过。",
    p1._p)

new_para(doc, 'Normal',
    "随机数与运行环境的绑定要素为随机算法、种子、镜像 digest、依赖锁文件哈希、线程数与浮点模式，"
    "四要素缺一工具拒绝启动。复验方必须按 digest 重新拉取镜像，不得复用执行方缓存；"
    "复验环境与执行环境不得共享同一宿主机或同一可写卷，共享时该次复验不构成独立复验，须在记录中注明。",
    p2._p)

# ============================================================
# 04-B: manifest 规范 —— lock 文件类型、镜像 digest 字段、manifest 不参与自哈希
# ============================================================
p = find_para(doc, "manifest 记录 release_id", style='Normal')
new_para(doc, 'Normal',
    "manifest 另记录 image_digest、toolchain_lock_sha256、rng_algorithm、thread_count 与 float_mode，"
    "使复验方可仅凭 manifest 重建与执行方一致的环境。依赖锁定文件在 entries 中以独立条目登记，"
    "media_type 标明其为锁文件，role 为依赖锁，其 sha256 与 toolchain_lock_sha256 一致。"
    "manifest.json 自身不参与自哈希，entries 不含 manifest.json 条目；"
    "交付包的整体哈希由 ZIP 文件的外部 sha256 记录，manifest 与该记录互相引用但不循环。",
    p._p)

# ============================================================
# 04-C: 阶段表增补三列 —— 对应提示词、对应契约、对应验收编号
# ============================================================
t = find_table(doc, "阶段")

extra = {
    "0 项目基础": ("P01", "openapi.yaml、events.yaml（冻结件）；12 工具规格与准入清单；13 表结构与迁移脚本", "A01、A02"),
    "1 流程骨架": ("P02", "任务、需求、事件、作业相关端点与事件；11 调度派发与租约；13 核心表落库", "A03、A05"),
    "2 外部模型与档案": ("P03、P04、P05", "模型配置、资料检索、消息与会议端点；10 记忆写入与召回", "A02、A03"),
    "3 实验与复核": ("P06、P09", "运行、证据、产物与复核端点；12 工具执行与复现绑定", "A04、A05、A06"),
    "4 总部和发布": ("P07、P08", "发布、签收、下载与审计端点；11 独立复核人指派", "A07、A08、A09"),
    "5 扩展和运维": ("P10、P11、P12", "健康检查与运维相关端点；11 调度观测指标；13 部署拓扑与环境变量", "A04、A08"),
}

new_header = ["阶段", "开发重点", "验收要求", "对应提示词", "对应契约", "对应验收编号"]

# 六列宽度：阶段 2.2、开发重点 3.4、验收要求 3.2、提示词 2.2、契约 2.6、验收编号 2.2
widths = [2.2, 3.4, 3.2, 2.2, 2.6, 2.2]
col_w = [Emu(int(9360 * w / sum(widths)) * 635) for w in widths]

# 追加三列到整个表（add_column 会同步扩展 tblGrid 与每个 tc）
for _ in range(3):
    t.add_column(col_w[3])

for i, txt in enumerate(new_header):
    c = t.rows[0].cells[i]
    rpr = None
    for r in c.paragraphs[0].runs:
        if rpr is None and r._element.rPr is not None:
            rpr = copy.deepcopy(r._element.rPr)
        r._element.getparent().remove(r._element)
    run = c.paragraphs[0].add_run(txt)
    if rpr is not None:
        run._element.insert(0, rpr)

for r in t.rows[1:]:
    stage = r.cells[0].text.strip()
    add = extra.get(stage)
    if not add:
        continue
    for j, val in enumerate(add):
        c = r.cells[3 + j]
        p = c.paragraphs[0]
        p.style = 'Table Body'
        run = p.add_run(val)
        run.font.size = Pt(9)

# 六列宽度：阶段 2.2、开发重点 3.4、验收要求 3.2、提示词 2.2、契约 2.6、验收编号 2.2
widths = [2.2, 3.4, 3.2, 2.2, 2.6, 2.2]
for r in t.rows:
    for i, c in enumerate(r.cells):
        c.width = col_w[i]

save(doc, "04-implementation-acceptance.docx")
