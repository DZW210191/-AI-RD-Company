# -*- coding: utf-8 -*-
"""外部模型适配层。

对齐 05 文档 P03「外部模型适配」与 07 文档第五章：
- 模型配置、岗位继承与覆盖、凭据引用、端点能力、限流、预算、健康检查
- 调用记录：配置版本、模型名、计量、耗时、脱敏输入摘要、结构化输出
- 输出统一 schema 校验，格式失败有限修复或终止
- 发送前执行资料分级校验，降级路由重新做等级检查
"""
from packages.adapters.model_client import (
    HealthReport,
    ModelRequest,
    ModelResult,
    invoke_model,
    probe_profile,
    resolve_profile_chain,
)

__all__ = [
    "HealthReport",
    "ModelRequest",
    "ModelResult",
    "invoke_model",
    "probe_profile",
    "resolve_profile_chain",
]
