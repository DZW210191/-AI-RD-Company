# -*- coding: utf-8 -*-
"""部署拓扑自检（13 文档第四章表 54、第五章表 56、验收 D08/D09）。

检查三件事：
1. docker-compose.yml 的服务清单与表 54 的五类进程加两类依赖一致
2. .env.example 覆盖表 56 全部 33 个变量
3. 各服务的环境变量集合与表 56 的「所属服务」列一致

用法:
  python -m scripts.deploy_check
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from packages.shared.config_check import ENV_SPEC, required_vars  # noqa: E402

COMPOSE = os.path.join(ROOT, "infra", "docker-compose.yml")
ENV_EXAMPLE = os.path.join(ROOT, "infra", ".env.example")

# 13 文档表 54 的服务清单
EXPECTED_SERVICES = {
    "web", "api", "worker", "worker-2", "scheduler", "migrate",
    "postgres", "minio", "redis",
}

# 服务 → 期望注入的环境变量（表 56「所属服务」列）
SERVICE_ENV: dict[str, set[str]] = {
    "api": {"APP_ENV", "DATABASE_URL", "DATABASE_POOL_SIZE",
            "OBJECT_STORE_ENDPOINT", "OBJECT_STORE_BUCKET",
            "OBJECT_STORE_ACCESS_KEY", "OBJECT_STORE_SECRET_KEY",
            "REDIS_URL", "SESSION_SECRET", "ROOT_USER_TOKEN",
            "AGENT_TOKEN_TTL", "SERVICE_TOKEN_TTL", "DOWNLOAD_TICKET_TTL",
            "RATE_LIMIT_PER_MINUTE", "LOG_LEVEL", "LOG_FORMAT",
            "OTEL_EXPORTER_OTLP_ENDPOINT", "VECTOR_INDEX_ENABLED"},
    "worker": {"APP_ENV", "DATABASE_URL", "DATABASE_POOL_SIZE",
               "OBJECT_STORE_ENDPOINT", "OBJECT_STORE_BUCKET",
               "OBJECT_STORE_ACCESS_KEY", "OBJECT_STORE_SECRET_KEY",
               "REDIS_URL", "MODEL_ADAPTER_BASE_URL", "MODEL_ADAPTER_API_KEY",
               "MODEL_ADAPTER_TIMEOUT", "MODEL_ADAPTER_MAX_RETRIES",
               "JOB_LEASE_SECONDS", "JOB_LEASE_MAX", "LOG_LEVEL", "LOG_FORMAT",
               "OTEL_EXPORTER_OTLP_ENDPOINT", "TOOL_IMAGE_REGISTRY",
               "TOOL_DEFAULT_TIMEOUT", "TOOL_DEFAULT_MEMORY_MB",
               "SSRF_ALLOWLIST", "VECTOR_INDEX_ENABLED"},
    "scheduler": {"APP_ENV", "DATABASE_URL", "REDIS_URL", "JOB_LEASE_SECONDS",
                  "JOB_LEASE_MAX", "SCHEDULER_INTERVAL",
                  "SCHEDULER_MAX_CONCURRENCY", "LOG_LEVEL", "LOG_FORMAT",
                  "BACKUP_DIR", "RETENTION_DAYS"},
    "migrate": {"APP_ENV", "DATABASE_URL", "LOG_LEVEL", "LOG_FORMAT",
                "BACKUP_DIR"},
}


class DeployCheckError(Exception):
    """部署自检失败。"""


def _compose_text() -> str:
    with open(COMPOSE, encoding="utf-8") as fh:
        return fh.read()


def _env_example_text() -> str:
    with open(ENV_EXAMPLE, encoding="utf-8") as fh:
        return fh.read()


def check_services() -> list[str]:
    """服务清单与表 54 一致。"""
    import yaml

    spec = yaml.safe_load(_compose_text())
    names = set(spec.get("services") or {})
    missing = EXPECTED_SERVICES - names
    extra = names - EXPECTED_SERVICES
    problems = []
    if missing:
        problems.append("缺少服务: " + "、".join(sorted(missing)))
    if extra:
        problems.append("多出服务: " + "、".join(sorted(extra)))
    return problems


def check_env_example() -> list[str]:
    """样例覆盖表 56 全部变量。"""
    text = _env_example_text()
    declared = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, re.M))
    missing = set(ENV_SPEC) - declared
    extra = declared - set(ENV_SPEC)
    problems = []
    if missing:
        problems.append("样例缺少变量: " + "、".join(sorted(missing)))
    if extra:
        problems.append("样例多出变量: " + "、".join(sorted(extra)))
    return problems


def check_service_env() -> list[str]:
    """各服务注入的环境变量与表 56 一致。"""
    import yaml

    spec = yaml.safe_load(_compose_text())
    services = spec.get("services") or {}
    problems = []
    for svc, expected in SERVICE_ENV.items():
        conf = services.get(svc) or {}
        env = conf.get("environment") or {}
        # compose 支持 `KEY: ${KEY}` 形式的合并锚点，YAML 解析后为 dict
        injected = set(env.keys()) if isinstance(env, dict) else set()
        missing = expected - injected
        if missing:
            problems.append("%s 缺少环境变量: %s" % (svc, "、".join(sorted(missing))))
    return problems


def check_required_declared() -> list[str]:
    """compose 中所有必填变量都必须以 ${VAR:?...} 形式声明。"""
    text = _compose_text()
    problems = []
    for service in ("api", "worker", "scheduler", "migrate"):
        names = required_vars(service)
        for name in names:
            pattern = r"%s:\s*\$\{%s:\?" % (name, name)
            if not re.search(pattern, text):
                problems.append("%s 未以 ${%s:?...} 形式声明" % (service, name))
    return problems


def run_all() -> list[str]:
    problems: list[str] = []
    problems.extend(check_services())
    problems.extend(check_env_example())
    problems.extend(check_service_env())
    problems.extend(check_required_declared())
    return problems


def main() -> int:
    problems = run_all()
    if problems:
        print("部署自检未通过：")
        for p in problems:
            print("  - " + p)
        return 1
    print("部署自检通过：服务 %d 个，环境变量 %d 项"
          % (len(EXPECTED_SERVICES), len(ENV_SPEC)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
