# -*- coding: utf-8 -*-
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _build import Builder
import _db_schema as DB

b = Builder(
    "AI 研发公司数据模型与部署配置",
    "13  表结构 迁移规则与运行配置",
    "本文件是 02 技术架构的执行级落地：给出关系库全部 51 张表的字段与约束、迁移规则、"
    "部署拓扑、服务清单、环境变量、启动顺序与健康检查。02 定义模块边界，本文件定义存储与运行形态；"
    "06 定义接口面，本文件定义接口面之下的数据落点。三者共同构成可开工的实现基线。"
)

# ============================================================
b.h1("零 适用范围与基本约定")
b.li([
    "本文件描述持久化与运行形态，不重复描述业务流程。业务流程见 02，接口面见 06，"
    "验收与阶段划分见 04，复现与容差见 08，工具登记见 12。",
    "关系库为唯一权威存储。向量索引、缓存与派生索引均为可选派生，可从权威数据重建，"
    "重建不得改变任何条目状态，详见 10 记忆模型。",
    "本平台为单用户自用形态，company_id 恒为 org_1，不参与路由、隔离与计费；"
    "组织是能力载体而非权限边界，权限边界见 07 第一章。",
    "所有金额与预算使用 numeric(18,6)，不使用浮点；所有时间使用 timestamptz 存 UTC；"
    "所有哈希使用小写十六进制 sha256。",
    "所有表均带 created_at；可变表带 updated_at；带并发控制的表带 revision 整数列。",
])

b.h2("命名约定")
b.table(
    ["对象", "规则", "示例"],
    [
        ["表名", "小写蛇形，单数名词，与 02 实体名对应", "acceptance_criterion"],
        ["列名", "小写蛇形，语义明确", "requirement_version_id"],
        ["主键列", "以 _id 结尾，取业务可读标识", "task_id"],
        ["业务标识前缀", "p_ 项目、t_ 任务、run_ 运行、mem_ 记忆、evt_ 事件、trace_ 链路、rev_ 复核",
         "t_comm_07"],
        ["外键列", "以被引用表的 _id 列名命名", "owner_agent_id → agent.agent_id"],
        ["布尔列", "以 is_ 或语义过去式命名，不用缩写", "mandatory、released、degraded"],
        ["枚举列", "小写下划线，取值集合在本文与 06 中登记", "status: draft / frozen / superseded"],
        ["时间列", "以 _at 结尾", "created_at、finished_at"],
        ["哈希列", "以 _sha256 或 _digest 结尾", "toolchain_lock_sha256、runtime_digest"],
        ["JSON 列", "承载结构不定的载荷，不承载需查询或需约束的数据", "payload、results"],
    ],
    [2.4, 6, 4.6])
b.note("JSONB 列只用于显示与索引所需的载荷。凡是需要统计、过滤或外键约束的数据一律建为独立列，"
       "不得以 JSONB 代替规范化建模；这是可迁移性、可审计性与可回滚的共同前提。")

# ============================================================
b.h1("一 数据库 schema")
b.p("共 51 张表，按七组组织。每张表给出字段、类型、可空性、约束与说明，表后列出索引与额外约束。"
    "本节是 Alembic 迁移脚本与 ORM 模型的直接依据，表名与列名不得在实现中另行命名。")

for _grp, _tabs in DB.TABLES:
    b.h2(_grp)
    for _t in _tabs:
        _name, _cn, _cols, _idx = _t
        b.h3(_name + "（" + _cn + "）")
        b.table(
            ["字段", "类型", "可空", "约束", "说明"],
            [[f, t, nu, c, d] for (f, t, nu, c, d) in _cols],
            [3, 2.6, 1, 3.4, 6])
        b.note("索引与额外约束：" + "；".join(_idx) + "。")

b.h2("与 02 实体集合的对应")
b.p("02 的核心实体表为封闭清单，本文的表与之逐一对应，不增不减。下表给出两处需要说明的合并，"
    "其余实体与表为一一对应，命名按第二章约定转换。")
b.table(
    ["02 实体", "13 中的落点", "说明"],
    [
        ["CapabilityAvailability", "capability_availability 表", "同时承载实验室与工具两类接入状态，由 subject_type 区分"],
        ["ToolInvocation", "run 表", "工具调用即一次运行，run 表已含 tool_id、tool_version、attempt、exit_code、"
         "input_digests、output_refs、logs_ref 与 validation_results，字段完全覆盖 ToolInvocation 的语义，"
         "不再另立一张表以免同一事实两处落库"],
        ["MemorySource", "memory_source 表", "记忆条目与来源引用为一对多，独立成表便于按来源追溯与撤回"],
        ["TestResult", "test_result 表", "复核登记的逐项验收结果，decision 沿用 accepted、rework、blocked 三值"],
        ["ProjectSettings", "project_settings 表", "与 project 一对一，独立成表避免主表宽化"],
    ],
    [3.2, 3.4, 9.4])
b.note("ModelInvocation 对应 model_invocation 表；Job 对应 job 表；JobLease 对应 job_lease 表；"
       "Outbox 对应 outbox 表；AuditEntry 对应 audit_entry 表；ReleaseItem 对应 release_item 表；"
       "Decision 对应 decision 表；ActionItem 对应 action_item 表；Citation 对应 citation 表；"
       "MeetingStatement 对应 meeting_statement 表；AcceptanceCriterion 对应 acceptance_criterion 表；"
       "TaskDependency 对应 task_dependency 表；TaskCriterion 对应 task_criterion 表；"
       "Clarification 对应 clarification 表；Direction 对应 direction 表；RequirementVersion 对应 requirement_version 表；"
       "Membership 对应 membership 表；Role 对应 role 表；Department 对应 department 表；"
       "Organization 对应 organization 表；ModelProfile 对应 model_profile 表；Project 对应 project 表；"
       "Thread 对应 thread 表；Message 对应 message 表；Meeting 对应 meeting 表；"
       "KnowledgeSource 对应 knowledge_source 表；MemoryEntry 对应 memory_entry 表；"
       "Approval 对应 approval 表；Review 对应 review 表；Release 对应 release 表；Signoff 对应 signoff 表；"
       "Event 对应 event 表；Artifact 对应 artifact 表；ArtifactVersion 对应 artifact_version 表；"
       "Evidence 对应 evidence 表；Run 对应 run 表；Task 对应 task 表；Agent 对应 agent 表；"
       "Tool 对应 tool 表；ToolVersion 对应 tool_version 表；ToolCapability 对应 tool_capability 表；"
       "Lab 对应 lab 表；LabCapability 对应 lab_capability 表；Milestone 对应 milestone 表；"
       "AgentProfile 对应 agent_profile 表；DispatchDecision 对应 dispatch_decision 表。")

# ============================================================
b.h1("二 数据完整性规则")
b.h2("唯一性与引用")
b.li([
    "所有外键列均建物理外键约束，删除一律 RESTRICT，不使用级联删除；产物、事件、运行与审计记录只归档不删除。",
    "project 内的 key、requirement_version 内的 version_no、task 内的 key 等业务键由唯一约束保证，不依赖应用层检查。",
    "自引用列仅四处：department.parent_department_id、agent.manager_agent_id、task.parent_task_id、"
    "memory_entry.supersedes；自引用成环在写入时以递归 CTE 检出并拒绝。",
])
b.h2("状态与并发")
b.li([
    "revision 整数列用于乐观并发。更新语句必须带 expected_revision，命中行数为零即返回 409 REVISION_CONFLICT。",
    "状态迁移只允许通过 06 的 transitions 类接口进行，直接 UPDATE status 属违规，"
    "由状态机校验表在服务端代码中集中实现，不散落在各端点。",
    "带 status 的表均不提供物理删除接口；状态为 archived、retracted、superseded 即为终态，只读。",
])
b.h2("幂等与去重")
b.li([
    "幂等键落在对应业务表：action_item.idempotency_key 唯一；指令、复核、签收、运行提交等幂等键落在事件表旁的幂等记录。",
    "run 表以 (task_id, attempt) 唯一，是运行结果去重的最终依据，优先于幂等键；"
    "job_lease 以 lease_token 唯一并带 generation 代次，防止过期 Worker 覆盖新结果。",
    "event 表以 (project_id, seq) 唯一，seq 由数据库序列按项目分配，写入与 outbox 在同一事务内完成。",
])

# ============================================================
b.h1("三 迁移规则")
b.h2("工具与目录")
b.li([
    "迁移脚本位于 infra/migrations，由 Alembic 管理，脚本文件名格式为 <revision>_<摘要>.py，摘要用下划线连接的小写英文。",
    "ORM 模型位于 packages/db，实体到表的映射集中在一处定义，禁止在业务模块中裸写 SQL 拼接表名。",
    "schema 变更只经由迁移脚本，不使用 create_all 之类运行时建表；容器启动时执行 alembic upgrade head。",
])
b.h2("变更分类与兼容规则")
b.table(
    ["变更类型", "判定", "迁移要求", "兼容窗口"],
    [
        ["新增表", "无既有表受影响", "直接建表", "即时"],
        ["新增可空列", "既有写入路径不传该列", "ADD COLUMN，不带 DEFAULT", "即时"],
        ["新增非空列", "既有写入路径必须传值", "分三步：加可空列 → 回填 → 改非空并加约束", "两步之间须等全部实例升级"],
        ["加索引", "不改变读写语义", "CREATE INDEX CONCURRENTLY，不加锁写", "即时"],
        ["加约束", "既有数据必须已满足", "先校验再 ADD CONSTRAINT", "即时"],
        ["改类型", "存在语义变化或数据改写", "新建列回填再切换，禁止原地改类型", "需停写窗口或双写"],
        ["删列", "无任何实现与契约引用", "先标 deprecated 两版再物理删除", "至少两个发布周期"],
        ["改约束", "唯一键、必填、外键", "按新增约束流程先校验数据", "即时"],
    ],
    [2.2, 3, 5.4, 3.4])
b.li([
    "破坏性变更必须先改 06 契约再改迁移脚本；顺序反了视为契约违规，CI 契约测试失败。",
    "任何迁移都必须可在已生产数据上成功执行，不得依赖仅在空库成立的假设；"
    "迁移脚本须在 CI 中对上一发布版本的快照数据跑通。",
    "迁移不写业务数据回填以外的副作用；回填用独立脚本并可重复执行（幂等）。",
    "大表加索引与删列在低峰执行，执行前做快照；执行失败可回滚，"
    "禁止使用不可逆的 DROP COLUMN 作为迁移的最终形态。",
])

# ============================================================
b.h1("四 部署拓扑与服务清单")
b.h2("拓扑")
b.p("一期为单机 Docker Compose 形态，五类进程加两类外部依赖。全部服务在同一台宿主机上，"
    "通过服务名互相寻址；宿主机按 08 要求与执行环境隔离，复验环境不得与执行环境共享宿主机或可写卷。")
b.table(
    ["服务", "职责", "对外端口", "依赖", "副本"],
    [
        ["web", "CEO 控制台与像素地图前端，静态资源", "8080", "api", "1"],
        ["api", "鉴权、业务命令与查询、事件订阅 SSE、契约实现", "8000", "postgres、minio、redis", "1"],
        ["worker", "模型调用、工具作业、调度派发、资料抓取", "无", "postgres、minio、redis、模型端点", "2"],
        ["scheduler", "派发循环、租约回收、超时检查", "无", "postgres", "1"],
        ["migrate", "一次性任务，执行 alembic upgrade head 后退出", "无", "postgres", "按需"],
        ["postgres", "权威关系库，承载全部 51 张表", "5432（内网）", "—", "1"],
        ["minio", "S3 兼容对象存储，产物、日志、附件、记忆内容", "9000（内网）", "—", "1"],
        ["redis", "会话缓存、分布式锁、限流计数、SSE 扇出", "6379（内网）", "—", "1"],
    ],
    [1.8, 6, 2.4, 4, 1.4])
b.note("api 与 worker 同镜像不同入口命令，共享 packages/db、packages/contracts、packages/adapters，"
       "避免模型适配器与工具执行逻辑在两份代码里漂移。")

b.h2("目录布局")
b.table(
    ["目录", "内容", "归属"],
    [
        ["apps/web", "React 控制台与 PixiJS 像素地图", "前端"],
        ["apps/api", "FastAPI 应用、路由、鉴权中间件、SSE", "后端"],
        ["apps/worker", "作业循环、模型适配器、工具执行、调度器", "后端"],
        ["packages/contracts", "openapi.yaml、events.yaml、生成的客户端类型", "契约"],
        ["packages/db", "ORM 模型、迁移脚本、仓储层", "后端"],
        ["packages/adapters", "模型、工具、存储、检索的外部适配器", "后端"],
        ["packages/shared", "信封、枚举、错误码、ID 生成、时钟", "后端"],
        ["toolpacks", "按工具能力封装输入检查、受控执行与输出解析", "后端"],
        ["infra", "Docker Compose、环境变量样例、镜像与迁移", "基础设施"],
        ["docs", "本开发文档包的生成脚本与文档", "文档"],
    ],
    [3.4, 8, 2.6])

# ============================================================
b.h1("五 环境变量清单")
b.p("所有环境变量在 infra/.env.example 中给出样例，实际值放在 infra/.env，不入库、不进镜像、不进日志。"
    "启动时校验必填项，缺失即拒绝启动并指名变量名，不允许以默认值兜底。")
b.table(
    ["变量", "所属服务", "必填", "默认值", "说明"],
    [
        ["APP_ENV", "全部", "是", "development", "development、test 或 production"],
        ["DATABASE_URL", "api、worker、scheduler、migrate", "是", "—", "PostgreSQL 连接串"],
        ["DATABASE_POOL_SIZE", "api、worker", "否", "10", "每进程连接池上限"],
        ["OBJECT_STORE_ENDPOINT", "api、worker", "是", "—", "S3 兼容端点"],
        ["OBJECT_STORE_BUCKET", "api、worker", "是", "—", "对象桶名"],
        ["OBJECT_STORE_ACCESS_KEY", "api、worker", "是", "—", "对象存储访问密钥"],
        ["OBJECT_STORE_SECRET_KEY", "api、worker", "是", "—", "对象存储密钥"],
        ["REDIS_URL", "api、worker、scheduler", "是", "—", "Redis 连接串"],
        ["SESSION_SECRET", "api", "是", "—", "会话 Cookie 签名密钥，32 字节以上"],
        ["ROOT_USER_TOKEN", "api", "是", "—", "单用户 root 身份的初始令牌，仅首次启动使用"],
        ["MODEL_ADAPTER_BASE_URL", "worker", "是", "—", "外部模型端点基址"],
        ["MODEL_ADAPTER_API_KEY", "worker", "是", "—", "外部模型密钥，由服务端秘密管理保管"],
        ["MODEL_ADAPTER_TIMEOUT", "worker", "否", "120", "单次模型调用超时秒数"],
        ["MODEL_ADAPTER_MAX_RETRIES", "worker", "否", "2", "单次模型调用最大重试次数"],
        ["AGENT_TOKEN_TTL", "api", "否", "900", "智能体工作负载令牌有效期秒数"],
        ["SERVICE_TOKEN_TTL", "api", "否", "7200", "服务令牌有效期秒数，最长 2 小时"],
        ["DOWNLOAD_TICKET_TTL", "api", "否", "300", "下载凭据有效期秒数"],
        ["JOB_LEASE_SECONDS", "worker、scheduler", "否", "300", "作业租约时长秒数"],
        ["JOB_LEASE_MAX", "worker、scheduler", "否", "1800", "租约最长续约时长秒数"],
        ["SCHEDULER_INTERVAL", "scheduler", "否", "5", "调度循环间隔秒数"],
        ["SCHEDULER_MAX_CONCURRENCY", "scheduler", "否", "4", "全局并发上限"],
        ["CONTAINER_RUNTIME", "worker", "是", "—", "容器运行时接口地址"],
        ["TOOL_IMAGE_REGISTRY", "worker", "否", "local", "工具镜像仓库地址"],
        ["TOOL_DEFAULT_TIMEOUT", "worker", "否", "3600", "工具默认超时秒数"],
        ["TOOL_DEFAULT_MEMORY_MB", "worker", "否", "2048", "工具默认内存上限"],
        ["SSRF_ALLOWLIST", "worker", "否", "—", "公网检索允许的域名或网段，逗号分隔"],
        ["RATE_LIMIT_PER_MINUTE", "api", "否", "600", "单主体每分钟调用上限"],
        ["LOG_LEVEL", "全部", "否", "INFO", "日志级别"],
        ["LOG_FORMAT", "全部", "否", "json", "json 或 text"],
        ["OTEL_EXPORTER_OTLP_ENDPOINT", "api、worker", "否", "—", "OpenTelemetry 导出端点"],
        ["BACKUP_DIR", "migrate、scheduler", "否", "/var/backups/aird", "备份落盘目录"],
        ["RETENTION_DAYS", "scheduler", "否", "365", "默认保留天数，项目配置可覆盖"],
        ["VECTOR_INDEX_ENABLED", "api、worker", "否", "false", "是否启用向量索引派生层"],
    ],
    [3.6, 3, 1.2, 2.2, 6.4])
b.note("凭据类变量一律从部署环境的秘密管理注入，不写入仓库、镜像层、日志或事件载荷；"
       "模型端点与密钥不得出现在提示词中。轮换后旧会话令牌与服务令牌自然失效，无需清库。")

# ============================================================
b.h1("六 启动顺序与健康检查")
b.h2("启动顺序")
b.li([
    "第一步：postgres、minio、redis 就绪，等待健康检查通过。",
    "第二步：migrate 执行 alembic upgrade head，版本表记录当前 schema 版本。",
    "第三步：api 就绪并通过健康检查，同时完成种子数据写入。",
    "第四步：worker 与 scheduler 启动；scheduler 在 api 健康前只做租约回收不做派发。",
    "第五步：web 就绪并通过健康检查，对外提供服务。",
    "任一步骤失败即整体启动失败，不允许降级启动；健康检查失败的重启策略为自动重启三次后转为等待人工介入。",
])
b.h2("健康检查")
b.table(
    ["检查项", "路径", "判定", "失败后果"],
    [
        ["存活", "GET /healthz", "进程可响应即通过", "不通过则容器重启"],
        ["就绪", "GET /readyz", "数据库可查询、对象存储可列举、Redis 可 ping", "不通过则从负载均衡摘除，不接流量"],
        ["依赖明细", "GET /healthz/deps", "逐项返回依赖状态与延迟", "仅供观测，不影响就绪判定"],
        ["契约版本", "GET /healthz/contract", "返回当前 openapi 版本与事件目录版本", "与数据库记录的版本不一致则拒绝启动"],
    ],
    [1.8, 3.4, 5, 3.6])
b.note("就绪检查只做轻量探测，不得在健康检查路径中触发模型调用或工具执行，"
       "否则工具不可用会导致整个平台被判不可用。")

# ============================================================
b.h1("七 对象存储与文件布局")
b.p("对象存储承载产物、日志、附件、记忆内容与交付包，按用途分前缀，前缀对应权限与保留策略。")
b.table(
    ["前缀", "内容", "不可变性", "保留策略", "访问方式"],
    [
        ["artifacts/", "产物版本与预览", "写入后不可变", "按项目配置", "经下载凭据发放短有效期链接"],
        ["logs/", "运行日志", "写入后不可变", "按项目配置", "经受控读取接口"],
        ["attachments/", "上传附件与资料", "写入后不可变", "按数据分级留存", "经权限校验的下载凭据"],
        ["memory/", "记忆条目正文", "写入后不可变，新版本另存", "按 10 的留存表", "仅经记忆召回接口"],
        ["releases/", "交付包与 manifest", "写入后不可变", "永久保留", "经签收后凭据下载"],
        ["backups/", "数据库备份与归档", "不可变", "永久保留", "仅运维访问"],
    ],
    [2.2, 3.2, 2.4, 2.6, 4.2])
b.li([
    "对象键格式为 <前缀>/<project_id>/<yyyymm>/<对象标识>，project_id 缺失的资料走 attachments/global/。",
    "每个对象写入时同时记录 sha256 与 size_bytes 到 artifact_version，下载时按需校验，不一致即返回 422 ARTIFACT_HASH_MISMATCH。",
    "对象存储不直接对外暴露；所有下载经 api 换发短有效期凭据，凭据绑定主体与对象，不做永久授权。",
    "restricted 级对象不出现在任何日志与事件载荷中，审计只记录引用标识。",
])

# ============================================================
b.h1("八 备份与恢复")
b.li([
    "备份三类：关系库全量与 WAL 归档、对象存储版本清单与校验和、契约与迁移脚本的版本快照。",
    "关系库每日全量加连续 WAL 归档，保留 30 天；对象存储每日列举一次并记录全量 sha256 清单，保留 90 天。",
    "备份完成后必须做一次恢复演练：在独立环境完整恢复并通过 08 的环境固定校验，"
    "演练失败即视为备份不可用，须在下一周期修复。",
    "恢复顺序：先恢复关系库至目标时点，再按 artifact_version 清单校验并回填对象存储，"
    "最后比对全量 sha256，差异项标记为待复算而非静默通过。",
    "备份文件加密存放，密钥与备份分开管理；备份访问记入 audit_entry。",
])

# ============================================================
b.h1("九 本文件的验收")
b.table(
    ["编号", "检查项", "通过条件"],
    [
        ["D01", "表清单完整", "本文 51 张表与 02 核心实体一一对应，无遗漏实体，无多余实体"],
        ["D02", "字段可落地", "全部 483 个字段可直接转为 ORM 列定义，类型与约束无歧义"],
        ["D03", "外键闭合", "所有 FK 列指向本文存在的表，删除策略一致为 RESTRICT"],
        ["D04", "唯一约束覆盖", "全部业务键与去重键有对应唯一约束，应用层不重复校验"],
        ["D05", "并发可用", "带 revision 的表在并发更新下返回 409 而非静默覆盖"],
        ["D06", "迁移可重入", "迁移在上一版本快照数据上可重复执行成功"],
        ["D07", "迁移不改契约", "破坏性变更均先改 06 再改迁移，CI 契约测试通过"],
        ["D08", "环境变量齐全", "infra/.env.example 覆盖本文全部变量，必填项缺失时拒绝启动"],
        ["D09", "健康检查分层", "存活、就绪、依赖明细三类路径行为符合本文判定"],
        ["D10", "凭据不入库", "全库检索无 API 密钥、模型密钥、数据库口令明文"],
        ["D11", "对象不可变", "产物与记忆正文写入后不可原地覆盖，均为新版本"],
        ["D12", "备份可恢复", "恢复演练在独立环境完成并通过校验，差异项可定位"],
        ["D13", "计数一致", "06 的 84 端点、50 事件、35 错误码与 02 实体映射无缺漏"],
    ],
    [1.4, 4, 8.6])

b.save("13-data-model-and-deployment-spec.docx")
print("saved 13")
