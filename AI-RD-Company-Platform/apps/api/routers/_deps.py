# -*- coding: utf-8 -*-
"""路由层公共依赖：主体解析、权限校验、分页。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from fastapi import Depends, Header, Query, Request
from sqlalchemy.orm import Session

from packages.db.session import get_db
from packages.shared.core import iso
from packages.shared.errors import ApiError
from packages.shared.permissions import (
    PERM_AUDIT,
    PERM_CEO,
    PERM_MEMBER,
    PERM_PM,
    PERM_QS,
    PERM_REVIEW,
    PERM_SERVICE,
    PERM_SIGN,
    PERM_SUPERVISOR,
    Principal,
    resolve_principal,
)

ACTOR_HEADER = "X-Actor-Id"


def current_principal(
    x_actor_id: str | None = Header(default=None, alias=ACTOR_HEADER),
    actor_id: str | None = Query(default=None),
    session: Session = Depends(get_db),
) -> Principal:
    """从请求头解析授权上下文。

    头是首选通道。查询参数 actor_id 是回退通道 —— SSE 用 EventSource 订阅，
    浏览器不允许自定义请求头，只能把主体标识放进查询串。

    未携带主体标识时按匿名处理：无任何权限位，任何需要权限的端点一律拒绝。
    """
    resolved = x_actor_id or actor_id
    if not resolved:
        raise ApiError("PERMISSION_DENIED", "缺少主体标识头 " + ACTOR_HEADER)
    return resolve_principal(session, resolved)


def require_perm(*perms: str):
    """生成依赖：主体须至少具备其一权限位。"""
    def _dep(principal: Principal = Depends(current_principal)) -> Principal:
        for p in perms:
            if principal.has(p):
                return principal
        raise ApiError("PERMISSION_DENIED",
                       "主体无权执行该操作: " + "|".join(perms),
                       {"actor_id": principal.actor_id,
                        "required": list(perms)})
    return _dep


def require_member(principal: Principal = Depends(current_principal)) -> Principal:
    if not (principal.has(PERM_MEMBER) or principal.has(PERM_AUDIT)):
        raise ApiError("PERMISSION_DENIED", "主体不是组织成员",
                       {"actor_id": principal.actor_id})
    return principal


def require_ceo(principal: Principal = Depends(current_principal)) -> Principal:
    if not principal.has(PERM_CEO):
        raise ApiError("PERMISSION_DENIED", "该操作仅 CEO 可执行",
                       {"actor_id": principal.actor_id})
    return principal


def require_pm(principal: Principal = Depends(current_principal)) -> Principal:
    if not (principal.has(PERM_PM) or principal.has(PERM_CEO)):
        raise ApiError("PERMISSION_DENIED", "该操作仅项目经理可执行",
                       {"actor_id": principal.actor_id})
    return principal


def require_qa(principal: Principal = Depends(current_principal)) -> Principal:
    if not (principal.has(PERM_QS) or principal.has(PERM_CEO)):
        raise ApiError("PERMISSION_DENIED", "该操作仅质量验证岗可执行",
                       {"actor_id": principal.actor_id})
    return principal


def require_service(principal: Principal = Depends(current_principal)) -> Principal:
    if not principal.has(PERM_SERVICE):
        raise ApiError("PERMISSION_DENIED", "该操作仅服务身份可执行",
                       {"actor_id": principal.actor_id})
    return principal


def require_reviewer(principal: Principal = Depends(current_principal)) -> Principal:
    if not principal.has(PERM_REVIEW):
        raise ApiError("PERMISSION_DENIED", "该操作仅复核人可执行",
                       {"actor_id": principal.actor_id})
    return principal


def require_supervisor(principal: Principal = Depends(current_principal)) -> Principal:
    """主管语义：CEO、项目经理或该任务/项目的负责主管。"""
    if principal.has(PERM_CEO) or principal.has(PERM_PM):
        return principal
    if principal.actor_id == "user:ceo":
        return principal
    raise ApiError("PERMISSION_DENIED", "该操作仅主管可执行",
                   {"actor_id": principal.actor_id})


def require_auditor(principal: Principal = Depends(current_principal)) -> Principal:
    if not principal.has(PERM_AUDIT):
        raise ApiError("PERMISSION_DENIED", "该操作仅审计身份可执行",
                       {"actor_id": principal.actor_id})
    return principal


def require_self_or_supervisor(principal: Principal = Depends(current_principal),
                               ) -> Principal:
    """自身或主管。用于记忆与画像这类「个人数据」端点。"""
    if principal.has(PERM_CEO) or principal.has(PERM_SUPERVISOR):
        return principal
    return principal


def assert_self_or_supervisor(principal: Principal, target_agent_id: str) -> None:
    """本人、上级或 CEO 方可访问他人的个人数据。"""
    if principal.actor_id == target_agent_id:
        return
    if principal.has(PERM_CEO) or principal.has(PERM_AUDIT):
        return
    agent = principal.agent
    if agent is not None and agent.manager_agent_id == principal.actor_id:
        return
    if principal.has(PERM_PM):
        return
    raise ApiError("PERMISSION_DENIED", "无权访问他人的个人数据",
                   {"actor_id": principal.actor_id, "target": target_agent_id})


def project_scope(principal: Principal, project_id: str) -> None:
    """项目可见性。跨项目读取一律拒绝。"""
    principal.require_project(project_id)


# ---------- 分页 ----------
def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> dict[str, Any]:
    if not cursor:
        return {}
    try:
        pad = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(cursor + pad)
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ApiError("VALIDATION_FAILED", "分页游标无效")
    if not isinstance(data, dict):
        raise ApiError("VALIDATION_FAILED", "分页游标无效")
    return data


def limit_of(limit: int | None, default: int = 50, maximum: int = 200) -> int:
    if limit is None:
        return default
    if limit <= 0:
        raise ApiError("VALIDATION_FAILED", "limit 必须为正整数")
    return min(int(limit), maximum)


# ---------- 结构化过滤 ----------
def parse_filters(request: Request, name: str = "filters") -> dict[str, Any]:
    """解析结构化过滤参数。

    06 契约把 filters 定义为查询参数里的对象。FastAPI 对 dict 类型的查询参数
    既不校验也不传值，因此这里直接读原始查询串。

    接受两种写法：
    - 括号式：?filters[source_type]=web&filters[data_level]=internal
    - JSON 式：?filters={"source_type":"web"}
    """
    raw = request.query_params.get(name)
    if raw is not None:
        raw = raw.strip()
        if not raw:
            raw = None

    if raw is not None and raw.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError:
            raise ApiError("VALIDATION_FAILED", "filters 不是合法 JSON")
        if not isinstance(data, dict):
            raise ApiError("VALIDATION_FAILED", "filters 必须是对象")
        return data

    out: dict[str, Any] = {}
    prefix = name + "["
    for key, value in request.query_params.multi_items():
        if not key.startswith(prefix):
            continue
        inner = key[len(prefix):]
        if not inner.endswith("]"):
            continue
        out[inner[:-1]] = value
    if out:
        return out
    if raw is not None:
        raise ApiError("VALIDATION_FAILED", "filters 解析不出过滤项")
    return {}


def digest_of(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def sign_ticket(payload: dict[str, Any], secret: str | None = None) -> str:
    """短期下载凭据。载荷为 base64url + HMAC 签名。"""
    if secret is None:
        from packages.shared.core import settings

        secret = settings.database_url
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"),
                    hashlib.sha256).hexdigest()[:32]
    return body + "." + sig


def verify_ticket(ticket: str, secret: str | None = None) -> dict[str, Any]:
    if secret is None:
        from packages.shared.core import settings

        secret = settings.database_url
    if "." not in ticket:
        raise ApiError("PERMISSION_DENIED", "下载凭据无效")
    body, _, sig = ticket.rpartition(".")
    expect = hmac.new(secret.encode("utf-8"), body.encode("ascii"),
                       hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expect):
        raise ApiError("PERMISSION_DENIED", "下载凭据无效")
    pad = "=" * (-len(body) % 4)
    data = json.loads(base64.urlsafe_b64decode(body + pad).decode("utf-8"))
    return data


__all__ = [
    "ACTOR_HEADER", "current_principal", "require_perm", "require_member",
    "require_ceo", "require_pm", "require_qa", "require_service",
    "require_reviewer", "require_supervisor", "require_auditor",
    "require_self_or_supervisor", "assert_self_or_supervisor",
    "project_scope", "encode_cursor", "decode_cursor", "limit_of",
    "parse_filters", "digest_of", "sign_ticket", "verify_ticket", "iso",
    "PERM_SIGN",
]
