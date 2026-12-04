# AI-RD-Company Platform

AI 研发公司平台的实现仓库。规范来源是同级的 `AI-RD-Company-Development-Kit/`（00–13 号文档），
本仓库是那套规范的落地实现：**文档是权威，代码从文档生成或受文档门禁约束。**

## 目录

```
apps/
  api/                 FastAPI 服务（接口面 = 06 文档）
  web/                 像素总部前端
  worker/              作业执行器
packages/
  contracts/           契约层（从 06 文档抽取 → openapi/events/errors → 客户端类型）
  db/                  数据层（51 表 ORM、Alembic 迁移、种子数据）
  adapters/            外部适配器（模型、检索、对象存储、容器）
  shared/              共享基础设施（配置、标识、数据分级、错误）
toolpacks/             工具实现（12 登记册的可用工具）
infra/                 部署编排、环境变量模板
tests/                 门禁与验收测试
```

## 环境约束（当前开发机）

- Python 3.12 / Node 24
- **无 Docker、无本地 PostgreSQL**：开发用 SQLite（`DATABASE_URL` 切换），生产目标 PostgreSQL
- 模型调用走 `MODEL_ADAPTER_BASE_URL` / `MODEL_ADAPTER_API_KEY`（部署形态）；
  种子数据里的默认模型配置读 `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL`（开发形态）

## 常用命令

```bash
# 一键启动：迁移 → 种子 → 起服务
python -m scripts.dev

# 只建库不启动
python -m scripts.dev --no-serve

# 重新生成契约产物（改了 06 文档后必须重跑）
python packages/contracts/extract_from_docs.py
python packages/contracts/build_contracts.py

# 重新生成 ORM 模型（改了 13 文档的表结构后必须重跑）
python packages/db/generate_models.py

# 跑门禁
python -m pytest tests/ -q
```

## 不可违反的常量

| 项 | 取值 |
|---|---|
| 复核结论 | `accepted` / `rework` / `blocked`（**禁 `pass`**） |
| `actor_id` 前缀 | `user:` / `agent:` / `service:` / `auditor:` |
| 复现分级 | L1 逐位一致 / L2 统计一致 / L3 区间包含 |
| 数据四级 | `public` / `internal` / `confidential` / `restricted` |
| 公司常量 | `company_id=org_1`，不参与路由与隔离 |
| 学科激活 | 十学科仅 DS-06 通信工程 `available`，其余九个 `pending` 且须写 `gap_reason` |
| 契约计数 | 84 端点 / 50 事件 / 35 错误码 |
| 数据模型 | 51 张表 / 483 字段 |

## 变更纪律

- **破坏性变更先改 06 文档，再改迁移脚本**，CI 契约测试必须通过。
- 13 文档的表结构改完后重跑 `generate_models.py`，再生成新的 Alembic 迁移。
- 契约产物（openapi/events/errors/客户端类型）必须由同一次构建产出。
