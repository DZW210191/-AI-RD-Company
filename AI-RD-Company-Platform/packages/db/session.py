# -*- coding: utf-8 -*-
"""数据库引擎与会话。

开发默认 SQLite（本地无 PostgreSQL），生产目标 PostgreSQL。
通过 DATABASE_URL 切换；SQLite 下启用外键约束。
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

DEFAULT_URL = "sqlite+pysqlite:///./var/app.db"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


_engine: Engine | None = None
_SessionFactory: sessionmaker[Session] | None = None


def get_engine(url: str | None = None) -> Engine:
    global _engine, _SessionFactory
    if _engine is not None and url is None:
        return _engine
    real_url = url or database_url()
    kwargs = {"future": True, "pool_pre_ping": True}
    if real_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    eng = create_engine(real_url, **kwargs)
    if real_url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _fk_on(dbapi_conn, _rec):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            # 本地三服务（api / worker / scheduler）共享同一个 SQLite 文件。
            # 默认的 rollback journal 下，写锁会挡住所有读请求，worker 又会在
            # 整个工具子进程执行期间持有写事务 —— 表现为 api 全线 500
            # 「database is locked」。WAL 允许「一写多读」并发，busy_timeout
            # 让写方排队而不是立刻报错。
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

    if url is None:
        _engine = eng
        _SessionFactory = sessionmaker(bind=eng, expire_on_commit=False, future=True)
    return eng


def get_session_factory() -> sessionmaker[Session]:
    if _SessionFactory is None:
        get_engine()
    assert _SessionFactory is not None
    return _SessionFactory


@contextmanager
def session_scope() -> Iterator[Session]:
    """事务边界：正常提交，异常回滚。"""
    s = get_session_factory()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    """FastAPI 依赖。请求级事务边界：正常提交，异常回滚。

    提交放在依赖里而不是各路由里：路由只做 flush，事务成败由依赖统一裁决。
    缺了提交，请求返回成功但数据随 close() 回滚，写操作会静默丢失。
    """
    s = get_session_factory()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def create_all(engine: Engine | None = None) -> None:
    """按模型建全表。仅用于开发与测试；生产走 Alembic 迁移。"""
    Base.metadata.create_all(bind=engine or get_engine())


def drop_all(engine: Engine | None = None) -> None:
    Base.metadata.drop_all(bind=engine or get_engine())
