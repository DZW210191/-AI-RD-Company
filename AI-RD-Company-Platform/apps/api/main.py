# -*- coding: utf-8 -*-
"""FastAPI 应用入口。

路由分域挂载于 /api/v1；健康检查四层见 13 文档第六章。
"""
from __future__ import annotations

import os
import sys
import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from packages.shared.errors import ApiError, error_response  # noqa: E402
from packages.shared.core import settings  # noqa: E402

API_PREFIX = "/api/v1"

app = FastAPI(
    title="AI-RD-Company Platform API",
    version="1.0.0",
    description="接口面由 06 文档定义，openapi.yaml 由契约构建脚本生成。",
    docs_url="/docs",
)


@app.exception_handler(ApiError)
async def _api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return exc.response()


@app.exception_handler(RequestValidationError)
async def _validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response("VALIDATION_FAILED", "请求体或查询参数校验失败",
                          {"errors": exc.errors()})


@app.exception_handler(Exception)
async def _unhandled_handler(_request: Request, exc: Exception) -> JSONResponse:
    return error_response("INTERNAL_ERROR", "服务内部错误")


# ---------- 健康检查 ----------
@app.get("/healthz", tags=["健康检查"])
def healthz() -> dict:
    """存活：进程可响应即通过。"""
    return {"status": "ok"}


def _check_database() -> dict:
    """数据库连通性。就绪与依赖明细共用。"""
    from packages.db.session import get_engine
    from sqlalchemy import text

    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


def _check_object_storage() -> dict:
    """对象存储可列举。

    部署形态配置了 OBJECT_STORE_ENDPOINT 时按 S3 列举校验；本地开发形态
    无端点，退化为对象根目录可写探测。
    """
    from packages.shared.core import settings

    endpoint = (settings.object_store_endpoint or "").strip()
    if not endpoint:
        root = settings.storage_root
        os.makedirs(root, exist_ok=True)
        if not os.access(root, os.W_OK):
            raise OSError("对象根目录不可写")
        return {"status": "ok", "root": root, "mode": "local"}
    import boto3  # 部署形态才需要对象存储 SDK

    client = boto3.client(
        "s3", endpoint_url=endpoint,
        aws_access_key_id=settings.object_store_access_key or None,
        aws_secret_access_key=settings.object_store_secret_key or None)
    client.list_objects_v2(Bucket=settings.object_store_bucket, MaxKeys=1)
    return {"status": "ok", "endpoint": endpoint,
            "bucket": settings.object_store_bucket, "mode": "s3"}


def _check_redis() -> dict:
    """Redis 可 ping。未配置 Redis 时视为不适用。

    就绪判定以配置了 Redis 为准：配置了却连不上即不就绪。
    """
    from packages.shared.core import settings

    url = (settings.redis_url or "").strip()
    if not url:
        return {"status": "skipped", "reason": "未配置 REDIS_URL"}
    import redis

    client = redis.Redis.from_url(url, socket_connect_timeout=2,
                                  socket_timeout=2)
    client.ping()
    return {"status": "ok"}


@app.get("/readyz", tags=["健康检查"])
def readyz() -> JSONResponse:
    """就绪：数据库可查询、对象存储可列举、Redis 可 ping。

    就绪检查不得在健康检查路径触发模型调用或工具执行。
    """
    checks = {}
    ok = True
    for name, fn in (("database", _check_database),
                     ("object_storage", _check_object_storage),
                     ("redis", _check_redis)):
        t0 = time.perf_counter()
        try:
            detail = fn()
            checks[name] = detail
            if detail.get("status") == "error":
                ok = False
        except Exception as exc:
            checks[name] = {"status": "error", "detail": type(exc).__name__,
                            "latency_ms": round((time.perf_counter() - t0) * 1000, 2)}
            ok = False

    return JSONResponse(status_code=200 if ok else 503,
                        content={"status": "ok" if ok else "not_ready",
                                 "checks": checks})


@app.get("/healthz/deps", tags=["健康检查"])
def healthz_deps() -> dict:
    """依赖明细：逐项返回依赖状态与延迟。仅供观测，不影响就绪判定。"""
    deps = {}
    for name, fn in (("database", _check_database),
                     ("object_storage", _check_object_storage),
                     ("redis", _check_redis)):
        t0 = time.perf_counter()
        try:
            detail = fn()
            detail["latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            deps[name] = detail
        except Exception as exc:
            deps[name] = {"status": "error", "detail": type(exc).__name__,
                          "latency_ms": round((time.perf_counter() - t0) * 1000, 2)}
    return {"deps": deps}


@app.get("/healthz/contract", tags=["健康检查"])
def healthz_contract() -> dict:
    """契约版本：当前 openapi 版本与事件目录版本。"""
    from packages.contracts.generated.contracts import ERROR_CODES, ENDPOINT_SPECS, EVENT_SPECS

    return {
        "openapi_version": "1.0.0",
        "schema_version": 1,
        "endpoints": len(ENDPOINT_SPECS),
        "events": len(EVENT_SPECS),
        "errors": len(ERROR_CODES),
    }


# ---------- 路由挂载 ----------
def _mount() -> None:
    try:
        from apps.api.routers import register

        register(app, API_PREFIX)
    except ImportError:
        pass


_mount()
