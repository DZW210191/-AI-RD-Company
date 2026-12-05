# AI-RD-Company 平台镜像（13 文档第四章表 54）
#
# api 与 worker 同镜像不同入口命令，共享 packages/db、packages/contracts、
# packages/adapters，避免模型适配器与工具执行逻辑在两份代码里漂移。
#
# 构建：docker build -f infra/Dockerfile -t aird-platform:1.0.0 .
# 凭据一律由运行时注入（环境变量/秘密管理），不写入镜像层。

FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# 工具执行需要科学计算栈；matplotlib 需要无头字体。
# fonts-noto-cjk 是必需的：工具包的 PNG 图里有中文标题，没有 CJK
# 字体时中文全是方块，图等于废掉。
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl fonts-dejavu-core \
      fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt

COPY apps /app/apps
COPY packages /app/packages
COPY toolpacks /app/toolpacks
COPY alembic /app/alembic
COPY alembic.ini /app/alembic.ini
COPY scripts /app/scripts

RUN useradd --create-home --uid 10001 aird \
 && mkdir -p /var/backups/aird /app/var \
 && chown -R aird:aird /app /var/backups

USER aird

# api: uvicorn；worker: python -m apps.worker.main；scheduler: python -m apps.worker.scheduler
EXPOSE 8000

CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
