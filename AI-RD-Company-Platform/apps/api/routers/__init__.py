# -*- coding: utf-8 -*-
"""API 路由注册。

按 06 契约的七组分域挂载。前缀统一为 /api/v1。
"""
from __future__ import annotations

from fastapi import FastAPI

from . import memory, projects, reviews, runs, scheduler, tasks

ROUTERS = (
    projects.router,
    tasks.router,
    runs.router,
    reviews.router,
    memory.router,
    scheduler.router,
    scheduler.releases_router,
)


def register(app: FastAPI, prefix: str = "/api/v1") -> None:
    """把全部分域路由挂到应用上。"""
    for r in ROUTERS:
        app.include_router(r, prefix=prefix)
