# -*- coding: utf-8 -*-
"""工具注册表：准入判定、参数校验、版本注册。

对齐 12 文档的登记原则：
- 未登记的工具不得被调用；
- 接入状态为 pending 或 blocked 的工具不得被项目调度选用；
- 复现绑定是计算类工具的必填项，缺一拒绝启动；
- 版本升级产生新版本记录，历史运行记录仍指向旧版本，不就地修改。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.db.models import Tool, ToolVersion
from packages.shared.core import new_id, now
from packages.shared.errors import ApiError
from packages.shared.events import append_event, resolve_event_project

# 计算类工具须齐备的复现绑定六要素（12 文档第三章、第六章）。
REPRO_FIELDS = ("rng_algorithm", "seed", "image_digest", "toolchain_lock_sha256",
                "thread_count", "float_mode")

# 计算类工具的层级标记。学科研究工具一律为计算类。
COMPUTATIONAL_LAYERS = ("discipline",)


def get_tool(session: Session, tool_id: str) -> Tool:
    t = session.get(Tool, tool_id)
    if t is None:
        raise ApiError("TOOL_NOT_REGISTERED", "工具未登记: " + tool_id,
                       {"tool_id": tool_id})
    return t


def latest_tool_version(session: Session, tool_id: str) -> ToolVersion | None:
    return session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == tool_id)
        .order_by(ToolVersion.created_at.desc()).limit(1)).scalar_one_or_none()


def resolve_tool_version(session: Session, tool_id: str,
                         version: str | None = None) -> ToolVersion:
    """取工具版本。指定版本不存在时返回 TOOL_VERSION_STALE。"""
    if version:
        tv = session.execute(
            select(ToolVersion).where(ToolVersion.tool_id == tool_id,
                                      ToolVersion.version == version)).scalar_one_or_none()
        if tv is None:
            raise ApiError("TOOL_VERSION_STALE",
                           "工具版本未登记: %s@%s" % (tool_id, version),
                           {"tool_id": tool_id, "tool_version": version})
        return tv
    tv = latest_tool_version(session, tool_id)
    if tv is None:
        raise ApiError("TOOL_VERSION_STALE", "工具无登记版本: " + tool_id,
                       {"tool_id": tool_id})
    return tv


def is_computational(tool: Tool) -> bool:
    return tool.layer in COMPUTATIONAL_LAYERS


def assert_tool_usable(session: Session, tool_id: str,
                       version: str | None = None) -> tuple[Tool, ToolVersion]:
    """准入判定。未登记、pending/blocked、版本不符均在此拦下。

    返回 (工具, 工具版本)。
    """
    tool = get_tool(session, tool_id)
    if tool.availability != "available":
        raise ApiError("TOOL_NOT_REGISTERED",
                       "工具接入状态为 %s，不得被调用: %s"
                       % (tool.availability, tool_id),
                       {"tool_id": tool_id, "availability": tool.availability,
                        "gap_reason": tool.gap_reason or ""})
    tv = resolve_tool_version(session, tool_id, version)
    return tool, tv


def repro_binding_of(tool: Tool, tv: ToolVersion) -> dict:
    """组装复现绑定六要素。工具规格优先，版本记录补齐缺项。"""
    binding = dict(tool.reproducibility_binding or {})
    binding.setdefault("rng_algorithm", tv.rng_algorithm)
    binding.setdefault("seed", tv.default_seed)
    binding.setdefault("image_digest", tv.image_digest)
    binding.setdefault("toolchain_lock_sha256", tv.toolchain_lock_sha256)
    binding.setdefault("thread_count", tv.thread_count)
    binding.setdefault("float_mode", tv.float_mode)
    return binding


def missing_repro_fields(binding: dict) -> list[str]:
    """返回复现绑定中缺失或为空的要素名。"""
    missing = []
    for key in REPRO_FIELDS:
        val = binding.get(key)
        if val is None or val == "":
            missing.append(key)
    return missing


def assert_repro_binding_complete(tool: Tool, binding: dict) -> None:
    """计算类工具的复现绑定校验。缺任一要素拒绝启动。

    非计算类工具（文件存取、文档生成、检索抓取、模型调用）标注复现绑定
    不适用，不受此约束。
    """
    if not is_computational(tool):
        return
    missing = missing_repro_fields(binding)
    if missing:
        raise ApiError("TOOL_NOT_REGISTERED",
                       "复现绑定六要素不全，工具拒绝启动: " + tool.tool_id,
                       {"tool_id": tool.tool_id, "missing": missing,
                        "required": list(REPRO_FIELDS)})


# ---------- 参数校验 ----------

_TYPE_CHECKS = {
    "字符串": lambda v: isinstance(v, str),
    "整数": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "浮点": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "数组": lambda v: isinstance(v, (list, tuple)),
    "对象": lambda v: isinstance(v, dict),
    "布尔": lambda v: isinstance(v, bool),
    "枚举": lambda v: isinstance(v, str),
}


def validate_params(schema: dict, params: dict) -> list[str]:
    """按 input_schema 逐字段校验参数。

    返回错误说明列表，空列表表示通过。校验覆盖：必填、未知字段、类型。
    """
    errors: list[str] = []
    fields = (schema or {}).get("fields") or []
    declared = {f["field"] for f in fields}
    for key in params:
        if key not in declared:
            errors.append("未登记的输入字段: " + key)
    for f in fields:
        name = f["field"]
        present = name in params and params[name] is not None
        if not present:
            if f.get("required"):
                errors.append("缺少必填输入字段: " + name)
            continue
        value = params[name]
        ftype = f.get("type")
        check = _TYPE_CHECKS.get(ftype)
        if check is not None and not check(value):
            errors.append("输入字段 %s 类型应为 %s" % (name, ftype))
    return errors


def assert_params_valid(schema: dict, params: dict, tool_id: str) -> None:
    errors = validate_params(schema, params)
    if errors:
        raise ApiError("TOOL_INPUT_INVALID",
                       "输入参数不符合登记的 input_schema: " + tool_id,
                       {"tool_id": tool_id, "errors": errors})


# ---------- 版本注册 ----------

def register_tool_version(session: Session, tool_id: str, version: str, *,
                           actor_id: str, image_digest: str,
                           toolchain_lock_sha256: str,
                           rng_algorithm: str = "PCG64",
                           default_seed: int | None = None,
                           thread_count: int = 1,
                           float_mode: str = "IEEE754",
                           validation_report: dict | None = None) -> ToolVersion:
    """登记工具的新版本。

    版本升级不改变 capability，但需重新执行准入验证：工具与依赖它的
    实验室能力回落 pending，直至新版本通过验证。历史运行记录仍指向旧
    版本，不就地修改。
    """
    tool = get_tool(session, tool_id)
    existing = session.execute(
        select(ToolVersion).where(ToolVersion.tool_id == tool_id,
                                  ToolVersion.version == version)).scalar_one_or_none()
    if existing is not None:
        raise ApiError("CONFLICT", "工具版本已登记: %s@%s" % (tool_id, version),
                       {"tool_id": tool_id, "tool_version": version})

    tv = ToolVersion(
        tool_version_id=new_id("tv_"), tool_id=tool_id, version=version,
        image_digest=image_digest, toolchain_lock_sha256=toolchain_lock_sha256,
        rng_algorithm=rng_algorithm, default_seed=default_seed,
        thread_count=thread_count, float_mode=float_mode,
        validated_at=None, validation_report=validation_report or {},
        created_at=now())
    session.add(tv)
    session.flush()

    from_version = latest_tool_version(session, tool_id)
    previous_version = from_version.version if from_version is not None else ""

    tool.availability = "pending"
    tool.revision += 1
    binding = dict(tool.reproducibility_binding or {})
    binding.update({
        "rng_algorithm": rng_algorithm,
        "seed": default_seed,
        "image_digest": image_digest,
        "toolchain_lock_sha256": toolchain_lock_sha256,
        "thread_count": thread_count,
        "float_mode": float_mode,
    })
    tool.reproducibility_binding = binding
    session.flush()

    project_id = resolve_event_project(session, None)
    append_event(session, project_id=project_id, type="tool.spec_updated",
                 actor_id=actor_id,
                 payload={"tool_id": tool_id, "from_version": previous_version,
                          "to_version": version, "availability": "pending"})

    _demote_labs(session, tool_id, actor_id=actor_id)
    return tv


def _sync_labs(session: Session, tool_id: str, *, actor_id: str) -> None:
    """按依赖工具的当前状态重算实验室能力与实验室的接入状态。

    12 文档第五章：实验室能力的 availability 由其依赖工具的 availability
    推导；能力的 gap_reason 汇总自各工具的 gap_reason。

    推导而非复制 —— 一个能力可能依赖多个工具，只有全部可用才算可用。
    """
    from packages.db.models import CapabilityAvailability, Lab, LabCapability

    caps = [c for c in session.execute(select(LabCapability)).scalars()
            if tool_id in (c.linked_tool_ids or [])]
    for cap in caps:
        gaps = []
        for tid in (cap.linked_tool_ids or []):
            t = session.get(Tool, tid)
            if t is None:
                gaps.append("%s: 未登记" % tid)
            elif t.availability != "available":
                gaps.append("%s: %s" % (tid, t.gap_reason or t.availability))
        derived = "available" if not gaps else "pending"

        cap.availability = derived
        cap.gap_reason = "" if derived == "available" else "；".join(gaps)
        session.flush()

        lab = session.get(Lab, cap.lab_id)
        if lab is not None:
            lab.status = derived
            lab.gap_reason = cap.gap_reason
            session.flush()

        avail = session.execute(
            select(CapabilityAvailability)
            .where(CapabilityAvailability.subject_type == "lab",
                   CapabilityAvailability.subject_id == cap.lab_id)
        ).scalar_one_or_none()
        if avail is None:
            avail = CapabilityAvailability(
                availability_id=new_id("avail_"), subject_type="lab",
                subject_id=cap.lab_id, availability=derived,
                gap_reason=cap.gap_reason, verified_at=None,
                verified_tool_version=None, sample_ref=None, updated_at=now())
            session.add(avail)
        else:
            avail.availability = derived
            avail.gap_reason = cap.gap_reason
            avail.verified_at = now() if derived == "available" else None
            avail.updated_at = now()
        session.flush()


def _promote_labs(session: Session, tool_id: str, *, actor_id: str) -> None:
    """工具转为 available 时，依赖它的实验室能力按推导结果同步。"""
    _sync_labs(session, tool_id, actor_id=actor_id)


def _demote_labs(session: Session, tool_id: str, *, actor_id: str) -> None:
    """工具回落 pending 时，依赖它的实验室能力同步回落。"""
    _sync_labs(session, tool_id, actor_id=actor_id)



def set_availability(session: Session, tool_id: str, availability: str, *,
                     actor_id: str, gap_reason: str | None = None,
                     sample_ref: str | None = None) -> Tool:
    """变更工具接入状态。pending 与 blocked 必须写明缺口。"""
    tool = get_tool(session, tool_id)
    if availability not in ("available", "pending", "blocked"):
        raise ApiError("VALIDATION_FAILED",
                       "接入状态只能是 available / pending / blocked",
                       {"availability": availability})
    if availability != "available" and not (gap_reason or tool.gap_reason):
        raise ApiError("VALIDATION_FAILED", "未就绪的工具必须写明缺口说明",
                       {"tool_id": tool_id})
    previous = tool.availability
    tool.availability = availability
    if gap_reason is not None:
        tool.gap_reason = gap_reason
    tool.revision += 1
    session.flush()

    from packages.db.models import CapabilityAvailability

    avail = session.execute(
        select(CapabilityAvailability)
        .where(CapabilityAvailability.subject_type == "tool",
               CapabilityAvailability.subject_id == tool_id)).scalar_one_or_none()
    if avail is None:
        avail = CapabilityAvailability(
            availability_id=new_id("avail_"), subject_type="tool",
            subject_id=tool_id, availability=availability,
            gap_reason=tool.gap_reason or "", verified_at=None,
            verified_tool_version=None, sample_ref=sample_ref, updated_at=now())
        session.add(avail)
    else:
        avail.availability = availability
        avail.gap_reason = tool.gap_reason or ""
        avail.verified_at = now() if availability == "available" else None
        avail.sample_ref = sample_ref
        avail.updated_at = now()
    session.flush()

    append_event(session, project_id=resolve_event_project(session, None),
                 type="tool.availability_changed", actor_id=actor_id,
                 payload={"tool_id": tool_id, "lab_id": None,
                          "from": previous, "to": availability,
                          "gap_reason": tool.gap_reason or ""})

    # 工具与依赖它的实验室能力必须同向变更。只在降级时同步会让三处状态
    # 互相矛盾 —— 工具 available、能力 pending、登记册仍写 pending，
    # 谁也不知道该信哪个。
    if previous != "available" and availability == "available":
        _promote_labs(session, tool_id, actor_id=actor_id)
    elif previous == "available" and availability != "available":
        _demote_labs(session, tool_id, actor_id=actor_id)
    return tool


def sync_spec_availability(session: Session, *, actor_id: str,
                            apply: bool = False) -> dict[str, Any]:
    """把存量库的工具接入状态对齐到当前登记规格。

    种子只写「不存在的行」，规格改了就够不到存量库。规格从 pending 改成
    available 之后，老库里的工具永远停在 pending —— 分解时 _runnable_tools
    只取 available，模型看不到这些工具包，学科岗位永远派不到活。

    只对齐一种情形：**种子遗留**。判定依据是 revision == 1 且当前状态是
    pending —— revision 大于 1 说明这个工具经历过版本升级或人工变更，
    它回落 pending 是有意的，不该被规格覆盖。

    规格本身写着 pending 的工具不动：那些是真的缺前置条件（模型库未就位、
    数据许可未取得），不是登记漂移。

    **input_schema 也在这里对齐**。种子只写 input_schema，规格改了字段
    登记之后存量库永远够不到 —— 执行层的参数校验按库里的 schema 走，
    于是新登记的字段被判「未登记的输入字段」，参数校验直接拒绝。

    返回 {"diffs": [...], "applied": n, "schema_applied": m}。
    """
    from packages.db.tool_specs import get_spec

    diffs: list[dict[str, Any]] = []
    for tool in session.execute(select(Tool)).scalars():
        spec = get_spec(tool.tool_id)
        if spec is None:
            continue
        target = spec.get("availability") or ""
        if target != "available":
            continue
        if tool.availability == "available":
            continue
        if tool.availability != "pending" or int(tool.revision or 1) != 1:
            continue
        diffs.append({
            "tool_id": tool.tool_id,
            "current": tool.availability,
            "spec": target,
            "current_gap_reason": tool.gap_reason or "",
            "spec_gap_reason": spec.get("gap_reason") or "",
        })

    applied = 0
    if apply:
        for d in diffs:
            set_availability(session, d["tool_id"], "available",
                             actor_id=actor_id, gap_reason="")
            applied += 1
    schema_applied = _sync_input_schemas(session, apply=apply)
    return {"diffs": diffs, "applied": applied,
            "schema_applied": schema_applied}


def _sync_input_schemas(session: Session, *, apply: bool) -> int:
    """把工具的 input_schema 对齐到当前登记规格。

    只补**新增字段**与**必填标志变化**，不动已登记字段的类型与约束：
    存量库里已登记字段的类型被改掉会让历史运行的入参突然不合规。

    返回对齐的工具数。
    """
    from packages.db.tool_specs import get_spec

    count = 0
    for tool in session.execute(select(Tool)).scalars():
        spec = get_spec(tool.tool_id)
        if spec is None:
            continue
        target = {"fields": list(spec["inputs"])}
        current = tool.input_schema or {}
        if current == target:
            continue
        if not apply:
            count += 1
            continue
        merged = _merge_input_schema(current, target)
        if merged == current:
            continue
        tool.input_schema = merged
        tool.revision += 1
        count += 1
    if apply:
        session.flush()
    return count


def _merge_input_schema(current: dict, target: dict) -> dict:
    """按字段名合并两个 input_schema。

    已登记字段保留库里的类型与约束，只把新规格里新增的字段补进去；
    必填标志取两者中更严的那个（原来必填的不能变成选填）。
    """
    cur_fields = (current or {}).get("fields") or []
    tgt_fields = (target or {}).get("fields") or []
    cur_by_name = {f.get("field"): f for f in cur_fields if f.get("field")}
    out: list[dict] = []
    for tf in tgt_fields:
        name = tf.get("field")
        if not name:
            continue
        cf = cur_by_name.get(name)
        if cf is None:
            out.append(dict(tf))
            continue
        merged = dict(cf)
        merged["required"] = bool(cf.get("required")) or bool(tf.get("required"))
        if not merged.get("constraint"):
            merged["constraint"] = tf.get("constraint", "")
        out.append(merged)
    # 库里有、规格里没有的字段保留在末尾：可能是该库特有的扩展。
    tgt_names = {f.get("field") for f in tgt_fields}
    for cf in cur_fields:
        if cf.get("field") and cf.get("field") not in tgt_names:
            out.append(dict(cf))
    return {"fields": out}


__all__ = ["REPRO_FIELDS", "get_tool", "latest_tool_version",
           "resolve_tool_version", "is_computational", "assert_tool_usable",
           "repro_binding_of", "missing_repro_fields",
           "assert_repro_binding_complete", "validate_params",
           "assert_params_valid", "register_tool_version", "set_availability",
           "sync_spec_availability"]
