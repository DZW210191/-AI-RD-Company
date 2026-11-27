# -*- coding: utf-8 -*-
"""由 contract_data.json 生成机器可读契约产物。

必须与 extract_from_docs.py 同一次构建产出：
  openapi/openapi.yaml   —— OpenAPI 3.1，全端点
  events/events.yaml     —— 事件目录
  errors/errors.yaml     —— 错误码目录
  generated/contracts.ts —— 客户端类型（TS）
  generated/contracts.py —— 服务端类型（Python dataclass）

字段类型映射表见 TYPE_MAP：中文类型 -> JSON Schema type。
"""
import io, os, re, sys, json, datetime
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "contract_data.json")
OUT_OPENAPI = os.path.join(HERE, "openapi", "openapi.yaml")
OUT_EVENTS = os.path.join(HERE, "events", "events.yaml")
OUT_ERRORS = os.path.join(HERE, "errors", "errors.yaml")
OUT_GEN = os.path.join(HERE, "generated")

# ---------- 中文类型 -> JSON Schema ----------
TYPE_MAP = [
    (r"^string", "string"),
    (r"^text", "string"),
    (r"^boolean", "boolean"),
    (r"^bool", "boolean"),
    (r"^integer", "integer"),
    (r"^int", "integer"),
    (r"^number", "number"),
    (r"^float", "number"),
    (r"^double", "number"),
    (r"^object", "object"),
    (r"^dict", "object"),
    (r"^array", "array"),
    (r"^list", "array"),
    (r"^字符串", "string"),
    (r"^文本", "string"),
    (r"^枚举", "string"),
    (r"^布尔", "boolean"),
    (r"^整数", "integer"),
    (r"^数字", "number"),
    (r"^浮点", "number"),
    (r"^对象", "object"),
    (r"^数组", "array"),
    (r"^列表", "array"),
    (r"^时间", "string"),
    (r"^日期", "string"),
    (r"^UUID", "string"),
    (r"^映射", "object"),
    (r"^引用", "string"),
    (r"^键值", "object"),
]


def schema_type(raw):
    t = (raw or "").strip()
    for pat, js in TYPE_MAP:
        if re.search(pat, t):
            if js == "array":
                return "array"
            if js == "object":
                return "object"
            return js
    return "string"


def array_item_type(raw):
    t = (raw or "").strip()
    m = re.match(r"^数组[（(]\s*([^）)]+)", t)
    if m:
        return schema_type(m.group(1))
    m = re.match(r"^数组\s*[<＜]\s*([^>＞]+)", t)
    if m:
        return schema_type(m.group(1))
    return "string"


def build_property(f):
    """把一行字段规格转成 JSON Schema property。"""
    raw = f["type"]
    st = schema_type(raw)
    p = {"type": st, "x-doc-type": raw}
    if st == "array":
        p["items"] = {"type": array_item_type(raw)}
    elif st == "object":
        p["additionalProperties"] = True
    c = (f.get("constraint") or "").strip()
    if c and c not in ("—", "-"):
        p["description"] = c
    # 枚举：约束里 "枚举: A、B、C" 或 "A、B 或 C" 这类取值列表
    m = re.search(r"枚举[:：]\s*([^；;，,。]+)", c)
    if m:
        p["enum"] = [x.strip().strip("`\"'") for x in re.split(r"[、/|]", m.group(1)) if x.strip()]
    else:
        m = re.search(r"^([A-Za-z_][A-Za-z0-9_]*(?:[、/][A-Za-z_][A-Za-z0-9_]*)*)"
                      r"(?:\s*或\s*[A-Za-z_][A-Za-z0-9_]*(?:[、/][A-Za-z_][A-Za-z0-9_]*)*)?$", c)
        if m and "、" in m.group(0):
            p["enum"] = [x.strip() for x in re.split(r"[、]| 或 ", m.group(0)) if x.strip()]
    # 约束中提取默认值
    m = re.search(r"默认(?:值)?[:：]\s*([^；;，,。]+)", c)
    if m:
        d = m.group(1).strip().strip("`\"'")
        if re.fullmatch(r"-?\d+", d):
            p["default"] = int(d)
        elif re.fullmatch(r"-?\d+\.\d+", d):
            p["default"] = float(d)
        elif d in ("true", "false"):
            p["default"] = d == "true"
        else:
            p["default"] = d
    return p


def body_schema(fields, required=True):
    """字段表 -> requestBody / response schema。"""
    props = {}
    required_list = []
    for f in fields:
        name = f["name"]
        if name in ("—", "-", ""):
            continue
        props[name] = build_property(f)
        if f["required"].strip() == "是":
            required_list.append(name)
    sch = {"type": "object", "properties": props}
    if required and required_list:
        sch["required"] = required_list
    return sch


def path_params(path):
    out = []
    for m in re.finditer(r"\{([^}]+)\}", path):
        out.append(m.group(1))
    return out


def camel(s):
    parts = re.split(r"[_\-\s]+", s)
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def main():
    with open(DATA, encoding="utf-8") as f:
        data = json.load(f)

    flat = []
    for g in data["groups"]:
        for e in g["endpoints"]:
            e["group"] = g["name"]
            flat.append(e)

    # ---------- OpenAPI ----------
    components = {"schemas": {}, "parameters": {}, "responses": {}}
    paths = {}

    for e in flat:
        op = {
            "operationId": re.sub(r"[^A-Za-z0-9]+", "_", e["path"].replace("{", "").replace("}", "")
                                  + "_" + e["method"].lower()).strip("_").replace("__", "_"),
            "summary": e["summary"],
            "tags": [e["group"]],
            "x-permission": e["permission"],
            "x-source": e["source"],
            "x-key-params": e["key_params"],
            "responses": {},
        }
        pps = path_params(e["path"])
        if pps:
            op["parameters"] = [
                {"name": p, "in": "path", "required": True,
                 "schema": {"type": "string"}, "description": "路径参数 %s" % p}
                for p in pps
            ]
        if e["request_fields"]:
            sch = body_schema(e["request_fields"])
            op["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": sch}},
            }
        resp = body_schema(e["response_fields"], required=False)
        op["responses"] = {
            "200": {
                "description": "成功",
                "content": {"application/json": {"schema": resp}},
            },
            "4XX": {"description": "业务错误，错误码见 errors.yaml",
                    "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string"},
                            "message": {"type": "string"},
                            "details": {"type": "object", "additionalProperties": True},
                        },
                        "required": ["code", "message"],
                    }}},
                    },
        }
        paths.setdefault(e["path"], {})[e["method"].lower()] = op

    # 通用组件
    components["responses"]["Error"] = {
        "description": "统一错误响应",
        "content": {"application/json": {"schema": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {"type": "object", "additionalProperties": True},
            },
            "required": ["code", "message"],
        }}},
    }

    openapi = {
        "openapi": "3.1.0",
        "info": {
            "title": "AI-RD-Company Platform API",
            "version": "1.0.0",
            "description": "由 AI-RD-Company-Development-Kit/06-api-and-event-contract.docx 自动生成，勿手工编辑。",
        },
        "servers": [{"url": "/api"}],
        "tags": [{"name": g["name"]} for g in data["groups"]],
        "paths": paths,
        "components": components,
    }

    # ---------- events ----------
    events_yaml = {
        "version": 1,
        "source": data["source"],
        "count": len(data["events"]),
        "events": [
            {"type": ev["type"], "trigger": ev["trigger"], "payload": ev["payload"]}
            for ev in data["events"]
        ],
    }

    # ---------- errors ----------
    errors_yaml = {
        "version": 1,
        "source": data["source"],
        "count": len(data["errors"]),
        "errors": data["errors"],
    }

    # ---------- 生成客户端类型 ----------
    for d in (os.path.dirname(OUT_OPENAPI), os.path.dirname(OUT_EVENTS),
              os.path.dirname(OUT_ERRORS), OUT_GEN):
        os.makedirs(d, exist_ok=True)

    def dump(obj, path):
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(obj, f, allow_unicode=True, sort_keys=False, default_flow_style=False)

    dump(openapi, OUT_OPENAPI)
    dump(events_yaml, OUT_EVENTS)
    dump(errors_yaml, OUT_ERRORS)

    # TS 客户端
    ts = ["// 由 build_contracts.py 自动生成，勿手工编辑。",
          "// 来源: AI-RD-Company-Development-Kit/06-api-and-event-contract.docx",
          "",
          "export interface ApiError {",
          "  code: string;",
          "  message: string;",
          "  details?: Record<string, unknown>;",
          "}",
          "",
          "export interface EventEnvelope {",
          "  type: string;",
          "  occurred_at: string;",
          "  actor_id: string;",
          "  project_id?: string;",
          "  payload: Record<string, unknown>;",
          "}",
          "",
          "export interface ErrorCode {",
          "  code: string;",
          "  http: number;",
          "  meaning: string;",
          "  retryable: string;",
          "  ui_action: string;",
          "}",
          ""]
    ts.append("export type EventType =\n" + "\n".join(
        "  | '%s'" % e["type"] for e in data["events"]))
    ts.append(";")
    ts.append("")
    ts.append("export const ERROR_CODES: ErrorCode[] = %s;" % json.dumps(
        data["errors"], ensure_ascii=False, indent=2))
    ts.append("")
    ts.append("export interface EndpointMeta {")
    ts.append("  method: string;")
    ts.append("  path: string;")
    ts.append("  group: string;")
    ts.append("  summary: string;")
    ts.append("  permission: string;")
    ts.append("}")
    ts.append("")
    ts.append("export const ENDPOINTS: EndpointMeta[] = %s;" % json.dumps(
        [{"method": e["method"], "path": e["path"], "group": e["group"],
          "summary": e["summary"], "permission": e["permission"]} for e in flat],
        ensure_ascii=False, indent=2))
    with open(os.path.join(OUT_GEN, "contracts.ts"), "w", encoding="utf-8") as f:
        f.write("\n".join(ts) + "\n")

    # Python 服务端类型
    py = ['"""由 build_contracts.py 自动生成，勿手工编辑。"""',
          "from __future__ import annotations",
          "",
          "from dataclasses import dataclass",
          "from typing import Any, Literal, TypedDict",
          "",
          "",
          "class ErrorCode(TypedDict):",
          "    code: str",
          "    http: int",
          "    meaning: str",
          "    retryable: str",
          "    ui_action: str",
          "",
          "",
          "ERROR_CODES: list[ErrorCode] = %s" % json.dumps(data["errors"], ensure_ascii=False, indent=4),
          "",
          "",
          "@dataclass(frozen=True)",
          "class EventSpec:",
          "    type: str",
          "    trigger: str",
          "    payload: tuple[str, ...]",
          "",
          "",
          "EVENT_SPECS: list[EventSpec] = ["]
    for ev in data["events"]:
        py.append("    EventSpec(type=%s, trigger=%s, payload=%s)," % (
            json.dumps(ev["type"], ensure_ascii=False),
            json.dumps(ev["trigger"], ensure_ascii=False),
            json.dumps(tuple(ev["payload"]), ensure_ascii=False)))
    py.append("]")
    py.append("")
    py.append("")
    py.append("@dataclass(frozen=True)")
    py.append("class EndpointSpec:")
    py.append("    method: str")
    py.append("    path: str")
    py.append("    group: str")
    py.append("    summary: str")
    py.append("    permission: str")
    py.append("")
    py.append("")
    py.append("ENDPOINT_SPECS: list[EndpointSpec] = [")
    for e in flat:
        py.append("    EndpointSpec(method=%s, path=%s, group=%s, summary=%s, permission=%s)," % (
            json.dumps(e["method"], ensure_ascii=False),
            json.dumps(e["path"], ensure_ascii=False),
            json.dumps(e["group"], ensure_ascii=False),
            json.dumps(e["summary"], ensure_ascii=False),
            json.dumps(e["permission"], ensure_ascii=False)))
    py.append("]")
    with open(os.path.join(OUT_GEN, "contracts.py"), "w", encoding="utf-8") as f:
        f.write("\n".join(py) + "\n")

    print("openapi paths %d  operations %d" % (len(paths), len(flat)))
    print("events %d  errors %d" % (len(data["events"]), len(data["errors"])))
    print("写出", OUT_OPENAPI)
    print("写出", OUT_EVENTS)
    print("写出", OUT_ERRORS)
    print("写出", os.path.join(OUT_GEN, "contracts.ts"))
    print("写出", os.path.join(OUT_GEN, "contracts.py"))


if __name__ == "__main__":
    main()
