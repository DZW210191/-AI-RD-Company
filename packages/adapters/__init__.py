# -*- coding: utf-8 -*-
"""外部模型适配层与工具执行层。

对齐 05 文档 P03「外部模型适配」与 07 文档第五章：
- 模型配置、岗位继承与覆盖、凭据引用、端点能力、限流、预算、健康检查
- 调用记录：配置版本、模型名、计量、耗时、脱敏输入摘要、结构化输出
- 输出统一 schema 校验，格式失败有限修复或终止
- 发送前执行资料分级校验，降级路由重新做等级检查

工具执行层（04 文档阶段 3）：
- 准入、复现绑定、参数、路径授权、网络策略、资源限额、产物哈希，顺序固定
- 隔离手段：子进程、净化环境变量、只读输入、独立输出、超时杀进程、
  线程数固定为 1、内存上限监控
"""
from packages.adapters.model_client import (
    HealthReport,
    ModelRequest,
    ModelResult,
    invoke_model,
    probe_profile,
    resolve_profile_chain,
)
from packages.adapters.network_policy import (
    NetworkPolicyError,
    assert_allowed,
    collect_outbound_urls,
)
from packages.adapters.tool_runtime import (
    ToolOutcome,
    ToolRequest,
    execute_tool,
)
from packages.adapters.worker import Worker, WorkerResult

__all__ = [
    "HealthReport",
    "ModelRequest",
    "ModelResult",
    "invoke_model",
    "probe_profile",
    "resolve_profile_chain",
    "NetworkPolicyError",
    "assert_allowed",
    "collect_outbound_urls",
    "ToolOutcome",
    "ToolRequest",
    "execute_tool",
    "Worker",
    "WorkerResult",
]
