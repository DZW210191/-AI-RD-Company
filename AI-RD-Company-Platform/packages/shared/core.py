# -*- coding: utf-8 -*-
"""共享基础设施：配置、标识、时钟、错误。"""
from __future__ import annotations

import datetime
import os
import uuid
from typing import Any

from pydantic import BaseModel, Field


class Settings(BaseModel):
    """运行环境配置。变量名与 13 文档第五章一致。"""

    app_env: str = Field(default="development", alias="APP_ENV")
    company_id: str = Field(default="org_1", alias="COMPANY_ID")
    database_url: str = Field(default="sqlite+pysqlite:///./var/app.db", alias="DATABASE_URL")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: str = Field(default="json", alias="LOG_FORMAT")

    job_lease_seconds: int = Field(default=300, alias="JOB_LEASE_SECONDS")
    job_lease_max: int = Field(default=1800, alias="JOB_LEASE_MAX")
    scheduler_interval: int = Field(default=5, alias="SCHEDULER_INTERVAL")
    scheduler_max_concurrency: int = Field(default=4, alias="SCHEDULER_MAX_CONCURRENCY")

    agent_token_ttl: int = Field(default=900, alias="AGENT_TOKEN_TTL")
    service_token_ttl: int = Field(default=7200, alias="SERVICE_TOKEN_TTL")
    download_ticket_ttl: int = Field(default=300, alias="DOWNLOAD_TICKET_TTL")

    rate_limit_per_minute: int = Field(default=600, alias="RATE_LIMIT_PER_MINUTE")
    retention_days: int = Field(default=365, alias="RETENTION_DAYS")
    vector_index_enabled: bool = Field(default=False, alias="VECTOR_INDEX_ENABLED")

    storage_root: str = Field(default="./var/objects", alias="STORAGE_ROOT")

    class Config:
        populate_by_name = True
        extra = "ignore"


def load_settings() -> Settings:
    return Settings()


settings = load_settings()

# ---------- 时间 ----------
UTC = datetime.timezone.utc


def now() -> datetime.datetime:
    return datetime.datetime.now(tz=UTC)


def iso(dt: datetime.datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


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
