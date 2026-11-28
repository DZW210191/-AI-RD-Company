# -*- coding: utf-8 -*-
"""给 _doc06.py 的端点表加「来源」列，并把附录生成代码插入脚本末尾。"""
import io, os, re, sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_doc06.py')
s = open(SRC, encoding='utf-8').read()

# 02 文档中已出现的端点
EXISTING = {
    "POST /v1/projects/{id}/directions",
    "POST /v1/tasks/{id}/transitions",
    "POST /v1/tasks/{id}/reviews",
    "GET /v1/projects/{id}/snapshot",
    "GET /v1/projects/{id}/events",
    "GET /v1/agents/{id}/timeline",
    "POST /v1/releases/{id}/signoff",
    "GET /v1/artifacts/{id}/download",
}


def fix_row(m):
    path = m.group(1)
    src = "02 已有" if path in EXISTING else "本文件新增"
    return m.group(0)[:-2] + ', "%s"],' % src


n_before = len(re.findall(r'\["(?:GET|POST|PATCH|PUT|DELETE) /v1/', s))
s = re.sub(r'\["((?:GET|POST|PATCH|PUT|DELETE) /v1/[^"]*)",[^\n]*\],', fix_row, s)
n_after = len(re.findall(r'"(?:02 已有|本文件新增)"\]', s))
print('rows patched:', n_before, '->', n_after)

# 表头加来源列
s = s.replace('["方法与路径", "用途", "关键参数", "权限"],',
              '["方法与路径", "用途", "关键参数", "权限", "来源"],')
# 列宽调整
s = s.replace('[6, 4, 5, 2])', '[5, 3.2, 4, 1.4, 2.4])')

# 文案
s = s.replace(
    "b.p(\"共 77 个端点，按资源分组。表中标注了 02 已有端点与本文件新增端点。\")",
    "b.p(\"共 77 个端点，按资源分组。来源列标注该端点在 02 已有端点清单中出现过，还是由本文件首次定义；"
    "来源列只说明设计归属，不影响实现义务，全部 77 个端点均须实现。\")"
)

APPENDIX = '''
# ============================================================
# 端点契约附录 —— 逐端点的请求与响应字段表
# ============================================================
import _api_schemas as _api

b.h1("端点契约附录")
b.p("本章为端点目录中全部 77 个端点逐个给出请求字段与响应字段，是生成 openapi.yaml 的直接依据。"
    "字段表与端点目录一一对应，路径、方法、权限完全一致；本表未出现的字段视为不存在，"
    "实现不得自行扩展字段，也不得删减已登记字段。")
b.note(_api.ENV + "。所有响应均包在该信封内，表中所列字段位于 data 之下。")

b.h2("通用字段约定")
b.table(
    ["约定项", "位置", "类型", "必填", "说明"],
    [
        ["Idempotency-Key", "请求头", "string", "写操作强烈建议", "不超过 128 字符，作用域与规则见「幂等键」节"],
        ["expected_revision", "请求体或查询参数", "integer", "状态迁移类必填", "资源当前 revision，不匹配返回 409 REVISION_CONFLICT"],
        ["cursor", "查询参数", "string", "否", "不透明分页游标，取自上次响应 meta.next_cursor"],
        ["limit", "查询参数", "integer", "否", "单页条数，默认 50，上限 200"],
        ["schema_version", "响应 meta", "integer", "是", "响应结构版本，当前为 1"],
        ["correlation_id", "响应 meta", "string", "是", "链路追踪标识，错误时一并回显"],
        ["next_cursor", "响应 meta", "string 或 null", "是", "还有下一页时给出游标，无更多时为 null"],
        ["server_time", "响应 meta", "string", "是", "服务端 ISO 8601 时间戳"],
    ],
    [3, 2.4, 1.6, 2.4, 6.6])
b.li([
    "请求体字段一律使用 snake_case；布尔值用 true 与 false，缺省字段不出现在请求体中。",
    "时间字段一律 ISO 8601 带时区偏移，存储统一为 UTC。",
    "标识符字段以类型前缀加短标识构成，如 p_、t_、run_、mem_、evt_，不可解析其内部结构。",
    "所有枚举字段的取值集合在 06 其他章节或对应文档中定义，此处只给出取值域。",
])

for _grp, _items in _api.GROUPS:
    b.h2(_grp)
    for _it in _items:
        b.h3(_it["path"])
        if _it.get("note"):
            b.note(_it["note"])
        _req = _it.get("req")
        if _req:
            b.p("请求字段：")
            b.table(
                ["字段", "类型", "必填", "约束"],
                [[f, t, r, c] for (f, t, r, c) in _req],
                [4, 2.6, 1.4, 8])
        else:
            b.p("请求字段：无请求体；仅接受通用约定中的请求头与查询参数。")
        b.p("响应字段（位于 data 之下）：")
        b.table(
            ["字段", "类型", "必填", "约束"],
            [[f, t, r, c] for (f, t, r, c) in _it["resp"]],
            [4, 2.6, 1.4, 8])

b.h1("附录覆盖核对")
b.p("本章覆盖端点目录全部 77 个端点，请求字段表与响应字段表各 77 张。"
    "新增或修改端点时，端点目录与本章必须同时修改，CI 中的契约测试同时校验两处一致。")
'''

marker = '\nb.save("06-api-and-event-contract.docx")'
assert marker in s
s = s.replace(marker, APPENDIX + marker)

open(SRC, 'w', encoding='utf-8').write(s)
print('patched _doc06.py, len=', len(s))
