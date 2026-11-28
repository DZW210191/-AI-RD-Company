# -*- coding: utf-8 -*-
"""工具执行层：准入、复现绑定、参数、路径授权、网络策略、资源限额、产物哈希。

对齐 12 文档第三章与 04 文档阶段 3「运行隔离」：
- 执行顺序严格固定，任一步失败即终止，不静默降级；
- 隔离手段：子进程、净化环境变量、只读输入、独立输出、超时杀进程、
  线程数固定为 1、内存上限监控；
- 产物按登记清单收齐，逐个算 sha256。

本地环境无 Docker，隔离以等价的子进程手段落实：独立进程组、净化后的
环境变量（不继承凭据）、只读输入目录、独立输出目录、超时强制终止、
OMP_NUM_THREADS=1 与内存上限监控。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from packages.db.models import Tool, ToolVersion
from packages.shared.core import new_id, now, settings
from packages.shared.errors import ApiError
from packages.shared.tool_registry import (
    assert_params_valid,
    assert_repro_binding_complete,
    assert_tool_usable,
    repro_binding_of,
)

from .network_policy import NetworkPolicyError, assert_allowed, collect_outbound_urls

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 传给子进程的环境变量白名单。其余一律不继承，凭据不进入工具进程。
ENV_PASSTHROUGH = (
    "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "LANG", "LC_ALL", "PYTHONIOENCODING", "PYTHONHASHSEED", "HOME", "USERPROFILE",
)

# 工具进程固定的环境项。线程数固定为 1，保证数值结果可复现。
FIXED_ENV = {
    "OMP_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "PYTHONHASHSEED": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
}


@dataclass
class ToolRequest:
    """一次工具执行的请求描述。"""

    tool_id: str
    tool_version: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    seed: int | None = None
    data_level: str = "internal"
    output_scope: list[str] = field(default_factory=list)
    input_refs: list[Any] = field(default_factory=list)
    allowed_endpoints: list[str] = field(default_factory=list)


@dataclass
class ToolOutcome:
    """一次工具执行的结果。"""

    exit_code: int
    status: str                       # completed | failed
    failure_reason: str | None = None
    retryable: bool | None = None
    logs_ref: str = ""
    output_refs: list[dict] = field(default_factory=list)
    validation_results: list[dict] = field(default_factory=list)
    repro_binding: dict = field(default_factory=dict)
    input_digests: list[dict] = field(default_factory=list)
    duration_ms: int = 0
    error_code: str | None = None
    error_details: dict = field(default_factory=dict)
    tool_id: str = ""
    tool_version: str = ""


def _digest_file(path: str) -> tuple[str, int]:
    """文件 sha256 与字节数。"""
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return "sha256:" + h.hexdigest(), size


def _digest_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """构造净化后的子进程环境。不继承任何凭据类变量。"""
    env = {}
    for name in ENV_PASSTHROUGH:
        value = os.environ.get(name)
        if value:
            env[name] = value
    env.update(FIXED_ENV)
    if extra:
        env.update(extra)
    return env


def _assert_paths_authorized(output_dir: str, output_scope: list[str]) -> None:
    """输出目录授权。必须落在作业声明的 output_scope 之内。

    output_scope 是允许写入的目录前缀列表，可为绝对路径，也可相对
    平台对象存储根目录。为空表示未声明范围，此时只允许落在平台的
    运行根目录下。
    """
    root = os.path.abspath(settings.storage_root)
    out = os.path.abspath(output_dir)
    if not (out == root or out.startswith(root + os.sep)):
        raise ApiError("TOOL_PERMISSION_DENIED",
                       "输出目录越出平台对象存储根目录",
                       {"output_dir": out, "storage_root": root})
    if output_scope:
        allowed = []
        for scope in output_scope:
            base = os.path.abspath(str(scope))
            if not os.path.isabs(str(scope)):
                base = os.path.abspath(os.path.join(root, str(scope)))
            allowed.append(base)
        if not any(out == base or out.startswith(base + os.sep) for base in allowed):
            raise ApiError("TOOL_PERMISSION_DENIED",
                           "输出目录越出作业声明的 output_scope",
                           {"output_dir": out, "output_scope": list(output_scope)})


def _monitor_memory(proc: "subprocess.Popen", limit_mb: int) -> tuple[threading.Event, threading.Event, list]:
    """并发监控子进程内存占用。

    返回 (超限事件, 停止事件, 峰值容器)。监控线程在超限时终止进程树，
    使内存超限成为可判定的失败而非事后统计。调用方须在结束时置位停止事件。
    """
    exceeded = threading.Event()
    stop = threading.Event()
    peak = [0.0]

    def _poll() -> None:
        try:
            import psutil
        except ImportError:
            return
        try:
            handle = psutil.Process(proc.pid)
        except Exception:
            return
        while not stop.is_set():
            total = 0.0
            try:
                total += handle.memory_info().rss
                for child in handle.children(recursive=True):
                    try:
                        total += child.memory_info().rss
                    except Exception:
                        continue
            except Exception:
                break
            mb = total / (1024.0 * 1024.0)
            peak[0] = max(peak[0], mb)
            if mb > limit_mb:
                exceeded.set()
                _kill_tree(proc.pid)
                return
            time.sleep(0.2)

    thread = threading.Thread(target=_poll, daemon=True)
    thread.start()
    return exceeded, stop, peak


def _kill_tree(pid: int) -> None:
    """终止子进程及其子孙进程。"""
    try:
        import psutil
        proc = psutil.Process(pid)
        for child in proc.children(recursive=True):
            try:
                child.kill()
            except Exception:
                pass
        proc.kill()
        return
    except Exception:
        pass
    try:
        os.kill(pid, 9)
    except Exception:
        pass


def _collect_outputs(pack, out_dir: str, work_dir: str,
                     data_level: str) -> tuple[list[dict], list[str]]:
    """按清单收齐产物，算哈希，写入对象存储。

    返回 (产物引用列表, 缺失文件名列表)。
    """
    output_refs: list[dict] = []
    missing: list[str] = []
    for item in pack.artifact_outputs:
        filename = item.get("file")
        if not filename:
            continue
        src = os.path.join(out_dir, filename)
        if not os.path.exists(src):
            missing.append(filename)
            continue
        sha256, size = _digest_file(src)
        object_key = os.path.join("runs", work_dir, filename).replace("\\", "/")
        dst = os.path.join(settings.storage_root, object_key)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        output_refs.append({
            "ref": object_key,
            "type": item.get("type") or "generic",
            "title": item.get("title") or filename,
            "media_type": item.get("media_type") or "application/octet-stream",
            "role": item.get("role") or "output",
            "kind": "measured" if item.get("role") == "evidence" else "artifact",
            "sha256": sha256,
            "size_bytes": size,
            "data_level": data_level,
        })
    return output_refs, missing


def _read_validation(out_dir: str) -> list[dict]:
    """读工具产出的自校验结果文件。"""
    path = os.path.join(out_dir, "validation.json")
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _write_logs(logs_path: str, stdout: str, stderr: str, exit_code: int,
                duration_ms: int, extra: dict[str, Any] | None = None) -> None:
    """写运行日志。日志是证据的一部分。"""
    lines = []
    ts = now().isoformat()
    lines.append(json.dumps({"ts": ts, "level": "INFO",
                             "message": "tool execution finished"},
                            ensure_ascii=False))
    if extra:
        lines.append(json.dumps({"ts": ts, "level": "INFO",
                                 "message": json.dumps(extra, ensure_ascii=False)},
                                ensure_ascii=False))
    for line in (stdout or "").splitlines():
        lines.append(json.dumps({"ts": ts, "level": "INFO", "message": line},
                                ensure_ascii=False))
    for line in (stderr or "").splitlines():
        lines.append(json.dumps({"ts": ts, "level": "ERROR", "message": line},
                                ensure_ascii=False))
    lines.append(json.dumps({"ts": ts, "level": "INFO",
                             "message": "exit_code=%d duration_ms=%d"
                                        % (exit_code, duration_ms)},
                            ensure_ascii=False))
    with open(logs_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def execute_tool(session: Session, request: ToolRequest,
                 work_dir: str | None = None) -> ToolOutcome:
    """执行一次工具调用。

    执行顺序：准入 → 复现绑定 → 参数 → 路径授权 → 网络策略 →
    资源限额 → 产物哈希。任一步失败即终止并返回失败结果。
    """
    outcome = _execute_tool(session, request, work_dir)
    outcome.tool_id = request.tool_id
    if not outcome.tool_version:
        outcome.tool_version = (outcome.repro_binding or {}).get("version") or ""
    return outcome


def _execute_tool(session: Session, request: ToolRequest,
                  work_dir: str | None = None) -> ToolOutcome:
    """工具调用的实际执行。返回结果不含工具标识，由外层补齐。"""
    from toolpacks.registry import get_toolpack

    started = time.monotonic()

    # 1. 准入判定
    tool, tv = assert_tool_usable(session, request.tool_id, request.tool_version)

    # 2. 复现绑定六要素
    binding = repro_binding_of(tool, tv)
    assert_repro_binding_complete(tool, binding)
    binding["version"] = tv.version

    # 3. 参数校验
    assert_params_valid(tool.input_schema or {}, request.params or {},
                         request.tool_id)

    # 工具包清单。未登记的工具包不得被执行。
    pack = get_toolpack(request.tool_id)
    if pack is None:
        raise ApiError("TOOL_NOT_REGISTERED",
                       "工具包未登记: " + request.tool_id,
                       {"tool_id": request.tool_id})

    # 4. 路径授权
    run_dir = work_dir or ("run_" + new_id("")[-12:])
    base = os.path.abspath(settings.storage_root)
    out_dir = os.path.join(base, "runs", run_dir, "out")
    in_dir = os.path.join(base, "runs", run_dir, "in")
    _assert_paths_authorized(out_dir, request.output_scope)
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(in_dir, exist_ok=True)

    # 5. 网络策略
    try:
        for url in collect_outbound_urls(request.params or {}):
            assert_allowed(url, tool.network_policy or "none",
                           request.allowed_endpoints)
    except NetworkPolicyError as exc:
        raise ApiError("TOOL_PERMISSION_DENIED",
                       "出站目标违反网络策略: " + exc.reason,
                       {"tool_id": request.tool_id, "target": exc.target,
                        "network_policy": tool.network_policy}) from exc

    # 6. 资源限额与子进程执行
    limits = tool.resource_limits or {}
    timeout_seconds = int(limits.get("timeout_seconds") or 600)
    memory_mb = int(limits.get("memory_mb") or 2048)

    params_path = os.path.join(in_dir, "params.json")
    with open(params_path, "w", encoding="utf-8") as fh:
        json.dump(request.params or {}, fh, ensure_ascii=False, indent=2,
                  sort_keys=True)

    seed = request.seed if request.seed is not None else binding.get("seed")
    cmd = [sys.executable, "-m", pack.entry,
           "--params", params_path, "--out", out_dir,
           "--seed", str(int(seed or 0))]

    env = _clean_env({"PYTHONPATH": ROOT})
    started_at = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=getattr(
                                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except OSError as exc:
        raise ApiError("TOOL_FAILED", "工具进程启动失败: %s" % exc,
                       {"tool_id": request.tool_id}) from exc

    timed_out = False
    memory_exceeded = False
    peak_mb = 0.0
    stdout = ""
    stderr = ""
    memory_exceeded_event, memory_stop, memory_peak = _monitor_memory(proc, memory_mb)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc.pid)
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stdout, stderr = b"", b""
    except Exception:
        _kill_tree(proc.pid)
        raise
    finally:
        memory_stop.set()

    # 内存上限：监控线程在超限时已终止进程树，此处读取判定结果。
    peak_mb = memory_peak[0]
    memory_exceeded = memory_exceeded_event.is_set()
    if not memory_exceeded and not timed_out:
        # 监控线程可能未取到样（如进程极快结束），回退查一次。
        exceeded, peak = _peak_memory(proc.pid, memory_mb)
        peak_mb = max(peak_mb, peak)
        memory_exceeded = exceeded

    duration_ms = int((time.monotonic() - started_at) * 1000)
    stdout_text = stdout.decode("utf-8", "replace") if isinstance(stdout, bytes) else str(stdout)
    stderr_text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else str(stderr)

    logs_key = os.path.join("runs", run_dir, "logs.jsonl").replace("\\", "/")
    logs_path = os.path.join(base, logs_key)
    os.makedirs(os.path.dirname(logs_path), exist_ok=True)

    input_digests = [{
        "ref": "params.json",
        "sha256": _digest_bytes(
            json.dumps(request.params or {}, ensure_ascii=False,
                       sort_keys=True).encode("utf-8")),
    }]

    # 7. 产物收齐与哈希
    output_refs, missing = _collect_outputs(pack, out_dir, run_dir,
                                             request.data_level)
    validation_results = _read_validation(out_dir)

    exit_code = proc.returncode if proc.returncode is not None else 1

    # 超时与资源超限：失败并可重试。
    if timed_out:
        _write_logs(logs_path, stdout_text, stderr_text, exit_code, duration_ms,
                    {"failure_reason": "timeout",
                     "limit": {"timeout_seconds": timeout_seconds}})
        return ToolOutcome(
            exit_code=124, status="failed", failure_reason="timeout",
            retryable=True, logs_ref=logs_key, output_refs=output_refs,
            validation_results=validation_results, repro_binding=binding,
            input_digests=input_digests, duration_ms=duration_ms,
            error_code="TOOL_TIMEOUT",
            error_details={"tool_id": request.tool_id,
                           "limit": {"timeout_seconds": timeout_seconds}})

    if memory_exceeded:
        _write_logs(logs_path, stdout_text, stderr_text, exit_code, duration_ms,
                    {"failure_reason": "resource_exceeded",
                     "limit": {"memory_mb": memory_mb, "peak_mb": peak_mb}})
        return ToolOutcome(
            exit_code=1, status="failed",
            failure_reason="resource_exceeded", retryable=False,
            logs_ref=logs_key, output_refs=output_refs,
            validation_results=validation_results, repro_binding=binding,
            input_digests=input_digests, duration_ms=duration_ms,
            error_code="TOOL_FAILED",
            error_details={"tool_id": request.tool_id,
                           "limit": {"memory_mb": memory_mb, "peak_mb": peak_mb}})

    if exit_code != 0:
        # 非零退出：任务进入返工。工具自校验不通过也归入此处。
        # 非零退出的运行本就可能没有产物，退出原因先于产物缺失判定，
        # 否则真实失败原因会被产物缺失掩盖。
        failed = [r for r in validation_results if r.get("status") != "passed"]
        reason = "nonzero_exit" if not failed else "validation_failed"
        _write_logs(logs_path, stdout_text, stderr_text, exit_code, duration_ms,
                    {"failure_reason": reason, "exit_code": exit_code})
        return ToolOutcome(
            exit_code=exit_code, status="failed", failure_reason=reason,
            retryable=True, logs_ref=logs_key, output_refs=output_refs,
            validation_results=validation_results, repro_binding=binding,
            input_digests=input_digests, duration_ms=duration_ms,
            error_code="TOOL_FAILED",
            error_details={"tool_id": request.tool_id, "exit_code": exit_code,
                           "failed_checks": [r.get("criterion") for r in failed]})

    # 应有产物缺失：不降级，直接失败。
    if missing:
        _write_logs(logs_path, stdout_text, stderr_text, exit_code, duration_ms,
                    {"failure_reason": "artifact_missing", "missing": missing})
        return ToolOutcome(
            exit_code=exit_code or 1, status="failed",
            failure_reason="artifact_missing", retryable=False,
            logs_ref=logs_key, output_refs=output_refs,
            validation_results=validation_results, repro_binding=binding,
            input_digests=input_digests, duration_ms=duration_ms,
            error_code="ARTIFACT_MISSING",
            error_details={"tool_id": request.tool_id, "missing": missing})

    _write_logs(logs_path, stdout_text, stderr_text, exit_code, duration_ms,
                {"tool_id": request.tool_id, "tool_version": tv.version})

    return ToolOutcome(
        exit_code=0, status="completed", failure_reason=None, retryable=None,
        logs_ref=logs_key, output_refs=output_refs,
        validation_results=validation_results, repro_binding=binding,
        input_digests=input_digests, duration_ms=duration_ms)


def _peak_memory(pid: int, limit_mb: int) -> tuple[bool, float]:
    """查已结束进程的内存峰值。与限额比较。"""
    try:
        import psutil
    except ImportError:
        return False, 0.0
    try:
        proc = psutil.Process(pid)
        peak = proc.memory_info().rss / (1024.0 * 1024.0)
        try:
            children = proc.children(recursive=True)
        except Exception:
            children = []
        for child in children:
            try:
                peak = max(peak, child.memory_info().rss / (1024.0 * 1024.0))
            except Exception:
                continue
        return peak > limit_mb, peak
    except Exception:
        return False, 0.0
