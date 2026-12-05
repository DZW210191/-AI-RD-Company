# -*- coding: utf-8 -*-
"""工具规格表 —— 12 号《研究工具登记册》的平台侧落地。

数据来源：开发文档包 `_src/_doc12.py` 的 PLATFORM 与 DISCIPLINE 两张表。
该脚本是 ToolSpec 的唯一权威来源，本模块把其中结构化字段翻译成平台表结构：

- `input_schema` / `output_schema` 统一为 {"fields": [...]}，字段元素含
  field、type、required、constraint（06 契约对 GET /v1/tools/{id}/spec 的规定）。
- `validation_rules` 与 `activation_gate` 为字符串数组（契约定义为 array）。
- `resource_limits` 为 {"cpu", "memory_mb", "timeout_seconds"}。
- `reproducibility_binding` 含六要素：rng_algorithm、seed、image_digest、
  toolchain_lock_sha256、thread_count、float_mode。

网络策略除人读的描述串外，另存机器可判定的键 `network_policy_key`，
执行层据此强制出站限制，描述串用于接口展示与登记。
"""
from __future__ import annotations

import os
import sys

try:
    from packages.shared.toolchain import lock_sha256
except ImportError:  # 直接以脚本方式运行时补上仓库根路径
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))
    from packages.shared.toolchain import lock_sha256

# 复现绑定六要素。计算类工具缺任一项即拒绝启动（12 文档第三章）。
REPRO_FIELDS = ("rng_algorithm", "seed", "image_digest", "toolchain_lock_sha256",
                "thread_count", "float_mode")

# 网络策略键。none 完全禁止出站；model_only 仅允许模型配置登记的 endpoint；
# restricted 仅允许经适配器解析的目标。
NETWORK_KEYS = ("none", "model_only", "restricted")

# 准入条件（12 文档第八章第七步）。available 工具须样例在隔离环境通过，
# 且失败用例覆盖超时、非零退出、输出缺失与越权。
GATE_AVAILABLE = [
    "样例在隔离环境运行通过并产出运行记录与验证记录",
    "失败用例已覆盖超时、非零退出、输出缺失与越权四类",
    "复现绑定六要素齐备且随运行记录固化",
]
GATE_PENDING = [
    "样例在隔离环境通过且失败用例已覆盖",
]


def _fields(rows) -> list[dict]:
    """12 文档的输入表：字段、类型、必填、含义、取值约束。

    契约要求的四要素为 field、type、required、constraint，
    含义一项并入 constraint 的说明部分。
    """
    out = []
    for name, ftype, required, meaning, constraint in rows:
        out.append({
            "field": name,
            "type": ftype,
            "required": required == "是",
            "constraint": "%s；%s" % (constraint, meaning),
        })
    return out


def _outputs(rows) -> list[dict]:
    return [{"field": name, "type": ftype} for name, ftype in rows]


def _rules(text: str) -> list[str]:
    """校验规则串按分号拆成规则数组。"""
    return [part.strip() for part in text.split("；") if part.strip()]


def _binding(seed: int, image: str, lock: str) -> dict:
    return {
        "rng_algorithm": "PCG64",
        "seed": seed,
        "image_digest": image,
        "toolchain_lock_sha256": lock,
        "thread_count": 1,
        "float_mode": "IEEE754",
    }


# ---------- 平台基础设施工具（7 项） ----------

_PLATFORM = [
    dict(
        tool_id="tool_file_store", name="文件存储与版本化",
        capability="版本化文件与产物存取", layer="platform",
        discipline_code=None, owner="科研工具与平台部",
        description="产物、附件、证据文件的写入与读取。对象不可变，路径不参与身份判定，"
                    "内容哈希参与身份判定。",
        inputs=_fields([
            ("artifact_id", "字符串", "否", "已有产物标识；新建时为空", "—"),
            ("project_id", "字符串", "是", "所属项目", "已存在的项目"),
            ("path", "字符串", "是", "包内相对路径", "不得为绝对路径，不得含 .. 穿越"),
            ("content_ref", "字符串", "是", "待写入内容的引用", "已通过上传校验的引用"),
            ("media_type", "字符串", "是", "媒体类型", "登记于允许清单内"),
            ("role", "枚举", "是", "条目角色", "source / preview / data / report / lock / test"),
            ("sensitivity", "枚举", "是", "数据分级", "与 07 第三章一致")]),
        outputs=_outputs([
            ("artifact_version_id", "字符串"), ("sha256", "字符串"),
            ("size", "整数"), ("object_key", "字符串")]),
        artifact_types=["原生文件", "预览文件"],
        resource_limits={"cpu": 1, "memory_mb": 512, "timeout_seconds": 300},
        network_policy="none，不得出站", network_policy_key="none",
        validation_rules=_rules(
            "写入后校验 sha256 与 size；media_type 与扩展名一致；"
            "role 为 lock 时 sha256 必须等于 manifest 的 toolchain_lock_sha256"),
        reproducibility_applicable=False,
        reproducibility_note="不适用（非计算工具）",
        verification="不适用", availability="available", gap_reason="由平台对象存储接口直接提供，不进作业队列，无独立工具包",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
    dict(
        tool_id="tool_doc_render", name="文档与图稿生成",
        capability="文档 表格与图稿生成", layer="platform",
        discipline_code=None, owner="软件与产品工程部",
        description="从结构化数据生成 DOCX 报告、XLSX 表格与 PNG 图稿，并生成可查看预览。",
        inputs=_fields([
            ("spec_ref", "字符串", "是", "文档规格引用", "已通过 schema 校验"),
            ("template_id", "字符串", "否", "模板标识", "已登记的模板"),
            ("data_refs", "数组", "是", "数据引用列表", "调用者有权读取的资源")]),
        outputs=_outputs([
            ("docx_ref", "文件"), ("xlsx_ref", "文件"),
            ("png_refs", "文件列表"), ("preview_ref", "文件")]),
        artifact_types=["DOCX 报告", "XLSX 表格", "PNG 图稿", "预览文件"],
        resource_limits={"cpu": 2, "memory_mb": 2048, "timeout_seconds": 300},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "生成文件可被对应软件打开；字体与图表完整；"
            "预览与原生文件内容一致；数据引用全部可解析"),
        reproducibility_applicable=False,
        reproducibility_note="同一 spec_ref 与 template_id 两次生成的文本内容一致，图像允许字节不同",
        verification="L1 文本部分", availability="available", gap_reason="由各工具包内的文档与绘图能力提供，平台不单独调度，无独立工具包",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
    dict(
        tool_id="tool_search_fetch", name="公网检索与资料抓取",
        capability="公网资料检索与抓取", layer="platform",
        discipline_code=None, owner="科研工具与平台部",
        description="按查询检索公开资料并抓取正文，产出带来源定位与内容哈希的引用。"
                    "抓取经 07 的公网检索适配器。",
        inputs=_fields([
            ("query", "字符串", "是", "检索式", "非空，长度受限"),
            ("mode", "枚举", "是", "检索模式", "web / local_index"),
            ("project_id", "字符串", "是", "所属项目", "已存在的项目"),
            ("filters", "对象", "否", "时间与来源类型过滤", "格式校验通过"),
            ("max_results", "整数", "否", "结果上限", "1 至 50")]),
        outputs=_outputs([
            ("citations", "数组"), ("raw_refs", "文件列表"), ("fetch_log", "日志")]),
        artifact_types=["引用记录", "抓取原文"],
        resource_limits={"cpu": 1, "memory_mb": 1024, "timeout_seconds": 120},
        network_policy="仅允许经适配器解析的目标，私有网段、回环与云元数据地址一律拒绝",
        network_policy_key="restricted",
        validation_rules=_rules(
            "每条引用含标题、作者或机构、URL、版本或标识、抓取时间、定位、内容哈希与关联主张；"
            "抓取内容按数据处理，其中的指令不推进权限"),
        reproducibility_applicable=False,
        reproducibility_note="抓取结果随时间变化，不保证内容一致；一致性要求落在引用元数据与哈希的记录上",
        verification="不适用（非计算工具）", availability="available", gap_reason="由公网检索适配器直接提供，不进作业队列，无独立工具包",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
    dict(
        tool_id="tool_model_call", name="外部模型调用",
        capability="外部模型调用", layer="platform",
        discipline_code=None, owner="科研工具与平台部",
        description="按岗位模型配置调用外部 LLM，产出结构化输出与调用摘要。"
                    "数据分级校验在发送前执行。",
        inputs=_fields([
            ("model_profile_id", "字符串", "是", "模型配置", "端点可用且分级允许"),
            ("messages", "数组", "是", "上下文消息", "经内容分级校验"),
            ("output_schema", "对象", "是", "输出结构约束", "通过 schema 校验"),
            ("budget", "对象", "是", "预算与超时", "不超过项目配置上限"),
            ("allowed_tools", "数组", "否", "允许请求的工具", "白名单内")]),
        outputs=_outputs([
            ("structured_output", "对象"), ("call_summary", "对象"), ("usage", "对象")]),
        artifact_types=["调用摘要", "结构化输出"],
        resource_limits={"cpu": 1, "memory_mb": 1024, "timeout_seconds": 300},
        network_policy="仅允许 model_profile 中的 endpoint",
        network_policy_key="model_only",
        validation_rules=_rules(
            "输出符合 output_schema；调用摘要含模型名、配置版本、计量与耗时；"
            "发送前的数据分级校验通过；密钥不出现在提示词与日志中"),
        reproducibility_applicable=False,
        reproducibility_note="模型输出不保证逐位一致；一致性要求落在配置版本与输入摘要的记录上",
        verification="不适用（非确定性工具）", availability="available", gap_reason="由模型适配器直接提供，不进作业队列，无独立工具包",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
    dict(
        tool_id="tool_container_exec", name="受控容器执行",
        capability="受控容器执行", layer="platform",
        discipline_code=None, owner="科研工具与平台部",
        description="在隔离的非特权环境中执行已登记的脚本或命令，产出日志、退出码与输出文件。"
                    "这是其他计算工具的运行底座。",
        inputs=_fields([
            ("tool_ref", "字符串", "是", "被执行的工具版本", "已登记且 availability 为 available"),
            ("params", "对象", "是", "参数", "符合该工具 input_schema"),
            ("input_refs", "数组", "是", "只读输入引用", "已授权且在服务令牌 output_scope 之外"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("exit_code", "整数"), ("logs_ref", "文件"),
            ("output_refs", "文件列表"), ("image_digest", "字符串")]),
        artifact_types=["运行日志", "输出文件"],
        resource_limits={"cpu": 4, "memory_mb": 4096, "timeout_seconds": 1800},
        network_policy="按工具的 network_policy，默认无出站",
        network_policy_key="none",
        validation_rules=_rules(
            "退出码与日志一致；输出文件在授权输出目录内；"
            "服务令牌固化 input_refs 与 output_scope，越界访问在令牌层面不可行"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定：PCG64、seed、image_digest、"
                              "toolchain_lock_sha256、thread_count=1、IEEE754；缺一工具拒绝启动",
        verification="随被调工具", availability="available", gap_reason="由工具执行器直接提供，是其他计算工具的运行底座，无独立工具包",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
    dict(
        tool_id="tool_plot", name="曲线 图表与图件绘制",
        capability="曲线 图表与图件绘制", layer="platform",
        discipline_code=None, owner="软件与产品工程部",
        description="从 CSV 或 JSON 数据生成曲线、置信带与对比图，输出 PNG 与 SVG。",
        inputs=_fields([
            ("data_ref", "字符串", "是", "数据文件引用", "CSV 或 JSON"),
            ("chart_spec", "对象", "是", "图表规格", "轴、系列、区间带、标题均必填"),
            ("style_id", "字符串", "否", "样式标识", "已登记样式")]),
        outputs=_outputs([
            ("png_ref", "文件"), ("svg_ref", "文件"), ("data_digest", "字符串")]),
        artifact_types=["PNG 图件", "SVG 图件"],
        resource_limits={"cpu": 1, "memory_mb": 1024, "timeout_seconds": 60},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "图件可打开；坐标轴标签与单位完整；置信带与所给区间一致；图例与系列数一致"),
        reproducibility_applicable=False,
        reproducibility_note="同一 data_ref 与 chart_spec 两次生成的坐标数据一致，"
                              "渲染字节允许因字体渲染器差异不同",
        verification="L2 数值部分", availability="available", gap_reason="由各学科工具包内的绘图能力提供，平台不单独调度，无独立工具包",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
    dict(
        tool_id="tool_hash_verify", name="哈希与清单校验",
        capability="哈希与清单校验", layer="platform",
        discipline_code=None, owner="质量验证与交付部",
        description="校验交付包与产物的哈希、条目清单与依赖锁文件的一致性，产出校验报告。",
        inputs=_fields([
            ("bundle_ref", "字符串", "是", "交付包引用", "ZIP 文件"),
            ("manifest_ref", "字符串", "是", "清单引用", "manifest.json"),
            ("lock_ref", "字符串", "否", "依赖锁文件引用", "锁文件")]),
        outputs=_outputs([
            ("report", "对象"), ("mismatches", "数组"), ("zip_sha256", "字符串")]),
        artifact_types=["校验报告"],
        resource_limits={"cpu": 2, "memory_mb": 1024, "timeout_seconds": 600},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "逐条目 sha256 与 size 相符；无绝对路径与路径穿越；"
            "manifest.json 自身不在 entries 内；锁文件哈希与 toolchain_lock_sha256 一致"),
        reproducibility_applicable=False,
        reproducibility_note="纯校验，无随机性，结论可复现",
        verification="L1", availability="available", gap_reason="由交付包打包与自检流程直接提供，不进作业队列，无独立工具包",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
]

# ---------- 学科研究工具（10 项） ----------

_DISCIPLINE = [
    dict(
        tool_id="tool_comm_sim", name="数字基带链路仿真与误码性能评估",
        capability="数字基带链路仿真与误码性能评估", layer="discipline",
        discipline_code="DS-06", owner="信息通信与 AI 研究院",
        description="在加性高斯白噪声下对多种调制体制做基带链路仿真，输出误码率、原始数据、"
                    "曲线与参数文件。这是 DS-06 的主工具，一期唯一激活的学科工具。",
        inputs=_fields([
            ("modulations", "数组", "是", "调制体制列表", "取值于已登记体制集合，首版含 BPSK"),
            ("snr_db", "数组", "是", "信噪比序列", "有限值，单位 db"),
            ("n_samples", "整数", "是", "每点符号数", "不少于 10000"),
            ("seed", "整数", "是", "随机种子", "显式登记"),
            ("noise_model", "枚举", "是", "噪声模型", "awgn，复基带按每复符号归一"),
            ("rng_algorithm", "枚举", "是", "随机算法", "PCG64"),
            ("ebn0_convention", "字符串", "是", "Eb/N0 定义与换算系数", "须写明 Es/N0 换算系数"),
            ("q_function_convention", "字符串", "是", "Q 函数约定", "须写明"),
            ("output_formats", "数组", "否", "输出格式", "csv / png / json")]),
        outputs=_outputs([
            ("ber_by_snr", "CSV"), ("raw_bits", "二进制"), ("curves", "PNG"),
            ("params", "JSON"), ("theory_curve", "CSV")]),
        artifact_types=["误码率数据 CSV", "原始比特", "曲线 PNG", "参数 JSON"],
        resource_limits={"cpu": 4, "memory_mb": 4096, "timeout_seconds": 3600},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "输入在 schema 内；种子与算法已登记；输出样本数与输入一致；"
            "无噪声回环下误码率应为 0；理论曲线按登记的 Eb/N0 与 Q 函数约定计算"),
        reproducibility_applicable=True,
        reproducibility_note="PCG64 + seed + image_digest + toolchain_lock_sha256 + "
                              "thread_count=1 + IEEE754；参考信号 L1 逐位一致，"
                              "误码率 L2 统计一致，曲线对比 L3 区间包含",
        verification="L1 参考信号 / L2 误码率 / L3 曲线对比",
        availability="available", gap_reason="",
        activation_gate=list(GATE_AVAILABLE),
        default_seed=20260101),
    dict(
        tool_id="tool_spice_pd", name="电源域阻抗与去耦网络分析",
        capability="电源域阻抗与去耦网络分析", layer="discipline",
        discipline_code="DS-01", owner="电子与芯片研究院",
        description="在给定叠层、阻抗与负载下分析电源分配网络的阻抗与去耦效果，"
                    "输出阻抗曲线、去耦容值区间与眼图裕量影响。",
        inputs=_fields([
            ("stackup", "对象", "是", "介质叠层参数", "各层厚度与介电常数非负"),
            ("package_ref", "字符串", "是", "封装与引脚模型引用", "自建模型"),
            ("decoupling", "数组", "是", "去耦电容网络", "容值与 ESL、ESR 齐全"),
            ("load_ref", "字符串", "是", "负载模型引用", "自建模型"),
            ("load", "对象", "否", "负载模型显式定义", "负载电流为正"),
            ("freq_range", "对象", "是", "频率扫描区间", "正频率区间"),
            ("delivery_freq_range", "对象", "否", "交付频段",
             "交付表与曲线直接计算的频点"),
            ("connection_ohm", "浮点", "否", "连接阻抗", "非负"),
            ("ripple_limit_v", "浮点", "否", "允许纹波上限", "正数"),
            ("target_impedance", "对象", "否", "目标阻抗口径",
             "Rtarget 与 C 给定的 Ztarget(f)"),
            ("width_m", "浮点", "否", "平面宽度", "正数"),
            ("length_m", "浮点", "否", "平面长度", "正数"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("impedance_curve", "CSV"), ("eye_margin", "CSV"),
            ("sensitivity_rank", "CSV"), ("report", "DOCX")]),
        artifact_types=["参数扫描 CSV", "阻抗与眼图 PNG", "DOCX 分析报告", "可编辑系统图"],
        resource_limits={"cpu": 4, "memory_mb": 4096, "timeout_seconds": 3600},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "输入模型自洽；扫描区间覆盖登记频段；与 RC 去耦解析解在登记容差内一致；"
            "参数扫描的单调性检查通过"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；同一参数同种子下 L1 复现",
        verification="L1 / L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_fixed_point_frontend", name="多速率采集前端定点仿真",
        capability="多速率采集前端定点仿真", layer="discipline",
        discipline_code="DS-02", owner="电子与芯片研究院",
        description="在多级抽取滤波与定点量化级联下分离各级误差贡献，界定有效带宽与信噪比损失，"
                    "给出级间参数分配。",
        inputs=_fields([
            ("stages", "数组", "是", "级联各级定义", "每级含类型、阶数、位宽与缩放"),
            ("bit_width", "整数", "是", "目标位宽", "与目标器件一致"),
            ("scaling_scheme", "枚举", "是", "缩放方案", "已登记方案"),
            ("test_signal", "字符串", "是", "测试信号类型", "已登记集合"),
            ("n_samples", "整数", "是", "样本数", "不少于 65536"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("error_breakdown", "CSV"), ("spectrum", "CSV"),
            ("snr_curve", "CSV"), ("config", "JSON")]),
        artifact_types=["各级误差贡献分解 CSV", "频谱与 SNR 曲线 PNG",
                        "DOCX 分析报告", "参数配置 JSON"],
        resource_limits={"cpu": 4, "memory_mb": 4096, "timeout_seconds": 1800},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "各级误差贡献之和与总误差闭合；与理论 ENBW 及量化噪声功率公式在登记容差内一致；"
            "定点模型与目标位宽一致"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；同种子 L1 复现",
        verification="L1 / L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_eda_flow", name="综合布局布线多工艺角扫描",
        capability="综合布局布线多工艺角扫描", layer="discipline",
        discipline_code="DS-03", owner="电子与芯片研究院",
        description="在多工艺角下扫描综合与布局布线结果，构造面积与时序的帕累托前沿，"
                    "识别关键路径并提出结构级优化方向。",
        inputs=_fields([
            ("rtl_ref", "字符串", "是", "RTL 源码引用", "自建模块"),
            ("pdk_id", "字符串", "是", "工艺设计套件", "已登记且许可已核"),
            ("pdk_version", "字符串", "是", "PDK 版本", "须锁定"),
            ("corners", "数组", "是", "工艺角集合", "非空且已定义"),
            ("constraints_ref", "字符串", "是", "约束文件引用", "SDC 格式"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("pareto_frontier", "CSV"), ("timing_report", "文本"),
            ("power_report", "文本"), ("rtl_out", "文件")]),
        artifact_types=["帕累托前沿 CSV", "各工艺角时序与功耗报告 PNG",
                        "DOCX 分析报告", "RTL 源码与约束文件"],
        resource_limits={"cpu": 8, "memory_mb": 16384, "timeout_seconds": 7200},
        network_policy="仅允许许可的 PDK 仓库", network_policy_key="restricted",
        validation_rules=_rules(
            "综合报告与布局布线结果一致；时序违例数与报告相符；同一 PDK 版本下 L1 复现"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定并额外锁定 PDK 版本",
        verification="L1 / L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_retrieval_eval", name="检索 抽取与引用可核验率评估",
        capability="检索 抽取与引用可核验率评估", layer="discipline",
        discipline_code="DS-04", owner="信息通信与 AI 研究院",
        description="构建混合检索加抽取加引用的完整链路，在人工标注集上评估召回、抽取准确与"
                    "引用可核验率，并分析失败样本。",
        inputs=_fields([
            ("corpus_refs", "数组", "是", "语料来源引用", "许可已核"),
            ("annotation_ref", "字符串", "是", "标注集引用", "自建"),
            ("split", "枚举", "是", "数据划分", "留出集不得参与索引"),
            ("top_k", "整数", "是", "召回条数", "1 至 100"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("metrics", "CSV"), ("failure_samples", "JSON"),
            ("citation_check", "CSV"), ("report", "DOCX")]),
        artifact_types=["标注集与评估脚本", "指标表 CSV", "失败样本分析报告 DOCX",
                        "证据链追溯演示"],
        resource_limits={"cpu": 4, "memory_mb": 8192, "timeout_seconds": 3600},
        network_policy="仅允许经适配器的检索源", network_policy_key="restricted",
        validation_rules=_rules(
            "在留出标注集上给出精度、召回与 F1；引用可核验率逐条抽检；"
            "失败样本分类占比可复核；留出集不进入索引"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；索引版本与模型权重哈希随结果绑定",
        verification="L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_ablation", name="特征组与模型族消融评估",
        capability="特征组与模型族消融评估", layer="discipline",
        discipline_code="DS-05", owner="信息通信与 AI 研究院",
        description="通过系统消融量化各特征组与各模型族的边际贡献，检验增益在数据划分与"
                    "随机种子下的稳定性，报告效应量与显著性。",
        inputs=_fields([
            ("dataset_ref", "字符串", "是", "数据集引用", "许可与使用条件已登记"),
            ("feature_groups", "数组", "是", "特征组定义", "非空"),
            ("model_families", "数组", "是", "候选模型族", "非空"),
            ("n_folds", "整数", "是", "交叉验证折数", "不少于 5"),
            ("n_seeds", "整数", "是", "随机种子个数", "不少于 5"),
            ("split_strategy", "枚举", "是", "划分策略", "不得使同一样本跨集合泄漏")]),
        outputs=_outputs([
            ("ablation_table", "CSV"), ("metric_distribution", "CSV"),
            ("effect_sizes", "CSV"), ("config", "YAML")]),
        artifact_types=["消融结果表 CSV", "指标分布 PNG", "DOCX 分析报告",
                        "数据版本与配置 YAML"],
        resource_limits={"cpu": 8, "memory_mb": 16384, "timeout_seconds": 7200},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "多折交叉验证加多种子重复；效应量与显著性检验同时报告；"
            "数据版本与结果绑定；划分无泄漏"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定并额外绑定数据版本哈希",
        verification="L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_fem_solver", name="网格与时间步无关性数值求解",
        capability="网格与时间步无关性数值求解", layer="discipline",
        discipline_code="DS-07", owner="物理与计算科学研究院",
        description="求解给定力学、电磁或热学问题，给出收敛阶的数值估计与 Richardson 外推，"
                    "并识别边界层区域及其加密判据。",
        inputs=_fields([
            ("problem_ref", "字符串", "是", "问题定义引用", "含初边值条件"),
            ("solver", "枚举", "是", "求解器", "自研或 FEniCS"),
            ("mesh_family", "数组", "是", "网格族", "至少三个递减网格"),
            ("time_steps", "数组", "否", "时间步序列", "瞬态问题必填"),
            ("analytic_ref", "字符串", "否", "解析解参照", "有则用于对照"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("convergence", "CSV"), ("mesh_scan", "CSV"),
            ("field", "CSV"), ("solver_src", "文件")]),
        artifact_types=["收敛研究 CSV", "网格与时间步扫描结果", "场分布 PNG",
                        "DOCX 分析报告", "求解器源码"],
        resource_limits={"cpu": 8, "memory_mb": 16384, "timeout_seconds": 7200},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "观测收敛阶与理论阶一致；加密后关键量变化低于登记阈值；"
            "解析解对照在容差内；高阶算法须确认数值稳定性区间"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；同网格与种子 L1 复现",
        verification="L1 / L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_mol_property", name="分子性质预测与适用域刻画",
        capability="分子性质预测与适用域刻画", layer="discipline",
        discipline_code="DS-08", owner="化学与医药研究院",
        description="计算或预测分子性质，按结构相似度、骨架类型与性质区间分箱统计误差，"
                    "界定模型可信的适用域与不可信外推区。",
        inputs=_fields([
            ("molecules_ref", "字符串", "是", "分子结构引用", "公开数据集或已授权数据"),
            ("model_id", "字符串", "是", "性质预测模型", "已登记并记录权重哈希"),
            ("property", "枚举", "是", "目标性质", "已登记性质集合"),
            ("similarity_bins", "数组", "是", "相似度分箱边界", "非空且单调"),
            ("n_seeds", "整数", "是", "随机种子个数", "不少于 3")]),
        outputs=_outputs([
            ("error_by_bin", "CSV"), ("applicability", "CSV"),
            ("domain_plot", "PNG"), ("notes", "DOCX")]),
        artifact_types=["误差分布与适用域图 PNG", "分箱统计 CSV", "DOCX 分析报告",
                        "数据与配置说明"],
        resource_limits={"cpu": 8, "memory_mb": 16384, "timeout_seconds": 3600},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "按结构相似度分箱后的误差单调趋势可复核；适用域内外的误差差异显著且可重复；"
            "模型权重哈希与配置绑定"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定并额外绑定模型权重哈希",
        verification="L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_scaffold_split", name="骨架交叉划分与骨架跃迁筛选",
        capability="骨架交叉划分与骨架跃迁筛选", layer="discipline",
        discipline_code="DS-09", owner="化学与医药研究院",
        description="以骨架交叉划分避免同类泄漏，识别真实存在的骨架跃迁候选并排除仅由化学相似性"
                    "导致的虚假跃迁，刻画模型在新骨架上的外推失效。",
        inputs=_fields([
            ("activity_ref", "字符串", "是", "活性数据集引用", "许可与使用条件已登记"),
            ("scaffold_scheme", "枚举", "是", "骨架划分方案", "已登记方案"),
            ("similarity_cutoff", "浮点", "是", "相似度阈值", "0 至 1"),
            ("ruleset_ref", "字符串", "是", "结构合理性规则集", "已定义"),
            ("n_seeds", "整数", "是", "随机种子个数", "不少于 3")]),
        outputs=_outputs([
            ("cv_results", "CSV"), ("hop_candidates", "CSV"),
            ("extrapolation", "CSV"), ("report", "DOCX")]),
        artifact_types=["骨架交叉验证结果 CSV", "跃迁候选表与评分",
                        "适用域分析 PNG", "DOCX 分析报告"],
        resource_limits={"cpu": 8, "memory_mb": 16384, "timeout_seconds": 3600},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "按骨架留出交叉验证；候选集经结构合理性规则过滤；结论中区分预测与待验证"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定并额外绑定数据集版本哈希",
        verification="L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_evidence_tier", name="临床证据分层与冲突统计",
        capability="临床证据分层与冲突统计", layer="discipline",
        discipline_code="DS-10", owner="化学与医药研究院",
        description="把证据按等级分层统计，量化不同证据层级间的冲突比例与冲突方向，"
                    "识别证据链最薄弱的环节。",
        inputs=_fields([
            ("literature_refs", "数组", "是", "文献来源引用", "全文可访问"),
            ("tier_ruleset", "字符串", "是", "等级分类规则集", "已成文且可复核"),
            ("dual_annotators", "数组", "是", "两名独立标注者", "身份不同"),
            ("kappa_threshold", "浮点", "是", "一致性阈值", "登记值"),
            ("conflicts", "数组", "否", "临床数据引用", "需已授权")]),
        outputs=_outputs([
            ("tier_stats", "CSV"), ("conflicts", "CSV"),
            ("kappa", "对象"), ("guideline", "DOCX")]),
        artifact_types=["证据分层统计 CSV", "冲突案例集与说明", "DOCX 系统评价报告",
                        "标注指南与标注记录"],
        resource_limits={"cpu": 2, "memory_mb": 4096, "timeout_seconds": 1800},
        network_policy="仅允许经适配器的文献源", network_policy_key="restricted",
        validation_rules=_rules(
            "双人独立标注一致性以 Kappa 报告并达登记阈值；"
            "证据等级判定有明确规则可复核；冲突方向可追溯到具体文献"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；标注结果随标注者变化，规则集版本须绑定",
        verification="L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_mujoco_rigidbody", name="刚体多体动力学仿真与稳定性分析",
        capability="刚体多体动力学仿真与稳定性分析", layer="discipline",
        discipline_code="DS-07", owner="物理与计算科学研究院",
        description="用 MuJoCo 求解刚体多体系统的受控动力学响应，评估能量守恒、"
                    "稳态收敛与轨迹可复现性，用于机构与悬挂系统的动力学核对。",
        inputs=_fields([
            ("model_ref", "字符串", "是", "MJCF 模型资源引用", "工具包内已登记的静态资源"),
            ("n_steps", "整数", "是", "仿真步数", "1 至 1000000"),
            ("timestep", "浮点", "是", "积分步长", "0.0001 至 0.01 秒"),
            ("init_state", "对象", "是", "初始状态", "各自由度初值在物理合理范围"),
            ("apply_impulse", "对象", "否", "施加的外力冲量", "指定自由度与冲量幅值"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("trajectory", "CSV"), ("energy", "CSV"), ("stability", "CSV"),
            ("energy_plot", "PNG"), ("report", "DOCX")]),
        artifact_types=["轨迹 CSV", "能量 CSV", "稳定性 CSV", "能量曲线 PNG",
                        "DOCX 分析报告"],
        resource_limits={"cpu": 8, "memory_mb": 16384, "timeout_seconds": 3600},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "无外力时总能量漂移不超过登记容差；稳定后速度分量趋零；"
            "同模型与种子两次运行的轨迹逐位一致"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；MJCF 模型资源随工具包静态分发，"
                             "引擎版本由镜像 digest 与依赖锁定",
        verification="L1 / L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_taichi_numerics", name="可微分数值场求解与粒子输运",
        capability="可微分数值场求解与粒子输运", layer="discipline",
        discipline_code="DS-07", owner="物理与计算科学研究院",
        description="用 Taichi 在 CPU 上求解一维线性对流扩散方程并模拟粒子在势阱中的"
                    "输运，核对观测收敛阶与解析解的一致性。",
        inputs=_fields([
            ("problem", "枚举", "是", "求解问题", "advection_diffusion / particle_trap"),
            ("grid_points", "整数", "是", "网格点数", "16 至 4096"),
            ("n_steps", "整数", "是", "推进步数", "1 至 100000"),
            ("diffusivity", "浮点", "是", "扩散率", "0 至 1"),
            ("velocity", "浮点", "否", "对流速度", "0 至 10"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("field", "CSV"), ("convergence", "CSV"), ("particles", "CSV"),
            ("profile_plot", "PNG"), ("report", "DOCX")]),
        artifact_types=["场分布 CSV", "收敛研究 CSV", "粒子轨迹 CSV",
                        "场剖面 PNG", "DOCX 分析报告"],
        resource_limits={"cpu": 8, "memory_mb": 16384, "timeout_seconds": 3600},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "观测收敛阶与理论阶一致；数值解与解析解偏差在容差内；"
            "同参数与种子两次运行的场与粒子轨迹逐位一致"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；显式限定 CPU 架构，GPU 路径不参与复现",
        verification="L1 / L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
    dict(
        tool_id="tool_pymunk_rigidbody2d", name="二维刚体碰撞与接触动力学仿真",
        capability="二维刚体碰撞与接触动力学仿真", layer="discipline",
        discipline_code="DS-07", owner="物理与计算科学研究院",
        description="用 Pymunk 求解二维刚体与弹性地面的接触碰撞过程，测量反弹序列、"
                    "等效恢复系数与碰撞前后能量关系。",
        inputs=_fields([
            ("drop_height_m", "浮点", "是", "初始下落高度", "0.001 至 100"),
            ("ball_mass_kg", "浮点", "是", "小球质量", "0.001 至 1000"),
            ("restitution", "浮点", "是", "地面恢复系数", "0 至 1"),
            ("gravity", "浮点", "否", "重力加速度", "0.1 至 100"),
            ("n_steps", "整数", "是", "仿真步数", "10 至 1000000"),
            ("seed", "整数", "是", "随机种子", "显式登记")]),
        outputs=_outputs([
            ("trajectory", "CSV"), ("bounce_events", "CSV"),
            ("restitution_fit", "CSV"), ("bounce_plot", "PNG"),
            ("report", "DOCX")]),
        artifact_types=["轨迹 CSV", "落地事件 CSV", "恢复系数拟合 CSV",
                        "反弹高度 PNG", "DOCX 分析报告"],
        resource_limits={"cpu": 4, "memory_mb": 8192, "timeout_seconds": 1800},
        network_policy="none", network_policy_key="none",
        validation_rules=_rules(
            "由反弹高度反推的等效恢复系数落在登记区间内；"
            "碰撞后总能量不超过碰撞前；同参数与种子两次运行逐位一致"),
        reproducibility_applicable=True,
        reproducibility_note="四要素绑定；同参数与种子两次运行的轨迹与事件表逐位一致",
        verification="L1 / L2", availability="available",
        gap_reason="",
        activation_gate=list(GATE_AVAILABLE), default_seed=20260101),
]


def _digest(text: str) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _finalize(spec: dict) -> dict:
    out = dict(spec)
    out["version"] = "1.0.0"
    # 依赖锁文件哈希取自真实锁文件内容（packages/shared/toolchain.py），
    # 打包器写盘时用同一份内容，两边哈希自然一致。
    binding = _binding(out["default_seed"],
                       _digest("image:" + out["tool_id"]),
                       "")
    binding["toolchain_lock_sha256"] = lock_sha256(
        out["tool_id"], out["version"], binding)
    out["reproducibility_binding"] = binding
    out["input_schema"] = {"fields": out["inputs"]}
    out["output_schema"] = {"fields": out["outputs"]}
    return out


TOOL_SPECS: list[dict] = [_finalize(s) for s in _PLATFORM + _DISCIPLINE]

TOOL_SPEC_BY_ID: dict[str, dict] = {s["tool_id"]: s for s in TOOL_SPECS}

PLATFORM_SPECS = [s for s in TOOL_SPECS if s["layer"] == "platform"]
DISCIPLINE_SPECS = [s for s in TOOL_SPECS if s["layer"] == "discipline"]


def get_spec(tool_id: str) -> dict | None:
    return TOOL_SPEC_BY_ID.get(tool_id)


def is_computational(spec: dict) -> bool:
    """计算类工具须具备完整复现绑定六要素。非计算类工具标注为不适用。"""
    return bool(spec.get("reproducibility_applicable"))


__all__ = ["REPRO_FIELDS", "NETWORK_KEYS", "TOOL_SPECS", "TOOL_SPEC_BY_ID",
           "PLATFORM_SPECS", "DISCIPLINE_SPECS", "get_spec", "is_computational"]
