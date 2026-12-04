# -*- coding: utf-8 -*-
"""共享基础设施：配置、标识、时钟、错误。"""
from __future__ import annotations

import datetime
import os
import uuid
from typing import Any

from pydantic import BaseModel, Field


class Settings(BaseModel):
    """运行环境配置。变量名与 13 文档第五章表 56 一致。"""

    app_env: str = Field(default="development", alias="APP_ENV")
    company_id: str = Field(default="org_1", alias="COMPANY_ID")

    # ---- 关系库 ----
    database_url: str = Field(default="sqlite+pysqlite:///./var/app.db", alias="DATABASE_URL")
    database_pool_size: int = Field(default=10, alias="DATABASE_POOL_SIZE")

    # ---- 对象存储 ----
    object_store_endpoint: str = Field(default="", alias="OBJECT_STORE_ENDPOINT")
    object_store_bucket: str = Field(default="", alias="OBJECT_STORE_BUCKET")
    object_store_access_key: str = Field(default="", alias="OBJECT_STORE_ACCESS_KEY")
    object_store_secret_key: str = Field(default="", alias="OBJECT_STORE_SECRET_KEY")

    # ---- Redis ----
    redis_url: str = Field(default="", alias="REDIS_URL")

    # ---- 身份与会话 ----
    session_secret: str = Field(default="", alias="SESSION_SECRET")
    root_user_token: str = Field(default="", alias="ROOT_USER_TOKEN")

    # ---- 模型适配器 ----
    model_adapter_base_url: str = Field(default="", alias="MODEL_ADAPTER_BASE_URL")
    model_adapter_api_key: str = Field(default="", alias="MODEL_ADAPTER_API_KEY")
    model_adapter_timeout: int = Field(default=120, alias="MODEL_ADAPTER_TIMEOUT")
    model_adapter_max_retries: int = Field(default=2, alias="MODEL_ADAPTER_MAX_RETRIES")

    # ---- 令牌有效期 ----
    agent_token_ttl: int = Field(default=900, alias="AGENT_TOKEN_TTL")
    service_token_ttl: int = Field(default=7200, alias="SERVICE_TOKEN_TTL")
    download_ticket_ttl: int = Field(default=300, alias="DOWNLOAD_TICKET_TTL")

    # ---- 作业租约与调度 ----
    job_lease_seconds: int = Field(default=300, alias="JOB_LEASE_SECONDS")
    job_lease_max: int = Field(default=1800, alias="JOB_LEASE_MAX")
    scheduler_interval: int = Field(default=5, alias="SCHEDULER_INTERVAL")
    scheduler_max_concurrency: int = Field(default=4, alias="SCHEDULER_MAX_CONCURRENCY")

    # ---- 工具执行 ----
    container_runtime: str = Field(default="", alias="CONTAINER_RUNTIME")
    tool_image_registry: str = Field(default="local", alias="TOOL_IMAGE_REGISTRY")
    tool_default_timeout: int = Field(default=3600, alias="TOOL_DEFAULT_TIMEOUT")
    tool_default_memory_mb: int = Field(default=2048, alias="TOOL_DEFAULT_MEMORY_MB")
    ssrf_allowlist: str = Field(default="", alias="SSRF_ALLOWLIST")

    # ---- 限流与日志 ----
    rate_limit_per_minute: int = Field(default=600, alias="RATE_LIMIT_PER_MINUTE")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: str = Field(default="json", alias="LOG_FORMAT")
    otel_exporter_otlp_endpoint: str = Field(default="", alias="OTEL_EXPORTER_OTLP_ENDPOINT")

    # ---- 备份与留存 ----
    backup_dir: str = Field(default="/var/backups/aird", alias="BACKUP_DIR")
    retention_days: int = Field(default=365, alias="RETENTION_DAYS")
    vector_index_enabled: bool = Field(default=False, alias="VECTOR_INDEX_ENABLED")

    # ---- 本地开发用的对象落盘根目录（表 56 之外的本地产物位置） ----
    storage_root: str = Field(default="./var/objects", alias="STORAGE_ROOT")

    class Config:
        populate_by_name = True
        extra = "ignore"
        protected_namespaces = ()


def load_settings() -> Settings:
    return Settings()


settings = load_settings()

# ---------- 时间 ----------
UTC = datetime.timezone.utc


def now() -> datetime.datetime:
    return datetime.datetime.now(tz=UTC)


def as_utc(dt: datetime.datetime | None) -> datetime.datetime | None:
    """把数据库读出的 naive 时间视为 UTC，避免与 now() 相减时报错。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso(dt: datetime.datetime | None) -> str | None:
    if dt is None:
        return None
    return as_utc(dt).isoformat()


# ---------- 标识 ----------
def new_id(prefix: str) -> str:
    """业务可读标识：前缀 + 短随机串。13 文档第二章约定。"""
    return "%s%s" % (prefix, uuid.uuid4().hex[:12])


def new_event_id() -> str:
    return new_id("evt_")


# ---------- 数据分级 ----------
DATA_LEVELS = ("public", "internal", "confidential", "restricted")
DATA_LEVEL_ORDER = {lv: i for i, lv in enumerate(DATA_LEVELS)}

ACTOR_PREFIXES = ("user:", "agent:", "service:", "auditor:")
ACTOR_TYPES = ("user", "agent", "service", "auditor")

REVIEW_VERDICTS = ("accepted", "rework", "blocked")


def level_at_most(level: str, ceiling: str) -> bool:
    """判断数据等级是否不超过上限。"""
    if level not in DATA_LEVEL_ORDER or ceiling not in DATA_LEVEL_ORDER:
        raise ValueError("未知数据等级: %r / %r" % (level, ceiling))
    return DATA_LEVEL_ORDER[level] <= DATA_LEVEL_ORDER[ceiling]


def parse_actor_id(actor_id: str) -> tuple[str, str]:
    """拆分 actor_id 为 (类型, 本体标识)。"""
    if ":" not in actor_id:
        raise ValueError("actor_id 缺少类型前缀: " + actor_id)
    kind, _, ident = actor_id.partition(":")
    if kind not in ACTOR_TYPES:
        raise ValueError("未知 actor 类型: " + kind)
    if not ident:
        raise ValueError("actor_id 本体标识为空")
    return kind, ident
