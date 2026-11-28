# -*- coding: utf-8 -*-
"""FastAPI 应用入口。

路由分域挂载于 /api/v1；健康检查四层见 13 文档第六章。
"""
from __future__ import annotations

import os
import sys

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


@app.get("/readyz", tags=["健康检查"])
def readyz() -> JSONResponse:
    """就绪：数据库可查询。对象存储与 Redis 在本地开发形态下为可选依赖。"""
    checks = {}
    ok = True
    try:
        from packages.db.session import get_engine
        from sqlalchemy import text

        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = {"status": "ok"}
    except Exception as exc:
        checks["database"] = {"status": "error", "detail": type(exc).__name__}
        ok = False

    storage_root = settings.storage_root
    try:
        os.makedirs(storage_root, exist_ok=True)
        checks["object_storage"] = {"status": "ok", "root": storage_root}
    except Exception as exc:
        checks["object_storage"] = {"status": "error", "detail": type(exc).__name__}
        ok = False

    return JSONResponse(status_code=200 if ok else 503,
                        content={"status": "ok" if ok else "not_ready",
                                 "checks": checks})


@app.get("/healthz/deps", tags=["健康检查"])
def healthz_deps() -> dict:
    """依赖明细：逐项返回依赖状态与延迟。仅供观测，不影响就绪判定。"""
    import time

    deps = {}
    t0 = time.perf_counter()
    try:
        from packages.db.session import get_engine
        from sqlalchemy import text

        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        deps["database"] = {"status": "ok",
                            "latency_ms": round((time.perf_counter() - t0) * 1000, 2)}
    except Exception as exc:
        deps["database"] = {"status": "error", "detail": type(exc).__name__,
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
