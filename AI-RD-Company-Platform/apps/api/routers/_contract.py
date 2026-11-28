# -*- coding: utf-8 -*-
"""契约路径对齐。

06 契约的路径参数统一写作 {id} / {cid} / {qid} / {aid}，实现层用语义化名
（task_id、criterion_id）以便阅读，两者指向同一个资源。

ContractRoute 在路由构造时把路径与端点签名一起改写为契约占位名，
因此生成的 OpenAPI 与 06 契约逐字一致，而业务代码仍写语义名。

只改写路径模板中出现的参数；同名查询参数（如 project_id）不受影响。
"""
from __future__ import annotations

import functools
import inspect
import re
from typing import Any, Callable

from fastapi import APIRouter
from fastapi.routing import APIRoute

# 语义化名 → 契约占位名。同一路径内不出现两个语义名映射到同一占位名。
PATH_PARAM_NAMES = {
    "project_id": "id",
    "requirement_version_id": "id",
    "task_id": "id",
    "run_id": "id",
    "review_id": "id",
    "meeting_id": "id",
    "thread_id": "id",
    "artifact_id": "id",
    "tool_id": "id",
    "lab_id": "id",
    "job_id": "id",
    "agent_id": "id",
    "entry_id": "id",
    "source_id": "id",
    "direction_id": "id",
    "release_id": "id",
    "criterion_id": "cid",
    "question_id": "qid",
    "action_item_id": "aid",
}

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _placeholders(path: str) -> set[str]:
    return set(_PLACEHOLDER.findall(path))


def contract_path(path: str) -> str:
    """把语义化路径占位名改写为契约占位名。"""
    return _PLACEHOLDER.sub(
        lambda m: "{" + PATH_PARAM_NAMES.get(m.group(1), m.group(1)) + "}",
        path,
    )


def _rewrite_endpoint(func: Callable[..., Any], path: str) -> Callable[..., Any]:
    """按契约占位名改写端点签名，并把入参还原为语义名后再调用原函数。"""
    in_path = _placeholders(path)
    sig = inspect.signature(func, eval_str=True)
    params = []
    remap: dict[str, str] = {}
    for name, p in sig.parameters.items():
        new_name = name
        if name in in_path:
            new_name = PATH_PARAM_NAMES.get(name, name)
            if new_name != name:
                remap[new_name] = name
        params.append(p.replace(name=new_name) if new_name != name else p)
    new_sig = sig.replace(parameters=params)

    if inspect.iscoroutinefunction(func):
        # 异步端点必须保持异步：若包成同步函数，FastAPI 会把它丢进线程池，
        # 拿到的是一个未 await 的协程，SSE 之类的流式响应会直接失败。
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            return await func(*args, **{remap.get(k, k): v
                                        for k, v in kwargs.items()})
    else:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return func(*args, **{remap.get(k, k): v for k, v in kwargs.items()})

    wrapper.__signature__ = new_sig  # type: ignore[attr-defined]
    return wrapper


class ContractRoute(APIRoute):
    """契约对齐路由。

    路径与端点签名同时改写为契约占位名，OpenAPI 输出因此与 06 契约逐字一致。
    """

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        super().__init__(contract_path(path), _rewrite_endpoint(endpoint, path), **kwargs)


def contract_router(**kwargs: Any) -> APIRouter:
    """构造使用契约对齐路由类的 APIRouter。"""
    kwargs.setdefault("route_class", ContractRoute)
    return APIRouter(**kwargs)
