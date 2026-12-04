# -*- coding: utf-8 -*-
"""环境变量启动校验（13 文档第五章表 56、第六章启动顺序）。

必填项缺失即拒绝启动并指名变量名，不允许以默认值兜底。
开发与测试环境放宽；生产环境按服务清单严格校验。

用法::

    from packages.shared.config_check import assert_startup_config
    assert_startup_config(service="api")   # 缺项抛 ConfigError

错误码沿用已登记的 VALIDATION_FAILED（门禁 test_shared_modules_use_registered_error_codes
会扫描 packages/shared/*.py 中的 ApiError 错误码字面量，因此这里直接用
ApiError，而不是自造异常类型）。
"""
from __future__ import annotations

import os

from packages.shared.core import Settings
from packages.shared.errors import ApiError

# 变量 → (所属服务, 默认值)
# 与 13 文档表 56 逐行对应。必填项的默认值一栏为「—」，即无兜底。
ENV_SPEC: dict[str, tuple[tuple[str, ...], str | None]] = {
    "APP_ENV": (("all",), "development"),
    "DATABASE_URL": (("api", "worker", "scheduler", "migrate"), None),
    "DATABASE_POOL_SIZE": (("api", "worker"), "10"),
    "OBJECT_STORE_ENDPOINT": (("api", "worker"), None),
    "OBJECT_STORE_BUCKET": (("api", "worker"), None),
    "OBJECT_STORE_ACCESS_KEY": (("api", "worker"), None),
    "OBJECT_STORE_SECRET_KEY": (("api", "worker"), None),
    "REDIS_URL": (("api", "worker", "scheduler"), None),
    "SESSION_SECRET": (("api",), None),
    "ROOT_USER_TOKEN": (("api",), None),
    "MODEL_ADAPTER_BASE_URL": (("worker",), None),
    "MODEL_ADAPTER_API_KEY": (("worker",), None),
    "MODEL_ADAPTER_TIMEOUT": (("worker",), "120"),
    "MODEL_ADAPTER_MAX_RETRIES": (("worker",), "2"),
    "AGENT_TOKEN_TTL": (("api",), "900"),
    "SERVICE_TOKEN_TTL": (("api",), "7200"),
    "DOWNLOAD_TICKET_TTL": (("api",), "300"),
    "JOB_LEASE_SECONDS": (("worker", "scheduler"), "300"),
    "JOB_LEASE_MAX": (("worker", "scheduler"), "1800"),
    "SCHEDULER_INTERVAL": (("scheduler",), "5"),
    "SCHEDULER_MAX_CONCURRENCY": (("scheduler",), "4"),
    "CONTAINER_RUNTIME": (("worker",), None),
    "TOOL_IMAGE_REGISTRY": (("worker",), "local"),
    "TOOL_DEFAULT_TIMEOUT": (("worker",), "3600"),
    "TOOL_DEFAULT_MEMORY_MB": (("worker",), "2048"),
    "SSRF_ALLOWLIST": (("worker",), ""),
    "RATE_LIMIT_PER_MINUTE": (("api",), "600"),
    "LOG_LEVEL": (("all",), "INFO"),
    "LOG_FORMAT": (("all",), "json"),
    "OTEL_EXPORTER_OTLP_ENDPOINT": (("api", "worker"), ""),
    "BACKUP_DIR": (("migrate", "scheduler"), "/var/backups/aird"),
    "RETENTION_DAYS": (("scheduler",), "365"),
    "VECTOR_INDEX_ENABLED": (("api", "worker"), "false"),
}

# 凭据类变量：不得出现在日志、事件载荷与镜像层（13 文档表 56 注、验收 D10）
SECRET_VARS = frozenset({
    "OBJECT_STORE_ACCESS_KEY",
    "OBJECT_STORE_SECRET_KEY",
    "REDIS_URL",
    "SESSION_SECRET",
    "ROOT_USER_TOKEN",
    "MODEL_ADAPTER_API_KEY",
    "DATABASE_URL",
})

ALL_SERVICES = ("api", "worker", "scheduler", "migrate", "web")


def required_vars(service: str) -> list[str]:
    """某服务必填的环境变量名（有序）。"""
    out: list[str] = []
    for name, (services, default) in ENV_SPEC.items():
        if default is not None:
            continue
        if "all" in services or service in services:
            out.append(name)
    return out


def _env_of(name: str, env: dict[str, str]) -> str | None:
    raw = env.get(name)
    if raw is None:
        return None
    raw = raw.strip()
    return raw or None


def check_startup_config(
    service: str,
    settings: Settings | None = None,
    env: dict[str, str] | None = None,
) -> list[str]:
    """返回缺失的必填变量名；development/test 环境不校验。

    生产环境（APP_ENV=production）严格：必填项缺失即列出全部缺失变量名。
    """
    env = dict(os.environ if env is None else env)
    if settings is not None:
        app_env = settings.app_env
    else:
        app_env = env.get("APP_ENV", "development")
    if app_env != "production":
        return []

    missing: list[str] = []
    for name in required_vars(service):
        if _env_of(name, env) is None:
            missing.append(name)
    return missing


def assert_startup_config(
    service: str,
    settings: Settings | None = None,
    env: dict[str, str] | None = None,
) -> None:
    """缺失必填项即拒绝启动，指名变量名。"""
    missing = check_startup_config(service, settings=settings, env=env)
    if missing:
        raise ApiError(
            "VALIDATION_FAILED",
            "必填环境变量缺失，拒绝启动：" + "、".join(missing),
            {"service": service, "missing": missing},
        )


def redact(text: str, env: dict[str, str] | None = None) -> str:
    """把凭据类变量的实际值从文本中抹去，用于日志与事件载荷。"""
    env = dict(os.environ if env is None else env)
    out = text
    for name in SECRET_VARS:
        value = env.get(name)
        if value and len(value) >= 4:
            out = out.replace(value, "***")
    return out


def env_inventory(env: dict[str, str] | None = None) -> dict[str, dict[str, str | None]]:
    """全部环境变量的存在性与默认值对照，供运维端点与测试使用。"""
    env = dict(os.environ if env is None else env)
    out: dict[str, dict[str, str | None]] = {}
    for name, (services, default) in ENV_SPEC.items():
        out[name] = {
            "services": ",".join(services),
            "required": default is None,
            "present": _env_of(name, env) is not None,
            "default": default,
        }
    return out
