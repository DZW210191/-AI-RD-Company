# AI-RD-Company

AI 研发公司（AI-RD-Company）的设计文档与平台实现。

| 目录 | 内容 |
|---|---|
| `AI-RD-Company-Development-Kit/` | 15 份中文设计文档（docx）与生成源码 `_src/` |
| `AI-RD-Company-Platform/` | 平台实现（FastAPI + SQLAlchemy），阶段 0–4 已完成，阶段 5 进行中 |

## 设计文档索引

| 文档 | 主题 |
|---|---|
| 00 | 决策登记册（D01–D12） |
| 01 | 产品与组织 |
| 02 | 技术架构 |
| 03 / 03b | 像素总部设计与视觉规范 |
| 04 | 实施与验收（六阶段任务清单） |
| 05 | 开发提示词 |
| 06 | API 与事件契约（84 端点 / 50 事件 / 35 错误码） |
| 07 | 安全模型 |
| 08 | 可复现性与容差（统计判定口径） |
| 09 | 学科范围与能力 |
| 10 | 记忆模型 |
| 11 | 智能体调度 |
| 12 | 研究工具登记册（17 项工具 / T01–T13） |
| 13 | 数据模型与部署规格（51 表 / 483 字段） |

文档由 `_src/_build.py` 生成，`_src/_verify.py` 与 `_src/_verify13.py` 做全库一致性校验。

## 平台实现

技术栈：Python 3.12、FastAPI、SQLAlchemy 2.x、SQLite（开发）/ PostgreSQL（部署）、Alembic 迁移。

```
AI-RD-Company-Platform/
  apps/api/          API 路由（严格对齐 06 契约，不新增端点）
  apps/web/          像素总部前端（React + PixiJS）
  apps/worker/       作业执行器
  packages/db/       51 张表的 ORM 模型、种子数据、工具规格表
  packages/shared/   权限、任务状态机、调度、作业租约、事件、工具注册表
  packages/adapters/ 模型适配、工具执行层、运行隔离、网络策略、Worker
  packages/contracts/ 契约单一来源（生成 openapi / events / errors）
  toolpacks/         学科工具包（tool_comm_sim 为首个真实仿真工具）
  infra/             部署编排（Dockerfile / compose / 环境变量模板）
  scripts/           工具版本运维、首单端到端、阶段 4 交付闭环、部署自检
  tests/             222 例集成测试
```

### 阶段进度

| 阶段 | 内容 | 验收 |
|---|---|---|
| 0 | 契约冻结与 51 表数据层 | ✅ |
| 1 | 流程骨架、调度、记忆与租约层 | ✅ |
| 2 | 外部模型适配、资料检索、记忆知识库、消息会议与时间线 | ✅ |
| 3 | 工具登记规格、运行隔离与产物证据、首次真实通信仿真 | ✅ |
| 4 | 像素总部、打包与独立复核签收 | ✅ |
| 5 | 部署运维与 A01–A09 验收 | 进行中 |

### 本地运行

```bash
cd AI-RD-Company-Platform
pip install -r requirements.txt
python -m pytest tests/ -q             # 222 例
python -m scripts.first_order          # 首单端到端，打印 A04/A05/A06 实测判定
python -m scripts.stage4_delivery      # 阶段 4 交付闭环，打印 A07/A08/A09 实测判定
```

### 关键约束

- 复现绑定六要素齐备（`rng_algorithm`、`seed`、`image_digest`、`toolchain_lock_sha256`、`thread_count`、`float_mode`），缺一拒绝启动
- 复现分级：L1 逐位一致 / L2 统计一致 / L3 区间包含
- 误码率判定用 Wilson 区间与 3/N 单侧上界，不用正态近似；置信 99% 双侧
- 复核结论只用 `accepted` / `rework` / `blocked`
- 错误码、事件、端点集合以 06 契约为准，不擅自增减
