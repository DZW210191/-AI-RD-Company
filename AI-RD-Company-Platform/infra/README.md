# infra —— 部署编排

13 文档第四章表 54（拓扑与服务清单）、第五章表 56（环境变量清单）、
第六章（启动顺序与健康检查）、第八章（备份与恢复）的落地目录。

## 文件

| 文件 | 内容 |
|---|---|
| `.env.example` | 环境变量样例，覆盖表 56 全部 33 项。实际值放 `.env`（不入库） |
| `Dockerfile` | api 与 worker 同镜像不同入口命令 |
| `docker-compose.yml` | 五类进程加两类外部依赖，含启动顺序与健康检查 |
| `deploy_check.py` | 部署拓扑自检：编排文件、镜像、环境变量清单三者一致 |

## 使用

```bash
cp infra/.env.example infra/.env    # 填入实际值，勿入库
docker compose -f infra/docker-compose.yml --env-file infra/.env up -d
```

启动顺序由 compose 的 `depends_on` 条件保证：依赖健康 → migrate 完成 →
api 健康 → worker/scheduler/web 启动。任一步失败即整体启动失败，不允许降级启动。

## 端口

| 服务 | 对外端口 | 说明 |
|---|---|---|
| web | 8080 | CEO 控制台与像素地图前端 |
| api | 8000 | 业务命令、查询、事件订阅 SSE |
| postgres | 内网 5432 | 51 张表 |
| minio | 内网 9000 | 对象存储 |
| redis | 内网 6379 | 会话、锁、限流、SSE 扇出 |

worker 与 scheduler 不对外暴露端口。

## 凭据

凭据类变量（`OBJECT_STORE_*`、`REDIS_URL`、`SESSION_SECRET`、`ROOT_USER_TOKEN`、
`MODEL_ADAPTER_API_KEY`、`DATABASE_URL`）一律由部署环境的秘密管理注入，
不写入仓库、镜像层、日志或事件载荷。生产环境下任一必填项缺失，
进程在启动阶段即拒绝启动并指名变量名。
