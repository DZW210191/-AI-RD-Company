# -*- coding: utf-8 -*-
"""外部模型调用：配置解析、凭据引用、等级校验、限流退避、超时重试、
schema 校验、降级路由、计量记账。

对齐 05 文档 P03 与 07 文档第三、五、六章。
约束要点：
- 凭据只从环境变量取，不入库、不进提示词、不进日志。
- 发送前执行数据等级校验；降级路由重新执行等级校验。
- 限流退避 5 次，指数退避基准 2 秒、上限 60 秒；超时重试 3 次，固定 30 秒。
- 模型输出必须通过 schema 校验；修复次数用尽即 MODEL_SCHEMA_INVALID。
- 提示词正文不落库，只记录摘要（prompt_digest）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Agent, AgentProfile, ModelInvocation, ModelProfile, Project
from packages.shared.core import DATA_LEVEL_ORDER, level_at_most, new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event

# 退避策略（07 第六章表格）
RATE_LIMIT_MAX_ATTEMPTS = 5
RATE_LIMIT_BASE_SECONDS = 2.0
RATE_LIMIT_MAX_SECONDS = 60.0
TIMEOUT_MAX_ATTEMPTS = 3
TIMEOUT_FIXED_SECONDS = 30.0

# schema 修复次数上限（07 第五章）
SCHEMA_REPAIR_ATTEMPTS = 1

# 凭据环境变量名（按 provider）。只引用，不落库。
PROVIDER_CREDENTIAL_ENV = {
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"),
    "openai": ("OPENAI_API_KEY",),
}


@dataclass
class ModelRequest:
    """一次模型调用的请求描述。"""

    agent_id: str
    prompt: str
    system: str | None = None
    data_level: str = "public"
    output_schema: dict[str, Any] | None = None
    project_id: str | None = None
    task_id: str | None = None
    model_profile_id: str | None = None
    max_output_tokens: int = 2048
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelResult:
    """一次模型调用的结果。"""

    output: Any
    text: str
    model_profile_id: str
    model_id: str
    degraded: bool = False
    schema_valid: bool = True
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    prompt_digest: str = ""
    invocation_id: str | None = None
    fallback_from: str | None = None
    data_level: str = "public"


@dataclass
class HealthReport:
    """健康检查结果。"""

    model_profile_id: str
    model_id: str
    endpoint: str
    reachable: bool
    latency_ms: int
    detail: str = ""
    credential_present: bool = False


# ---------- 配置解析 ----------

def resolve_profile_chain(session: Session, agent_id: str,
                          override_profile_id: str | None = None) -> list[ModelProfile]:
    """岗位继承与覆盖。

    优先级：显式覆盖 > 主体默认配置 > 岗位画像可用集合首项。
    返回调用链，首项为首选，其后为逐级降级目标（沿 fallback 指针展开）。
    """
    chain: list[ModelProfile] = []
    seen: set[str] = set()

    def push(profile_id: str | None) -> None:
        if not profile_id or profile_id in seen:
            return
        profile = session.get(ModelProfile, profile_id)
        if profile is None:
            return
        seen.add(profile_id)
        chain.append(profile)

    if override_profile_id:
        push(override_profile_id)

    if not chain:
        agent = session.get(Agent, agent_id)
        if agent is not None and agent.model_profile_id:
            push(agent.model_profile_id)

    if not chain:
        profile_row = session.get(AgentProfile, agent_id)
        if profile_row is not None:
            for pid in list(profile_row.model_profile_ids or []):
                push(pid)

    if not chain:
        raise ApiError("MODEL_NOT_CONFIGURED", "该岗位无可用模型配置",
                       {"agent_id": agent_id})

    # 展开降级链
    index = 0
    while index < len(chain):
        current = chain[index]
        push(current.fallback_model_profile_id)
        index += 1

    return chain


def credential_env_names(profile: ModelProfile) -> list[str]:
    """凭据引用的环境变量名。配置专属优先于 provider 默认。"""
    names = ["MODEL_CRED_%s" % profile.model_profile_id.upper().replace("-", "_")]
    names.extend(PROVIDER_CREDENTIAL_ENV.get(profile.provider.lower(), ()))
    return names


def resolve_credential(profile: ModelProfile) -> tuple[str | None, str]:
    """返回 (凭据值, 环境变量名)。凭据值不落库、不入日志。"""
    for name in credential_env_names(profile):
        value = os.environ.get(name)
        if value:
            return value, name
    return None, credential_env_names(profile)[0]


# ---------- 等级校验 ----------

def check_profile_level(profile: ModelProfile, data_level: str) -> None:
    """模型端点是否接收该数据等级。等级不匹配一律拒绝，不做自动降级传输。"""
    allowed = list(profile.allowed_levels or [])
    if not allowed:
        raise ApiError("MODEL_POLICY_DENIED", "模型配置未声明可接收的数据等级",
                       {"model_profile_id": profile.model_profile_id,
                        "data_level": data_level})
    for lv in allowed:
        try:
            if level_at_most(data_level, lv):
                return
        except ValueError:
            continue
    raise ApiError("MODEL_POLICY_DENIED", "模型端点不接收该数据等级",
                   {"model_profile_id": profile.model_profile_id,
                    "data_level": data_level, "allowed_levels": allowed})


def check_agent_level(session: Session, agent_id: str, data_level: str) -> None:
    """岗位自身的数据等级上限。"""
    profile_row = session.get(AgentProfile, agent_id)
    if profile_row is None:
        return
    allowed = list(profile_row.data_levels or [])
    if not allowed:
        return
    for lv in allowed:
        try:
            if level_at_most(data_level, lv):
                return
        except ValueError:
            continue
    raise ApiError("MODEL_POLICY_DENIED", "岗位不接收该数据等级",
                   {"agent_id": agent_id, "data_level": data_level,
                    "allowed_levels": allowed})


# ---------- 预算 ----------

def _estimate_cost(input_tokens: int, output_tokens: int) -> float:
    """按环境变量配置的每千 token 单价估算费用，未配置时为 0。"""
    in_price = float(os.environ.get("MODEL_COST_INPUT_PER_1K", "0") or 0)
    out_price = float(os.environ.get("MODEL_COST_OUTPUT_PER_1K", "0") or 0)
    return round(input_tokens / 1000.0 * in_price + output_tokens / 1000.0 * out_price, 6)


def check_budget(session: Session, project_id: str | None, projected: float) -> None:
    """预算余量检查。超出即拒绝。"""
    if not project_id:
        return
    project = session.get(Project, project_id)
    if project is None:
        return
    amount = float(project.budget_amount or 0)
    used = float(project.budget_used or 0)
    if amount <= 0:
        return
    if used + projected > amount:
        raise ApiError("BUDGET_EXCEEDED", "项目预算余量不足",
                       {"project_id": project_id, "amount": amount,
                        "used": used, "projected": projected})


# ---------- 供应商调用 ----------

class _ProviderError(Exception):
    """供应商调用失败，携带可判定的类别。"""

    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category  # rate_limit | timeout | other
        self.message = message


def _scan_json_object(text: str) -> Any | None:
    """扫描出第一个完整的 JSON 对象并解析。

    不能用「首个 { 到末个 }」的贪婪切法 —— 模型输出常在 JSON 前面带一段
    自然语言叙述（开思考模式的端点尤其如此），叙述里出现 { 或 } 就会把
    切出来的片段截坏。这里按括号配对扫描，跳过字符串字面量里的括号。
    """
    start = text.find("{")
    while start >= 0:
        depth = 0
        in_string = False
        escaped = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def _extract_json(text: str) -> Any:
    """从模型文本中提取 JSON 对象。模型常包裹 ```json 围栏。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
        cleaned = cleaned.strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    obj = _scan_json_object(cleaned)
    if obj is not None:
        return obj
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start >= 0 and end > start:
        try:
            return json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError:
            pass
    raise ValueError("模型输出不含可解析的 JSON")


def _content_text(resp: Any) -> str:
    """从模型响应里取纯文本。

    响应块不止 text 一种：开思考模式的端点会先回 thinking 块
    （ThinkingBlock 有 .thinking 而无 .text），只认 .text 属性会漏掉正文
    甚至抛 AttributeError。这里只收真正带文本的块。

    注意端点可能把思考内容作为普通文本块回传 —— 那段叙述会混进正文，
    解析侧靠括号配对扫描兜住（见 _extract_json）。
    """
    parts: list[str] = []
    for block in getattr(resp, "content", None) or []:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text:
            parts.append(text)
    return "".join(parts)


def _call_provider(profile: ModelProfile, request: ModelRequest,
                   credential: str, timeout: float) -> tuple[str, int, int]:
    """调用外部模型，返回 (文本, 输入词元, 输出词元)。

    一律走流式。端点侧的连接对长时间无数据返回的请求会掐断 ——
    非流式调用在响应生成期间不吐字节，中转端点直接判超时；
    流式持续吐字节，连接不会僵死。非流式路径留在这里没有价值。
    """
    provider = profile.provider.lower()
    if provider == "anthropic":
        import anthropic

        client = anthropic.Anthropic(api_key=credential,
                                     base_url=profile.endpoint or None,
                                     timeout=timeout, max_retries=0)
        kwargs: dict[str, Any] = {
            "model": profile.model_id,
            "max_tokens": request.max_output_tokens,
            "messages": [{"role": "user", "content": request.prompt}],
        }
        if request.system:
            kwargs["system"] = request.system
        try:
            with client.messages.stream(**kwargs) as stream:
                resp = stream.get_final_message()
        except anthropic.RateLimitError as exc:
            raise _ProviderError("rate_limit", str(exc)) from exc
        except anthropic.APITimeoutError as exc:
            raise _ProviderError("timeout", str(exc)) from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code == 429:
                raise _ProviderError("rate_limit", str(exc)) from exc
            raise _ProviderError("other", "端点返回 %s" % exc.status_code) from exc
        except anthropic.APIConnectionError as exc:
            raise _ProviderError("timeout", str(exc)) from exc
        text = _content_text(resp)
        usage = getattr(resp, "usage", None)
        return (text,
                int(getattr(usage, "input_tokens", 0) or 0),
                int(getattr(usage, "output_tokens", 0) or 0))

    if provider == "openai":
        import openai

        client = openai.OpenAI(api_key=credential,
                               base_url=profile.endpoint or None,
                               timeout=timeout, max_retries=0)
        messages: list[dict[str, Any]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        try:
            stream = client.chat.completions.create(
                model=profile.model_id, messages=messages,
                max_tokens=request.max_output_tokens, stream=True)
            chunks: list[str] = []
            in_tokens = 0
            out_tokens = 0
            for chunk in stream:
                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    in_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
                    out_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                part = getattr(delta, "content", None) if delta is not None else None
                if part:
                    chunks.append(part)
        except openai.RateLimitError as exc:
            raise _ProviderError("rate_limit", str(exc)) from exc
        except openai.APITimeoutError as exc:
            raise _ProviderError("timeout", str(exc)) from exc
        except openai.APIStatusError as exc:
            if exc.status_code == 429:
                raise _ProviderError("rate_limit", str(exc)) from exc
            raise _ProviderError("other", "端点返回 %s" % exc.status_code) from exc
        except openai.APIConnectionError as exc:
            raise _ProviderError("timeout", str(exc)) from exc
        return ("".join(chunks), in_tokens, out_tokens)

    raise ApiError("MODEL_NOT_CONFIGURED", "未登记的模型供应方: " + provider,
                   {"provider": provider})


# ---------- schema 校验 ----------

def validate_output(payload: Any, schema: dict[str, Any] | None) -> bool:
    """按 JSON Schema 校验模型输出。"""
    if not schema:
        return True
    import jsonschema

    try:
        jsonschema.validate(payload, schema)
    except jsonschema.ValidationError:
        return False
    except jsonschema.SchemaError:
        return False
    return True


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------- 调用主流程 ----------

def _event_project_id(session: Session, request: ModelRequest) -> str:
    """事件落库需要一个真实存在的事件项目。

    优先用请求自带项目；否则由共享层按成员关系与项目创建顺序解析。
    """
    from packages.shared.events import resolve_event_project

    return resolve_event_project(session, request.project_id)


def invoke_model(session: Session, request: ModelRequest,
                 sleep: Callable[[float], None] = time.sleep,
                 transport: Callable[..., tuple[str, int, int]] | None = None,
                 ) -> ModelResult:
    """执行一次模型调用，含降级、重试、schema 校验、计量记账与事件。

    transport 为注入的调用实现，便于测试；默认走供应商 SDK。
    """
    chain = resolve_profile_chain(session, request.agent_id, request.model_profile_id)
    check_agent_level(session, request.agent_id, request.data_level)
    prompt_digest = _digest(request.prompt)
    degraded = False
    fallback_from: str | None = None
    last_error: ApiError | None = None

    # 提交后再发起网络调用。
    #
    # 模型往返在本机端点普遍是 100–400 秒。SQLite 只有一个写锁，
    # 攥着事务不放，api 的写请求会全线撞「database is locked」——
    # 表现为 CEO 建项目、提需求全线 500。调用前只做读取，提交不会
    # 提前落库半成品状态；调用后的计量与事件在下面另行落库。
    session.commit()

    for index, profile in enumerate(chain):
        if not profile.enabled:
            last_error = ApiError("MODEL_NOT_CONFIGURED",
                                  "模型配置未启用: " + profile.model_profile_id,
                                  {"model_profile_id": profile.model_profile_id})
            continue
        # 降级路由重新执行等级检查
        try:
            check_profile_level(profile, request.data_level)
        except ApiError as exc:
            if index == 0:
                raise
            last_error = exc
            continue

        credential, _env_name = resolve_credential(profile)
        if not credential:
            last_error = ApiError("MODEL_NOT_CONFIGURED",
                                  "模型配置缺少凭据引用",
                                  {"model_profile_id": profile.model_profile_id})
            continue

        try:
            result = _invoke_with_retries(profile, request, credential, sleep, transport)
        except ApiError as exc:
            last_error = exc
            # 限流与超时超限按 07 第六章直接阻塞并升级，不做降级路由；
            # schema 不合法终止并记 blocked。其余错误允许尝试降级配置。
            if exc.code in ("MODEL_RATE_LIMITED", "MODEL_TIMEOUT",
                            "MODEL_SCHEMA_INVALID"):
                raise
            continue

        output, text, in_tokens, out_tokens, schema_valid, duration_ms = result

        if index > 0:
            degraded = True
            fallback_from = chain[0].model_profile_id
            append_event(session,
                         project_id=_event_project_id(session, request),
                         type="agent.model_degraded",
                         actor_id=request.agent_id,
                         payload={"agent_id": request.agent_id,
                                  "from_model": chain[0].model_id,
                                  "to_model": profile.model_id,
                                  "reason": last_error.code if last_error else "primary_failed",
                                  "data_policy_check": "passed"})

        cost = _estimate_cost(in_tokens, out_tokens)
        if request.project_id:
            project = session.get(Project, request.project_id)
            if project is not None:
                project.budget_used = float(project.budget_used or 0) + cost
                session.flush()
                # 记账后立即复核额度，超限即发 project.budget_exceeded 并暂停在途作业。
                from packages.shared.ops import enforce_budget

                enforce_budget(session, request.project_id, projected=0.0,
                               actor_id="service:budget")

        invocation = ModelInvocation(
            invocation_id=new_id("mi_"),
            agent_id=request.agent_id,
            task_id=request.task_id,
            model_profile_id=profile.model_profile_id,
            model_id=profile.model_id,
            prompt_digest=prompt_digest,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            duration_ms=duration_ms,
            schema_valid=schema_valid,
            degraded=degraded,
            data_level=request.data_level,
            created_at=now(),
        )
        session.add(invocation)
        session.flush()

        append_event(session,
                     project_id=_event_project_id(session, request),
                     type="agent.model_invoked",
                     actor_id=request.agent_id,
                     payload={"agent_id": request.agent_id,
                              "model_profile_id": profile.model_profile_id,
                              "model_id": profile.model_id,
                              "tokens": in_tokens + out_tokens,
                              "duration_ms": duration_ms,
                              "schema_valid": schema_valid})

        return ModelResult(output=output, text=text,
                           model_profile_id=profile.model_profile_id,
                           model_id=profile.model_id, degraded=degraded,
                           schema_valid=schema_valid,
                           input_tokens=in_tokens, output_tokens=out_tokens,
                           duration_ms=duration_ms, prompt_digest=prompt_digest,
                           invocation_id=invocation.invocation_id,
                           fallback_from=fallback_from,
                           data_level=request.data_level)

    if last_error is not None:
        raise last_error
    raise ApiError("MODEL_NOT_CONFIGURED", "无任何可用模型配置",
                   {"agent_id": request.agent_id})


def _invoke_with_retries(profile: ModelProfile, request: ModelRequest,
                         credential: str, sleep: Callable[[float], None],
                         transport: Callable[..., tuple[str, int, int]] | None,
                         ) -> tuple[Any, str, int, int, bool, int]:
    """单配置的调用：限流退避、超时重试、schema 校验与有限修复。"""
    call = transport or _call_provider
    timeout = float(profile.timeout_seconds or 120)
    started = time.monotonic()

    rate_attempts = 0
    timeout_attempts = 0
    text = ""
    in_tokens = 0
    out_tokens = 0

    while True:
        try:
            text, in_tokens, out_tokens = call(profile, request, credential, timeout)
            break
        except _ProviderError as exc:
            if exc.category == "rate_limit":
                if rate_attempts >= RATE_LIMIT_MAX_ATTEMPTS:
                    raise ApiError("MODEL_RATE_LIMITED",
                                   "外部模型限流，重试次数已用尽",
                                   {"model_profile_id": profile.model_profile_id,
                                    "attempts": rate_attempts}) from exc
                delay = min(RATE_LIMIT_BASE_SECONDS * (2 ** rate_attempts),
                            RATE_LIMIT_MAX_SECONDS)
                rate_attempts += 1
                sleep(delay)
                continue
            if exc.category == "timeout":
                if timeout_attempts >= TIMEOUT_MAX_ATTEMPTS:
                    raise ApiError("MODEL_TIMEOUT", "模型调用超时，重试次数已用尽",
                                   {"model_profile_id": profile.model_profile_id,
                                    "attempts": timeout_attempts}) from exc
                timeout_attempts += 1
                sleep(TIMEOUT_FIXED_SECONDS)
                continue
            raise ApiError("MODEL_NOT_CONFIGURED", "模型端点调用失败",
                           {"model_profile_id": profile.model_profile_id,
                            "detail": exc.message}) from exc

    duration_ms = int((time.monotonic() - started) * 1000)

    # 输出解析与 schema 校验
    output: Any = None
    schema_valid = True
    if request.output_schema:
        try:
            output = _extract_json(text)
        except ValueError:
            output = None
        schema_valid = validate_output(output, request.output_schema)
        if not schema_valid:
            for _ in range(SCHEMA_REPAIR_ATTEMPTS):
                repair_request = ModelRequest(
                    agent_id=request.agent_id,
                    prompt=(request.prompt
                            + "\n\n上一次输出不符合 schema，请仅输出符合 schema 的 JSON。"),
                    system=request.system,
                    data_level=request.data_level,
                    output_schema=request.output_schema,
                    project_id=request.project_id,
                    task_id=request.task_id,
                    model_profile_id=request.model_profile_id,
                    max_output_tokens=request.max_output_tokens,
                )
                try:
                    text, in_tokens, out_tokens = call(profile, repair_request,
                                                      credential, timeout)
                except _ProviderError as exc:
                    raise ApiError("MODEL_NOT_CONFIGURED", "模型端点调用失败",
                                   {"model_profile_id": profile.model_profile_id,
                                    "detail": exc.message}) from exc
                try:
                    output = _extract_json(text)
                except ValueError:
                    output = None
                schema_valid = validate_output(output, request.output_schema)
                if schema_valid:
                    break
        if not schema_valid:
            raise ApiError("MODEL_SCHEMA_INVALID",
                           "模型输出不符合 schema，修复次数已用尽",
                           {"model_profile_id": profile.model_profile_id})
    else:
        output = text

    return output, text, in_tokens, out_tokens, schema_valid, duration_ms


def probe_profile(profile: ModelProfile,
                  transport: Callable[..., tuple[str, int, int]] | None = None,
                  ) -> HealthReport:
    """健康检查：连通性与凭据可用性。不产生调用记录。"""
    credential, _env = resolve_credential(profile)
    if not credential:
        return HealthReport(model_profile_id=profile.model_profile_id,
                            model_id=profile.model_id, endpoint=profile.endpoint,
                            reachable=False, latency_ms=0,
                            detail="缺少凭据引用",
                            credential_present=False)
    request = ModelRequest(agent_id="service:healthcheck",
                            prompt="ping", max_output_tokens=1)
    started = time.monotonic()
    try:
        call = transport or _call_provider
        call(profile, request, credential, float(profile.timeout_seconds or 120))
    except Exception as exc:  # 健康检查只报告，不抛错
        return HealthReport(model_profile_id=profile.model_profile_id,
                            model_id=profile.model_id, endpoint=profile.endpoint,
                            reachable=False,
                            latency_ms=int((time.monotonic() - started) * 1000),
                            detail=str(exc), credential_present=True)
    return HealthReport(model_profile_id=profile.model_profile_id,
                        model_id=profile.model_id, endpoint=profile.endpoint,
                        reachable=True,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        detail="ok", credential_present=True)


def summarize_levels(levels: Sequence[str]) -> str:
    """按等级排序输出，便于诊断。"""
    return ",".join(sorted(levels, key=lambda lv: DATA_LEVEL_ORDER.get(lv, 0)))
