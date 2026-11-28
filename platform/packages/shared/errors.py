# -*- coding: utf-8 -*-
"""统一错误响应。

错误码与 HTTP 状态取自 packages/contracts/errors/errors.yaml（06 文档权威）。
"""
from __future__ import annotations

import os
import sys
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from packages.contracts.generated.contracts import ERROR_CODES  # noqa: E402

ERROR_INDEX = {e["code"]: e for e in ERROR_CODES}


class ApiError(HTTPException):
    """业务错误。code 必须存在于 06 错误码表中。"""

    def __init__(self, code: str, message: str | None = None,
                 details: dict[str, Any] | None = None):
        spec = ERROR_INDEX.get(code)
        if spec is None:
            raise KeyError("未知错误码: " + code)
        self.code = code
        self.http_status = spec["http"]
        self.retryable = spec["retryable"]
        self.ui_action = spec["ui_action"]
        super().__init__(status_code=self.http_status,
                         detail=message or spec["meaning"])
        self.body = {
            "code": code,
            "message": message or spec["meaning"],
        }
        if details:
            self.body["details"] = details

    def response(self) -> JSONResponse:
        return JSONResponse(status_code=self.http_status, content=self.body)


def error_response(code: str, message: str | None = None,
                   details: dict[str, Any] | None = None) -> JSONResponse:
    return ApiError(code, message, details).response()


# 常用错误码别名，避免各处硬编码字符串
NOT_FOUND = "NOT_FOUND"
VALIDATION_FAILED = "VALIDATION_FAILED"
PERMISSION_DENIED = "PERMISSION_DENIED"
CONFLICT = "CONFLICT"
REVISION_CONFLICT = "REVISION_CONFLICT"
INTERNAL_ERROR = "INTERNAL_ERROR"
