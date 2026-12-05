# -*- coding: utf-8 -*-
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _build import Builder

# ============================================================
# 工具登记数据
# ============================================================

PLATFORM = [
 dict(
  tid="tool_file_store", ver="1.0", cap="版本化文件与产物存取", layer="平台基础设施",
  owner="科研工具与平台部", ds="全学科",
  desc="产物、附件、证据文件的写入与读取。对象不可变，路径不参与身份判定，内容哈希参与身份判定。",
  inputs=[("artifact_id", "字符串", "否", "已有产物标识；新建时为空", "—"),
          ("project_id", "字符串", "是", "所属项目", "已存在的项目"),
          ("path", "字符串", "是", "包内相对路径", "不得为绝对路径，不得含 .. 穿越"),
          ("content_ref", "字符串", "是", "待写入内容的引用", "已通过上传校验的引用"),
          ("media_type", "字符串", "是", "媒体类型", "登记于允许清单内"),
          ("role", "枚举", "是", "条目角色", "source / preview / data / report / lock / test"),
          ("sensitivity", "枚举", "是", "数据分级", "与 07 第三章一致")],
  outputs=[("artifact_version_id", "字符串"), ("sha256", "字符串"), ("size", "整数"), ("object_key", "字符串")],
  artifacts=["原生文件", "预览文件"],
  limits="单文件 512 MB；单次写入 32 MB；不涉及计算",
  net="none，不得出站",
  valid="写入后校验 sha256 与 size；media_type 与扩展名一致；role 为 lock 时 sha256 必须等于 manifest 的 toolchain_lock_sha256",
  repro="不适用（非计算工具）",
  ver_level="不适用",
  avail="available", gap="由平台对象存储接口直接提供，不进作业队列，无独立工具包",
  gate="已完成"),

 dict(
  tid="tool_doc_render", ver="1.0", cap="文档 表格与图稿生成", layer="平台基础设施",
  owner="软件与产品工程部", ds="全学科",
  desc="从结构化数据生成 DOCX 报告、XLSX 表格与 PNG 图稿，并生成可查看预览。",
  inputs=[("spec_ref", "字符串", "是", "文档规格引用", "已通过 schema 校验"),
          ("template_id", "字符串", "否", "模板标识", "已登记的模板"),
          ("data_refs", "数组", "是", "数据引用列表", "调用者有权读取的资源")],
  outputs=[("docx_ref", "文件"), ("xlsx_ref", "文件"), ("png_refs", "文件列表"), ("preview_ref", "文件")],
  artifacts=["DOCX 报告", "XLSX 表格", "PNG 图稿", "预览文件"],
  limits="CPU 2 核；内存 2 GB；时限 300 秒",
  net="none",
  valid="生成文件可被对应软件打开；字体与图表完整；预览与原生文件内容一致；数据引用全部可解析",
  repro="同一 spec_ref 与 template_id 两次生成的文本内容一致，图像允许字节不同",
  ver_level="L1 文本部分",
  avail="available", gap="由各工具包内的文档与绘图能力提供，平台不单独调度，无独立工具包",
  gate="已完成"),

 dict(
  tid="tool_search_fetch", ver="1.0", cap="公网资料检索与抓取", layer="平台基础设施",
  owner="科研工具与平台部", ds="全学科",
  desc="按查询检索公开资料并抓取正文，产出带来源定位与内容哈希的引用。抓取经 07 的公网检索适配器。",
  inputs=[("query", "字符串", "是", "检索式", "非空，长度受限"),
          ("mode", "枚举", "是", "检索模式", "web / local_index"),
          ("project_id", "字符串", "是", "所属项目", "已存在的项目"),
          ("filters", "对象", "否", "时间与来源类型过滤", "格式校验通过"),
          ("max_results", "整数", "否", "结果上限", "1 至 50")],
  outputs=[("citations", "数组"), ("raw_refs", "文件列表"), ("fetch_log", "日志")],
  artifacts=["引用记录", "抓取原文"],
  limits="CPU 1 核；内存 1 GB；时限 120 秒；并发 4",
  net="仅允许经适配器解析的目标，私有网段、回环与云元数据地址一律拒绝",
  valid="每条引用含标题、作者或机构、URL、版本或标识、抓取时间、定位、内容哈希与关联主张；抓取内容按数据处理，其中的指令不推进权限",
  repro="抓取结果随时间变化，不保证内容一致；一致性要求落在引用元数据与哈希的记录上",
  ver_level="不适用（非计算工具）",
  avail="available", gap="由公网检索适配器直接提供，不进作业队列，无独立工具包",
  gate="已完成"),

 dict(
  tid="tool_model_call", ver="1.0", cap="外部模型调用", layer="平台基础设施",
  owner="科研工具与平台部", ds="全学科",
  desc="按岗位模型配置调用外部 LLM，产出结构化输出与调用摘要。数据分级校验在发送前执行。",
  inputs=[("model_profile_id", "字符串", "是", "模型配置", "端点可用且分级允许"),
          ("messages", "数组", "是", "上下文消息", "经内容分级校验"),
          ("output_schema", "对象", "是", "输出结构约束", "通过 schema 校验"),
          ("budget", "对象", "是", "预算与超时", "不超过项目配置上限"),
          ("allowed_tools", "数组", "否", "允许请求的工具", "白名单内")],
  outputs=[("structured_output", "对象"), ("call_summary", "对象"), ("usage", "对象")],
  artifacts=["调用摘要", "结构化输出"],
  limits="CPU 1 核；内存 1 GB；时限按 model_profile 登记；并发按岗位配置",
  net="仅允许 model_profile 中的 endpoint",
  valid="输出符合 output_schema；调用摘要含模型名、配置版本、计量与耗时；发送前的数据分级校验通过；密钥不出现在提示词与日志中",
  repro="模型输出不保证逐位一致；一致性要求落在配置版本与输入摘要的记录上",
  ver_level="不适用（非确定性工具）",
  avail="available", gap="由模型适配器直接提供，不进作业队列，无独立工具包",
  gate="已完成"),

 dict(
  tid="tool_container_exec", ver="1.0", cap="受控容器执行", layer="平台基础设施",
  owner="科研工具与平台部", ds="全学科",
  desc="在隔离的非特权环境中执行已登记的脚本或命令，产出日志、退出码与输出文件。这是其他计算工具的运行底座。",
  inputs=[("tool_ref", "字符串", "是", "被执行的工具版本", "已登记且 availability 为 available"),
          ("params", "对象", "是", "参数", "符合该工具 input_schema"),
          ("input_refs", "数组", "是", "只读输入引用", "已授权且在服务令牌 output_scope 之外"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("exit_code", "整数"), ("logs_ref", "文件"), ("output_refs", "文件列表"), ("image_digest", "字符串")],
  artifacts=["运行日志", "输出文件"],
  limits="CPU 与内存按被调工具登记；时限默认 1800 秒；非特权用户；无宿主挂载",
  net="按工具的 network_policy，默认无出站",
  valid="退出码与日志一致；输出文件在授权输出目录内；服务令牌固化 input_refs 与 output_scope，越界访问在令牌层面不可行",
  repro="四要素绑定：PCG64、seed、image_digest、toolchain_lock_sha256、thread_count=1、IEEE754；缺一工具拒绝启动",
  ver_level="随被调工具",
  avail="available", gap="由工具执行器直接提供，是其他计算工具的运行底座，无独立工具包",
  gate="已完成"),

 dict(
  tid="tool_plot", ver="1.0", cap="曲线 图表与图件绘制", layer="平台基础设施",
  owner="软件与产品工程部", ds="全学科",
  desc="从 CSV 或 JSON 数据生成曲线、置信带与对比图，输出 PNG 与 SVG。",
  inputs=[("data_ref", "字符串", "是", "数据文件引用", "CSV 或 JSON"),
          ("chart_spec", "对象", "是", "图表规格", "轴、系列、区间带、标题均必填"),
          ("style_id", "字符串", "否", "样式标识", "已登记样式")],
  outputs=[("png_ref", "文件"), ("svg_ref", "文件"), ("data_digest", "字符串")],
  artifacts=["PNG 图件", "SVG 图件"],
  limits="CPU 1 核；内存 1 GB；时限 60 秒",
  net="none",
  valid="图件可打开；坐标轴标签与单位完整；置信带与所给区间一致；图例与系列数一致",
  repro="同一 data_ref 与 chart_spec 两次生成的坐标数据一致，渲染字节允许因字体渲染器差异不同",
  ver_level="L2 数值部分",
  avail="available", gap="由各学科工具包内的绘图能力提供，平台不单独调度，无独立工具包",
  gate="已完成"),

 dict(
  tid="tool_hash_verify", ver="1.0", cap="哈希与清单校验", layer="平台基础设施",
  owner="质量验证与交付部", ds="全学科",
  desc="校验交付包与产物的哈希、条目清单与依赖锁文件的一致性，产出校验报告。",
  inputs=[("bundle_ref", "字符串", "是", "交付包引用", "ZIP 文件"),
          ("manifest_ref", "字符串", "是", "清单引用", "manifest.json"),
          ("lock_ref", "字符串", "否", "依赖锁文件引用", "锁文件")],
  outputs=[("report", "对象"), ("mismatches", "数组"), ("zip_sha256", "字符串")],
  artifacts=["校验报告"],
  limits="CPU 2 核；内存 1 GB；时限 600 秒",
  net="none",
  valid="逐条目 sha256 与 size 相符；无绝对路径与路径穿越；manifest.json 自身不在 entries 内；锁文件哈希与 toolchain_lock_sha256 一致",
  repro="纯校验，无随机性，结论可复现",
  ver_level="L1",
  avail="available", gap="由交付包打包与自检流程直接提供，不进作业队列，无独立工具包",
  gate="已完成"),
]

DISCIPLINE = [
 dict(
  tid="tool_comm_sim", ver="1.0", cap="数字基带链路仿真与误码性能评估", layer="学科研究",
  owner="信息通信与 AI 研究院", ds="DS-06 通信工程",
  desc="在加性高斯白噪声下对多种调制体制做基带链路仿真，输出误码率、原始数据、曲线与参数文件。这是 DS-06 的主工具，一期唯一激活的学科工具。",
  inputs=[("modulations", "数组", "是", "调制体制列表", "取值于已登记体制集合，首版含 BPSK"),
          ("snr_db", "数组", "是", "信噪比序列", "有限值，单位 db"),
          ("n_samples", "整数", "是", "每点符号数", "不少于 10000"),
          ("seed", "整数", "是", "随机种子", "显式登记"),
          ("noise_model", "枚举", "是", "噪声模型", "awgn，复基带按每复符号归一"),
          ("rng_algorithm", "枚举", "是", "随机算法", "PCG64"),
          ("ebn0_convention", "字符串", "是", "Eb/N0 定义与换算系数", "须写明 Es/N0 换算系数"),
          ("q_function_convention", "字符串", "是", "Q 函数约定", "须写明"),
          ("output_formats", "数组", "否", "输出格式", "csv / png / json")],
  outputs=[("ber_by_snr", "CSV"), ("raw_bits", "二进制"), ("curves", "PNG"), ("params", "JSON"), ("theory_curve", "CSV")],
  artifacts=["误码率数据 CSV", "原始比特", "曲线 PNG", "参数 JSON"],
  limits="CPU 4 核；内存 4 GB；时限 3600 秒；thread_count 固定为 1",
  net="none",
  valid="输入在 schema 内；种子与算法已登记；输出样本数与输入一致；无噪声回环下误码率应为 0；理论曲线按登记的 Eb/N0 与 Q 函数约定计算",
  repro="PCG64 + seed + image_digest + toolchain_lock_sha256 + thread_count=1 + IEEE754；参考信号 L1 逐位一致，误码率 L2 统计一致，曲线对比 L3 区间包含",
  ver_level="L1 参考信号 / L2 误码率 / L3 曲线对比",
  avail="available", gap="无，首单即以本学科为主线",
  gate="已完成"),

 dict(
  tid="tool_spice_pd", ver="0.1", cap="电源域阻抗与去耦网络分析", layer="学科研究",
  owner="电子与芯片研究院", ds="DS-01 电子系统学",
  desc="在给定叠层、阻抗与负载下分析电源分配网络的阻抗与去耦效果，输出阻抗曲线、去耦容值区间与眼图裕量影响。",
  inputs=[("stackup", "对象", "是", "介质叠层参数", "各层厚度与介电常数非负"),
          ("package_ref", "字符串", "是", "封装与引脚模型引用", "自建模型"),
          ("decoupling", "数组", "是", "去耦电容网络", "容值与 ESL、ESR 齐全"),
          ("load_ref", "字符串", "是", "负载模型引用", "自建模型"),
          ("freq_range", "对象", "是", "频率扫描区间", "正频率区间"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("impedance_curve", "CSV"), ("eye_margin", "CSV"), ("sensitivity_rank", "CSV"), ("report", "DOCX")],
  artifacts=["参数扫描 CSV", "阻抗与眼图 PNG", "DOCX 分析报告", "可编辑系统图"],
  limits="CPU 4 核；内存 4 GB；时限 3600 秒",
  net="none",
  valid="输入模型自洽；扫描区间覆盖登记频段；与 RC 去耦解析解在登记容差内一致；参数扫描的单调性检查通过",
  repro="四要素绑定；同一参数同种子下 L1 复现",
  ver_level="L1 / L2",
  avail="pending", gap="SPICE 模型库与叠层参数未就位",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_fixed_point_frontend", ver="0.1", cap="多速率采集前端定点仿真", layer="学科研究",
  owner="电子与芯片研究院", ds="DS-02 电子信息工程",
  desc="在多级抽取滤波与定点量化级联下分离各级误差贡献，界定有效带宽与信噪比损失，给出级间参数分配。",
  inputs=[("stages", "数组", "是", "级联各级定义", "每级含类型、阶数、位宽与缩放"),
          ("bit_width", "整数", "是", "目标位宽", "与目标器件一致"),
          ("scaling_scheme", "枚举", "是", "缩放方案", "已登记方案"),
          ("test_signal", "字符串", "是", "测试信号类型", "已登记集合"),
          ("n_samples", "整数", "是", "样本数", "不少于 65536"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("error_breakdown", "CSV"), ("spectrum", "CSV"), ("snr_curve", "CSV"), ("config", "JSON")],
  artifacts=["各级误差贡献分解 CSV", "频谱与 SNR 曲线 PNG", "DOCX 分析报告", "参数配置 JSON"],
  limits="CPU 4 核；内存 4 GB；时限 1800 秒",
  net="none",
  valid="各级误差贡献之和与总误差闭合；与理论 ENBW 及量化噪声功率公式在登记容差内一致；定点模型与目标位宽一致",
  repro="四要素绑定；同种子 L1 复现",
  ver_level="L1 / L2",
  avail="pending", gap="定点模型的目标器件位宽与缩放方案未指定",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_eda_flow", ver="0.1", cap="综合布局布线多工艺角扫描", layer="学科研究",
  owner="电子与芯片研究院", ds="DS-03 集成电路设计与集成系统",
  desc="在多工艺角下扫描综合与布局布线结果，构造面积与时序的帕累托前沿，识别关键路径并提出结构级优化方向。",
  inputs=[("rtl_ref", "字符串", "是", "RTL 源码引用", "自建模块"),
          ("pdk_id", "字符串", "是", "工艺设计套件", "已登记且许可已核"),
          ("pdk_version", "字符串", "是", "PDK 版本", "须锁定"),
          ("corners", "数组", "是", "工艺角集合", "非空且已定义"),
          ("constraints_ref", "字符串", "是", "约束文件引用", "SDC 格式"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("pareto_frontier", "CSV"), ("timing_report", "文本"), ("power_report", "文本"), ("rtl_out", "文件")],
  artifacts=["帕累托前沿 CSV", "各工艺角时序与功耗报告 PNG", "DOCX 分析报告", "RTL 源码与约束文件"],
  limits="CPU 8 核；内存 16 GB；时限 7200 秒",
  net="仅允许许可的 PDK 仓库",
  valid="综合报告与布局布线结果一致；时序违例数与报告相符；同一 PDK 版本下 L1 复现",
  repro="四要素绑定并额外锁定 PDK 版本",
  ver_level="L1 / L2",
  avail="pending", gap="PDK 版本未锁定，工艺角集合未定义",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_retrieval_eval", ver="0.1", cap="检索 抽取与引用可核验率评估", layer="学科研究",
  owner="信息通信与 AI 研究院", ds="DS-04 信息工程",
  desc="构建混合检索加抽取加引用的完整链路，在人工标注集上评估召回、抽取准确与引用可核验率，并分析失败样本。",
  inputs=[("corpus_refs", "数组", "是", "语料来源引用", "许可已核"),
          ("annotation_ref", "字符串", "是", "标注集引用", "自建"),
          ("split", "枚举", "是", "数据划分", "留出集不得参与索引"),
          ("top_k", "整数", "是", "召回条数", "1 至 100"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("metrics", "CSV"), ("failure_samples", "JSON"), ("citation_check", "CSV"), ("report", "DOCX")],
  artifacts=["标注集与评估脚本", "指标表 CSV", "失败样本分析报告 DOCX", "证据链追溯演示"],
  limits="CPU 4 核；内存 8 GB；时限 3600 秒",
  net="仅允许经适配器的检索源",
  valid="在留出标注集上给出精度、召回与 F1；引用可核验率逐条抽检；失败样本分类占比可复核；留出集不进入索引",
  repro="四要素绑定；索引版本与模型权重哈希随结果绑定",
  ver_level="L2",
  avail="pending", gap="标注集尚未构建，抽取模型未选定",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_ablation", ver="0.1", cap="特征组与模型族消融评估", layer="学科研究",
  owner="信息通信与 AI 研究院", ds="DS-05 人工智能",
  desc="通过系统消融量化各特征组与各模型族的边际贡献，检验增益在数据划分与随机种子下的稳定性，报告效应量与显著性。",
  inputs=[("dataset_ref", "字符串", "是", "数据集引用", "许可与使用条件已登记"),
          ("feature_groups", "数组", "是", "特征组定义", "非空"),
          ("model_families", "数组", "是", "候选模型族", "非空"),
          ("n_folds", "整数", "是", "交叉验证折数", "不少于 5"),
          ("n_seeds", "整数", "是", "随机种子个数", "不少于 5"),
          ("split_strategy", "枚举", "是", "划分策略", "不得使同一样本跨集合泄漏")],
  outputs=[("ablation_table", "CSV"), ("metric_distribution", "CSV"), ("effect_sizes", "CSV"), ("config", "YAML")],
  artifacts=["消融结果表 CSV", "指标分布 PNG", "DOCX 分析报告", "数据版本与配置 YAML"],
  limits="CPU 8 核或 GPU 1 张；内存 16 GB；时限 7200 秒",
  net="none",
  valid="多折交叉验证加多种子重复；效应量与显著性检验同时报告；数据版本与结果绑定；划分无泄漏",
  repro="四要素绑定并额外绑定数据版本哈希",
  ver_level="L2",
  avail="pending", gap="数据集许可未确认，算力配额未定",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_fem_solver", ver="0.1", cap="网格与时间步无关性数值求解", layer="学科研究",
  owner="物理与计算科学研究院", ds="DS-07 物理学",
  desc="求解给定力学、电磁或热学问题，给出收敛阶的数值估计与 Richardson 外推，并识别边界层区域及其加密判据。",
  inputs=[("problem_ref", "字符串", "是", "问题定义引用", "含初边值条件"),
          ("solver", "枚举", "是", "求解器", "自研或 FEniCS"),
          ("mesh_family", "数组", "是", "网格族", "至少三个递减网格"),
          ("time_steps", "数组", "否", "时间步序列", "瞬态问题必填"),
          ("analytic_ref", "字符串", "否", "解析解参照", "有则用于对照"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("convergence", "CSV"), ("mesh_scan", "CSV"), ("field", "CSV"), ("solver_src", "文件")],
  artifacts=["收敛研究 CSV", "网格与时间步扫描结果", "场分布 PNG", "DOCX 分析报告", "求解器源码"],
  limits="CPU 8 核；内存 16 GB；时限 7200 秒",
  net="none",
  valid="观测收敛阶与理论阶一致；加密后关键量变化低于登记阈值；解析解对照在容差内；高阶算法须确认数值稳定性区间",
  repro="四要素绑定；同网格与种子 L1 复现",
  ver_level="L1 / L2",
  avail="pending", gap="具体物理问题尚未选定，求解器未锁定",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_mol_property", ver="0.1", cap="分子性质预测与适用域刻画", layer="学科研究",
  owner="化学与医药研究院", ds="DS-08 化学",
  desc="计算或预测分子性质，按结构相似度、骨架类型与性质区间分箱统计误差，界定模型可信的适用域与不可信外推区。",
  inputs=[("molecules_ref", "字符串", "是", "分子结构引用", "公开数据集或已授权数据"),
          ("model_id", "字符串", "是", "性质预测模型", "已登记并记录权重哈希"),
          ("property", "枚举", "是", "目标性质", "已登记性质集合"),
          ("similarity_bins", "数组", "是", "相似度分箱边界", "非空且单调"),
          ("n_seeds", "整数", "是", "随机种子个数", "不少于 3")],
  outputs=[("error_by_bin", "CSV"), ("applicability", "CSV"), ("domain_plot", "PNG"), ("notes", "DOCX")],
  artifacts=["误差分布与适用域图 PNG", "分箱统计 CSV", "DOCX 分析报告", "数据与配置说明"],
  limits="CPU 8 核；内存 16 GB；时限 3600 秒",
  net="none",
  valid="按结构相似度分箱后的误差单调趋势可复核；适用域内外的误差差异显著且可重复；模型权重哈希与配置绑定",
  repro="四要素绑定并额外绑定模型权重哈希",
  ver_level="L2",
  avail="pending", gap="性质预测模型未选定，量化数据许可待核",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_scaffold_split", ver="0.1", cap="骨架交叉划分与骨架跃迁筛选", layer="学科研究",
  owner="化学与医药研究院", ds="DS-09 药物化学",
  desc="以骨架交叉划分避免同类泄漏，识别真实存在的骨架跃迁候选并排除仅由化学相似性导致的虚假跃迁，刻画模型在新骨架上的外推失效。",
  inputs=[("activity_ref", "字符串", "是", "活性数据集引用", "许可与使用条件已登记"),
          ("scaffold_scheme", "枚举", "是", "骨架划分方案", "已登记方案"),
          ("similarity_cutoff", "浮点", "是", "相似度阈值", "0 至 1"),
          ("ruleset_ref", "字符串", "是", "结构合理性规则集", "已定义"),
          ("n_seeds", "整数", "是", "随机种子个数", "不少于 3")],
  outputs=[("cv_results", "CSV"), ("hop_candidates", "CSV"), ("extrapolation", "CSV"), ("report", "DOCX")],
  artifacts=["骨架交叉验证结果 CSV", "跃迁候选表与评分", "适用域分析 PNG", "DOCX 分析报告"],
  limits="CPU 8 核；内存 16 GB；时限 3600 秒",
  net="none",
  valid="按骨架留出交叉验证；候选集经结构合理性规则过滤；结论中区分预测与待验证",
  repro="四要素绑定并额外绑定数据集版本哈希",
  ver_level="L2",
  avail="pending", gap="数据集许可待核，结构合理性规则未定义",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_evidence_tier", ver="0.1", cap="临床证据分层与冲突统计", layer="学科研究",
  owner="化学与医药研究院", ds="DS-10 医药学",
  desc="把证据按等级分层统计，量化不同证据层级间的冲突比例与冲突方向，识别证据链最薄弱的环节。",
  inputs=[("literature_refs", "数组", "是", "文献来源引用", "全文可访问"),
          ("tier_ruleset", "字符串", "是", "等级分类规则集", "已成文且可复核"),
          ("dual_annotators", "数组", "是", "两名独立标注者", "身份不同"),
          ("kappa_threshold", "浮点", "是", "一致性阈值", "登记值"),
          ("conflicts", "数组", "否", "临床数据引用", "需已授权")],
  outputs=[("tier_stats", "CSV"), ("conflicts", "CSV"), ("kappa", "对象"), ("guideline", "DOCX")],
  artifacts=["证据分层统计 CSV", "冲突案例集与说明", "DOCX 系统评价报告", "标注指南与标注记录"],
  limits="CPU 2 核；内存 4 GB；时限 1800 秒",
  net="仅允许经适配器的文献源",
  valid="双人独立标注一致性以 Kappa 报告并达登记阈值；证据等级判定有明确规则可复核；冲突方向可追溯到具体文献",
  repro="四要素绑定；标注结果随标注者变化，规则集版本须绑定",
  ver_level="L2",
  avail="pending", gap="临床数据授权未取得，标注规则集未成文",
  gate="样例在隔离环境通过且失败用例已覆盖"),

 dict(
  tid="tool_mujoco_rigidbody", ver="1.0", cap="刚体多体动力学仿真与稳定性分析", layer="学科研究",
  owner="物理与计算科学研究院", ds="DS-07 物理学",
  desc="用 MuJoCo 求解刚体多体系统的受控动力学响应，评估能量守恒、稳态收敛与轨迹可复现性，用于机构与悬挂系统的动力学核对。"
       "MJCF 模型资源作为工具包的静态资源随仓库分发，不在运行时下载。",
  inputs=[("model_ref", "字符串", "是", "MJCF 模型资源引用", "工具包内已登记的静态资源"),
          ("n_steps", "整数", "是", "仿真步数", "1 至 1000000"),
          ("timestep", "浮点", "是", "积分步长", "0.0001 至 0.01 秒"),
          ("init_state", "对象", "是", "初始状态", "各自由度初值在物理合理范围"),
          ("apply_impulse", "对象", "否", "施加的外力冲量", "指定自由度与冲量幅值"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("trajectory", "CSV"), ("energy", "CSV"), ("stability", "CSV"), ("energy_plot", "PNG"), ("report", "DOCX")],
  artifacts=["轨迹 CSV", "能量 CSV", "稳定性 CSV", "能量曲线 PNG", "DOCX 分析报告"],
  limits="CPU 8 核；内存 16 GB；时限 3600 秒",
  net="none",
  valid="无外力时总能量漂移不超过登记容差；稳定后速度分量趋零；同模型与种子两次运行的轨迹逐位一致",
  repro="四要素绑定；MJCF 模型资源随工具包静态分发，引擎版本由镜像 digest 与依赖锁定",
  ver_level="L1 / L2",
  avail="available", gap="无，工具包已实现并通过隔离环境样例",
  gate="已完成"),

 dict(
  tid="tool_taichi_numerics", ver="1.0", cap="可微分数值场求解与粒子输运", layer="学科研究",
  owner="物理与计算科学研究院", ds="DS-07 物理学",
  desc="用 Taichi 在 CPU 上求解一维线性对流扩散方程并模拟粒子在势阱中的输运，核对观测收敛阶与解析解的一致性。"
       "空间格式为二阶中心差分，时间格式为二阶 Heun；粒子输运采用 BAOAB 分解。",
  inputs=[("problem", "枚举", "是", "求解问题", "advection_diffusion / particle_trap"),
          ("grid_points", "整数", "是", "网格点数", "16 至 4096"),
          ("n_steps", "整数", "是", "推进步数", "1 至 100000"),
          ("diffusivity", "浮点", "是", "扩散率", "0 至 1"),
          ("velocity", "浮点", "否", "对流速度", "0 至 10"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("field", "CSV"), ("convergence", "CSV"), ("particles", "CSV"), ("profile_plot", "PNG"), ("report", "DOCX")],
  artifacts=["场分布 CSV", "收敛研究 CSV", "粒子轨迹 CSV", "场剖面 PNG", "DOCX 分析报告"],
  limits="CPU 8 核；内存 16 GB；时限 3600 秒",
  net="none",
  valid="观测收敛阶与理论阶一致；数值解与解析解偏差在容差内；粒子稳态位置方差与理论值之比在登记区间内；同参数与种子两次运行的场与粒子轨迹逐位一致",
  repro="四要素绑定；显式限定 CPU 架构，GPU 路径不参与复现",
  ver_level="L1 / L2",
  avail="available", gap="无，工具包已实现并通过隔离环境样例",
  gate="已完成"),

 dict(
  tid="tool_pymunk_rigidbody2d", ver="1.0", cap="二维刚体碰撞与接触动力学仿真", layer="学科研究",
  owner="物理与计算科学研究院", ds="DS-07 物理学",
  desc="用 Pymunk 求解二维刚体与弹性地面的接触碰撞过程，测量反弹序列、等效恢复系数与碰撞前后能量关系。"
       "地面弹性固定为 1.0，全部弹性由球侧承担，使登记的恢复系数即真实接触恢复系数。",
  inputs=[("drop_height_m", "浮点", "是", "初始下落高度", "0.001 至 100 米"),
          ("ball_mass_kg", "浮点", "是", "小球质量", "0.001 至 1000 千克"),
          ("restitution", "浮点", "是", "地面恢复系数", "0 至 1"),
          ("gravity", "浮点", "否", "重力加速度", "0.1 至 100 米每二次方秒"),
          ("n_steps", "整数", "是", "仿真步数", "10 至 1000000"),
          ("seed", "整数", "是", "随机种子", "显式登记")],
  outputs=[("trajectory", "CSV"), ("bounce_events", "CSV"), ("restitution_fit", "CSV"), ("bounce_plot", "PNG"), ("report", "DOCX")],
  artifacts=["轨迹 CSV", "落地事件 CSV", "恢复系数拟合 CSV", "反弹高度 PNG", "DOCX 分析报告"],
  limits="CPU 4 核；内存 8 GB；时限 1800 秒",
  net="none",
  valid="由反弹高度反推的等效恢复系数落在登记区间内；碰撞后总能量不超过碰撞前；同参数与种子两次运行逐位一致",
  repro="四要素绑定；摘要覆盖整条轨迹而不只是末态，接触求解的末态舍入相同但中间轨迹已不同的情况也能被判出",
  ver_level="L1 / L2",
  avail="available", gap="无，工具包已实现并通过隔离环境样例",
  gate="已完成"),
]


def render_tool(b, t):
    b.h2(t["tid"] + " " + t["cap"])
    b.table(
        ["项", "内容"],
        [
            ["标识与版本", t["tid"] + "，版本 " + t["ver"]],
            ["能力名称", t["cap"]],
            ["层级", t["layer"]],
            ["关联学科", t["ds"]],
            ["责任岗位", t["owner"]],
            ["用途", t["desc"]],
            ["产出产物类型", "、".join(t["artifacts"])],
            ["资源上限", t["limits"]],
            ["网络策略", t["net"]],
            ["输入校验规则", t["valid"]],
            ["复现绑定", t["repro"]],
            ["验证级别", t["ver_level"]],
            ["接入状态", t["avail"]],
            ["缺口说明", t["gap"]],
            ["准入条件", t["gate"]],
        ],
        [3, 13])
    b.h3("输入字段")
    b.table(
        ["字段", "类型", "必填", "含义", "取值约束"],
        [list(x) for x in t["inputs"]],
        [3, 1.6, 1.2, 5, 4])
    b.h3("输出字段")
    b.table(
        ["输出", "类型"],
        [list(x) for x in t["outputs"]],
        [7, 5])


b = Builder(
    "AI 研发公司研究工具登记册",
    "12  平台工具 学科工具 复现绑定与准入",
    "本文件是 12 号工具登记册，登记平台可调用的全部工具。02 给出 ToolSpec 的机制与运行适配器，04 给出新实验室接入清单，"
    "09 给出学科范围与研究增量；本文件给出工具本身的完整规格、输入输出字段、复现绑定与接入状态。"
    "三者分工明确：接入流程看 04，学科范围看 09，工具规格看本文件。"
)
b.p("工具是平台与真实科研之间的唯一接口。研究结论的可信度最终取决于工具是否按声明的方式运行、"
    "是否产出可复现的结果、是否在声明的边界内使用。因此每一个工具都必须登记到可以据以判定「这次运行算不算数」的程度，"
    "而不仅仅是一个可调用的名字。")

b.h1("零 适用范围与登记原则")
b.h2("两层结构")
b.p("工具分为两层。平台基础设施工具跨学科共用，承担文件、文档、检索、模型调用、容器执行、绘图与校验；"
    "学科研究工具承担具体学科的计算与验证。调度时先按能力标签匹配学科工具，再由学科工具调用平台工具。")
b.table(
    ["层", "内容", "数量", "与学科的关系"],
    [
        ["平台基础设施", "文件存取、文档生成、检索抓取、模型调用、容器执行、绘图、哈希校验", "7 项", "全学科共用，不参与学科差异"],
        ["学科研究", "按 DS 编号登记的具体研究工具", "13 项", "一对一或一对多对应学科能力位"],
    ],
    [3, 8, 2, 5])
b.h2("登记原则")
b.li([
    "未登记的工具不得被调用。调度器在硬过滤阶段即按工具登记册判定，不存在运行时探测。",
    "工具版本与能力标识分离：版本升级不改变 capability，但需重新执行准入验证。",
    "接入状态为 pending 或 blocked 的工具不得被项目调度选用，选用时返回 TOOL_NOT_REGISTERED。",
    "缺口说明不允许空值。工具未就绪时必须写明缺什么、为什么缺、由谁补。",
    "复现绑定是必填项。计算类工具缺少随机算法、种子、镜像 digest、锁文件哈希或线程数中的任何一项，工具拒绝启动。",
])
b.note("「未登记不得调用」与「缺口必须写明」是一对。后者保证待接入的工具在地图和列表里是可读的，而不是一个空白格子。前者保证项目不会出现「不知道这个结果是怎么来的」的情况。")

b.h1("一 工具规格字段")
b.p("每个工具的规格记为 ToolSpec，与 02 的运行适配器一致。规格包含标识、能力、输入输出结构、产物类型、资源上限、网络策略与校验规则。")
b.table(
    ["字段", "含义", "约束"],
    [
        ["tool_id", "工具标识，全局唯一", "小写加下划线，前缀 tool_"],
        ["version", "语义化版本", "工具版本变化即产生新规格记录"],
        ["capability", "能力名称", "跨版本保持不变"],
        ["discipline_code", "关联学科编号", "平台工具为全学科"],
        ["owner", "责任岗位", "来自 01 的组织架构"],
        ["input_schema", "输入字段的结构约束", "逐字段给出类型、必填性与取值域"],
        ["output_schema", "输出的结构与格式", "每项输出对应一类产物"],
        ["artifact_types", "产物类型清单", "与 04 交付包结构对齐"],
        ["resource_limits", "CPU、内存、时限", "登记值，超限即失败而非静默降级"],
        ["network_policy", "网络策略", "默认无出站"],
        ["validation_rules", "启动前与运行后的校验规则", "不合规参数在启动前拒绝"],
        ["reproducibility_binding", "复现绑定要素", "见 08 第二章与本章第三节"],
        ["verification", "验证方式与级别", "L1、L2、L3 的逐项映射"],
        ["availability", "接入状态", "available / pending / blocked"],
        ["gap_reason", "缺口说明", "pending 与 blocked 时必填且非空"],
        ["activation_gate", "开放调度的准入条件", "样例在隔离环境通过且失败用例已覆盖"],
    ],
    [4, 7, 6])

b.h1("二 平台基础设施工具")
b.p("这七项工具与学科无关，构成所有研究工具的底座。其中 tool_container_exec 是其他计算类工具的运行环境载体。")
b.table(
    ["tool_id", "能力", "责任岗位", "状态", "缺口说明"],
    [[t["tid"], t["cap"], t["owner"], t["avail"], t["gap"]] for t in PLATFORM],
    [4, 5, 4, 2, 5])

b.h1("三 学科研究工具")
b.p("下表给出十三个学科研究工具与接入状态。逐条完整规格见第四章。")
b.table(
    ["tool_id", "能力", "学科", "接入顺序", "状态", "缺口说明"],
    [
        ["tool_comm_sim", "数字基带链路仿真与误码性能评估", "DS-06 通信工程", "1", "available", "无，首单即以本学科为主线"],
        ["tool_ablation", "特征组与模型族消融评估", "DS-05 人工智能", "2", "pending", "数据集许可未确认，算力配额未定"],
        ["tool_eda_flow", "综合布局布线多工艺角扫描", "DS-03 集成电路设计与集成系统", "3", "pending", "PDK 版本未锁定，工艺角集合未定义"],
        ["tool_spice_pd", "电源域阻抗与去耦网络分析", "DS-01 电子系统学", "4", "pending", "SPICE 模型库与叠层参数未就位"],
        ["tool_fixed_point_frontend", "多速率采集前端定点仿真", "DS-02 电子信息工程", "5", "pending", "定点模型的目标器件位宽与缩放方案未指定"],
        ["tool_retrieval_eval", "检索 抽取与引用可核验率评估", "DS-04 信息工程", "6", "pending", "标注集尚未构建，抽取模型未选定"],
        ["tool_fem_solver", "网格与时间步无关性数值求解", "DS-07 物理学", "7", "pending", "具体物理问题尚未选定，求解器未锁定"],
        ["tool_scaffold_split", "骨架交叉划分与骨架跃迁筛选", "DS-09 药物化学", "8", "pending", "数据集许可待核，结构合理性规则未定义"],
        ["tool_mol_property", "分子性质预测与适用域刻画", "DS-08 化学", "9", "pending", "性质预测模型未选定，量化数据许可待核"],
        ["tool_evidence_tier", "临床证据分层与冲突统计", "DS-10 医药学", "10", "pending", "临床数据授权未取得，标注规则集未成文"],
        ["tool_mujoco_rigidbody", "刚体多体动力学仿真与稳定性分析", "DS-07 物理学", "11", "available", "无，工具包已实现并通过隔离环境样例"],
        ["tool_taichi_numerics", "可微分数值场求解与粒子输运", "DS-07 物理学", "12", "available", "无，工具包已实现并通过隔离环境样例"],
        ["tool_pymunk_rigidbody2d", "二维刚体碰撞与接触动力学仿真", "DS-07 物理学", "13", "available", "无，工具包已实现并通过隔离环境样例"],
    ],
    [4, 5.5, 4.5, 1.6, 2, 6])
b.note("接入顺序与 09 第一章总表一致。其中 tool_comm_sim 与三个开源数值引擎工具为 available，"
       "其余九项均为 pending 并写明缺口。这样平台从第一天起呈现完整的学科能力地图，"
       "而工程投入集中在一条链路上。")

b.h1("四 逐工具规格")
b.h2("第一层 平台基础设施工具")
for t in PLATFORM:
    render_tool(b, t)
b.h2("第二层 学科研究工具")
for t in DISCIPLINE:
    render_tool(b, t)

b.h1("五 工具与实验室能力的映射")
b.p("09 登记的是学科能力位，本文件登记的是工具。两者通过 ToolCapability 关联：一条实验室能力可以由多个工具支撑，一个工具也可以支撑多个能力。")
b.table(
    ["实验室能力", "学科", "支撑工具", "缺工具时的影响"],
    [
        ["lab_comm_theory", "DS-06", "tool_comm_sim", "首单无法执行"],
        ["lab_ai_eval", "DS-05", "tool_ablation、tool_plot", "消融结论无法产出"],
        ["lab_ic_flow", "DS-03", "tool_eda_flow", "帕累托前沿无法产出"],
        ["lab_pdn", "DS-01", "tool_spice_pd、tool_plot", "去耦容值区间无法产出"],
        ["lab_dsp_frontend", "DS-02", "tool_fixed_point_frontend、tool_plot", "级间参数分配无法产出"],
        ["lab_info_science", "DS-04", "tool_retrieval_eval", "检索质量无法评估"],
        ["lab_numerics", "DS-07", "tool_fem_solver、tool_plot、tool_mujoco_rigidbody、tool_taichi_numerics、tool_pymunk_rigidbody2d", "收敛性研究无法产出"],
        ["lab_chem_domain", "DS-08", "tool_mol_property", "适用域无法刻画"],
        ["lab_medchem", "DS-09", "tool_scaffold_split、tool_mol_property", "骨架跃迁候选无法筛选"],
        ["lab_medicine", "DS-10", "tool_evidence_tier", "证据冲突无法统计"],
    ],
    [4, 2.5, 6, 5.5])
b.li([
    "实验室能力的 availability 由其依赖工具的 availability 推导。任一必需工具为 pending，能力即为 pending。",
    "能力的 gap_reason 汇总自各工具的 gap_reason，不得与工具登记不一致。",
    "支撑工具全部为 available 时，能力仍需通过 activation_gate 才能开放调度。工具就绪不等于能力就绪。",
])

b.h1("六 复现绑定总表")
b.p("所有计算类工具共享同一套复现绑定要素，取值与 08 第二章一致。工具规格中的 reproducibility_binding 字段逐项对照本表。")
b.table(
    ["要素", "取值", "记录字段", "缺失时行为"],
    [
        ["随机算法", "numpy Generator 配 PCG64", "rng_algorithm", "工具拒绝启动"],
        ["种子", "显式登记，派生流用 SeedSequence.spawn", "seed、derived_seeds", "工具拒绝启动"],
        ["运行环境", "按 digest 固定的镜像", "image_digest", "运行记录标记不可复现"],
        ["依赖锁定", "含传递依赖哈希的锁文件", "toolchain_lock_sha256", "运行记录标记不可复现"],
        ["线程数", "固定为 1 或显式声明实际值", "thread_count", "运行记录标记不可复现"],
        ["浮点模式", "IEEE 754 双精度，禁快速数学", "float_mode", "运行记录标记不可复现"],
        ["额外绑定", "数据集版本、模型权重哈希、PDK 版本", "各工具自定义", "该工具标记不可复现"],
    ],
    [3, 7, 4, 4])
b.li([
    "依赖集合本身不进锁文件。锁文件只含复现绑定六要素的取值，不含 pip 包名 —— 扩展锁文件格式会让全部存量工具的 toolchain_lock_sha256 发生漂移。"
    "引擎与库的版本由运行镜像的 digest 与 requirements.txt 共同锁定，二者缺一即视为环境未锁定。",
    "非计算类工具（文件存取、文档生成、检索抓取、模型调用）在其规格中标注复现绑定为不适用，但模型调用仍须绑定配置版本与输入摘要。",
    "复验方必须按 digest 重新拉取镜像，不得复用执行方缓存。",
    "复验环境与执行环境不得共享同一宿主机或同一可写卷，共享时该次复验不构成独立复验，须在记录中注明。",
])

b.h1("七 版本管理")
b.table(
    ["变更", "是否改变 capability", "是否重跑准入验证", "是否重做复现绑定"],
    [
        ["修正输入校验或参数说明", "否", "是", "否"],
        ["更换算法实现但输出语义不变", "否", "是", "是"],
        ["更换算法实现且输出语义变化", "是", "是，且视为新工具", "是"],
        ["扩大资源上限", "否", "是", "否"],
        ["缩小支持的输入范围", "否", "是", "否"],
        ["新增可选输出字段", "否", "是", "否"],
    ],
    [6, 4, 4, 4])
b.li([
    "工具升级产生新的版本记录，历史运行记录仍指向旧版本，不就地修改。",
    "能力标识变化意味着旧能力位不再被支撑，须重新走登记与准入流程。",
    "版本升级后原准入验证记录失效，能力回到 pending 直至新版本通过验证。",
    "运行记录引用 tool_version 与 image_digest；工具版本与运行记录不匹配时返回 TOOL_VERSION_STALE。",
])

b.h1("八 工具接入清单")
b.p("本节规定新建一个工具的落地步骤。04 的新实验室接入清单规定的是学科能力的开放，两者不同：工具接入是实验室接入的前置。")
b.li([
    "第一步，定义 ToolSpec：标识、能力、输入输出结构、产物类型、资源上限、网络策略与校验规则逐项写明。",
    "第二步，确定归属：登记责任岗位与关联学科，指定该工具由哪个岗位负责。",
    "第三步，准备样例：真实样例输入、失败样例输入与预期输出，失败样例必须覆盖超时、非零退出、输出缺失与越权。",
    "第四步，绑定复现要素：镜像 digest、锁文件哈希、随机算法与线程数固定下来，缺一即无法通过。",
    "第五步，在隔离环境运行样例，产出运行记录与验证记录。",
    "第六步，编写验证用例：按第八章的验收项逐条通过，用例与工具规格一同登记。",
    "第七步，注册并置为 pending，填写缺口说明，通过准入验证后转为 available。",
    "第八步，纳入工具清单与实验室能力映射，使调度器可以按能力标签匹配到它。",
])
b.note("第七步刻意要求先注册为 pending 再转为 available，而不是验证通过后直接注册。"
       "这样工具从登记到可用的全过程在系统里是可见的，地图上的待接入标识与缺口说明因此有据可查，而不是前端硬编码。")

b.h1("九 与既有文档的关系")
b.table(
    ["本文件内容", "对应既有文档", "是否重复"],
    [
        ["ToolSpec 机制与运行适配器", "02 运行适配器", "不重复，02 权威"],
        ["复现绑定要素与判定细则", "08 第二、三章", "不重复，08 权威"],
        ["学科范围与研究增量", "09 学科范围登记表", "不重复，09 权威"],
        ["实验室接入流程", "04 新实验室接入清单", "不重复，04 权威；本文件是工具级前置"],
        ["交付包结构与产物类型", "04 文件格式与交付包结构", "不重复，04 权威"],
        ["工具接口面", "06 端点目录", "不重复，06 权威"],
        ["调度时的工具可用性判定", "11 智能体调度", "不重复，11 权威"],
    ],
    [4, 6, 6])

b.h1("十 本文件的验收")
b.table(
    ["编号", "检查项", "通过条件"],
    [
        ["T01", "登记完整", "全部 20 项工具均有完整 ToolSpec，输入输出字段、产物类型、资源上限、网络策略、校验规则无空缺"],
        ["T02", "未登记不得调用", "调用未登记工具返回 TOOL_NOT_REGISTERED"],
        ["T03", "缺口非空", "全部 9 项 pending 工具的 gap_reason 非空且指向具体缺失物"],
        ["T04", "待接入不可调度", "pending 工具被项目调度选用时返回 TOOL_NOT_REGISTERED"],
        ["T05", "能力状态一致", "实验室能力的 availability 与其依赖工具的 availability 推导一致"],
        ["T06", "复现绑定完整", "计算类工具缺少随机算法、种子、镜像 digest、锁文件哈希或线程数时拒绝启动"],
        ["T07", "版本不覆盖", "工具升级产生新版本记录，历史运行记录不被就地修改"],
        ["T08", "升级重验", "版本升级后原准入验证记录失效，能力回到 pending 直至重新验证"],
        ["T09", "版本不匹配可检", "运行记录与当前工具版本不匹配时返回 TOOL_VERSION_STALE"],
        ["T10", "资源上限强制", "超出登记的 CPU、内存或时限即失败，不静默降级"],
        ["T11", "网络策略强制", "工具出站请求仅限 network_policy 允许的目标，私网与回环地址被拒"],
        ["T12", "验证用例在册", "每个 available 工具均有对应验证用例并通过；每个工具均有失败样例覆盖超时、非零退出、输出缺失与越权"],
        ["T13", "首单唯一激活", "首单交付物仅覆盖 tool_comm_sim，其余 19 项工具不出现在首单交付包中"],
    ],
    [2, 4, 12])

b.save("12-research-tool-registry.docx")
print("saved 12")
