# -*- coding: utf-8 -*-
"""由 13 文档的 _db_schema.py 生成 SQLAlchemy 模型。

权威来源：AI-RD-Company-Development-Kit/_src/_db_schema.py（51 表 / 473 字段）。
破坏性变更先改 13 文档，再重跑本脚本。
"""
import io, os, re, sys, importlib.util
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

PLATFORM = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.dirname(PLATFORM)
SRC = os.path.join(KIT, "AI-RD-Company-Development-Kit", "_src", "_db_schema.py")
OUT = os.path.join(PLATFORM, "packages", "db", "models.py")

spec = importlib.util.spec_from_file_location("_db_schema", SRC)
DB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(DB)

# 类型映射：13 的类型 -> (Python 类型, SQLAlchemy 类型)
TYPE_MAP = {
    "text": ("str", "Text"),
    "timestamptz": ("datetime", "DateTime(timezone=True)"),
    "integer": ("int", "Integer"),
    "bigint": ("int", "BigInteger"),
    "boolean": ("bool", "Boolean"),
    "jsonb": ("dict", "JSON"),
    "text[]": ("list", "JSON"),
    "numeric(18,6)": ("float", "Numeric(18, 6)"),
    "numeric(10,4)": ("float", "Numeric(10, 4)"),
}


def py_name(table, field):
    return "%s_%s" % (table, field)


def is_pk(constraint):
    return "PK" in constraint


def fk_ref(constraint):
    """从 'FK → organization.org_id' 提取目标表名。"""
    m = re.search(r"FK\s*[→-]+\s*([a-z_]+)\.", constraint)
    return m.group(1) if m else None


def gen():
    tabs = [t for g, ts in DB.TABLES for t in ts]
    lines = []
    lines.append('# -*- coding: utf-8 -*-')
    lines.append('"""SQLAlchemy 模型 —— 由 13 文档 _db_schema.py 自动生成，勿手工编辑。')
    lines.append('')
    lines.append('来源: AI-RD-Company-Development-Kit/13-data-model-and-deployment-spec.docx')
    lines.append('重跑: python packages/db/generate_models.py')
    lines.append('"""')
    lines.append('from __future__ import annotations')
    lines.append('')
    lines.append('import datetime')
    lines.append('from typing import Any')
    lines.append('')
    lines.append('from sqlalchemy import (')
    lines.append('    BigInteger, Boolean, Column, DateTime, ForeignKey, Index, Integer,')
    lines.append('    JSON, Numeric, Text, UniqueConstraint,')
    lines.append(')')
    lines.append('from sqlalchemy.orm import DeclarativeBase, relationship')
    lines.append('')
    lines.append('')
    lines.append('def _now_utc():')
    lines.append('    import datetime')
    lines.append('')
    lines.append('    return datetime.datetime.now(tz=datetime.timezone.utc)')
    lines.append('')
    lines.append('')
    lines.append('class Base(DeclarativeBase):')
    lines.append('    """所有模型的基类。"""')
    lines.append('')
    lines.append('')

    for t in tabs:
        table, cname, fields, idxnotes = t
        cls = "".join(p[:1].upper() + p[1:] for p in table.split("_"))
        lines.append('class %s(Base):' % cls)
        lines.append('    """%s —— 表 %s。"""' % (cname, table))
        lines.append('    __tablename__ = "%s"' % table)
        lines.append('')

        # 字段
        for fname, ftype, nullable, constraint, desc in fields:
            pytype, satype = TYPE_MAP[ftype]
            args = [satype]
            fk = fk_ref(constraint)
            if fk:
                args.append('ForeignKey("%s.%s")' % (fk, pk_col_of(tabs, fk)))
            kw = []
            if is_pk(constraint):
                kw.append("primary_key=True")
            if nullable == "是":
                kw.append("nullable=True")
            else:
                kw.append("nullable=False")
            default = parse_default(constraint, ftype)
            if default is not None:
                if default == "_now_utc":
                    kw.append("default=_now_utc")
                elif callable(default):
                    kw.append("default=%s" % default.__name__)
                else:
                    kw.append("default=%r" % (default,))
            lines.append('    %s = Column(%s)' % (
                fname, ", ".join(args + kw)))
            lines.append('    """%s | %s | %s"""' % (fname, ftype, desc))
        lines.append('')

        # 索引与唯一约束
        notes = idxnotes if isinstance(idxnotes, list) else []
        uniq = []
        idxs = []
        for note in notes:
            for m in re.finditer(r"唯一约束\s+(\w+)\s*\(([^)]*)\)", note):
                cols = [c.strip() for c in m.group(2).split(",")]
                uniq.append((m.group(1), cols))
            for m in re.finditer(r"索引\s+(\w+)\s*\(([^)]*)\)", note):
                cols = [c.strip() for c in m.group(2).split(",")]
                idxs.append((m.group(1), cols))
        if uniq:
            lines.append('    __table_args__ = (')
            for name, cols in uniq:
                lines.append('        UniqueConstraint(%s, name="%s"),' % (
                    ", ".join('"%s"' % c for c in cols), name))
            for name, cols in idxs:
                lines.append('        Index("%s", %s),' % (
                    name, ", ".join('"%s"' % c for c in cols)))
            lines.append('    )')
            lines.append('')
        else:
            if idxs:
                lines.append('    __table_args__ = (')
                for name, cols in idxs:
                    lines.append('        Index("%s", %s),' % (
                        name, ", ".join('"%s"' % c for c in cols)))
                lines.append('    )')
                lines.append('')

    # 关系
    lines.append('')
    taken: dict[str, set[str]] = {}
    for t in tabs:
        table = t[0]
        cls = "".join(p[:1].upper() + p[1:] for p in table.split("_"))
        cls_taken = taken.setdefault(cls, set())
        for fname, ftype, nullable, constraint, desc in t[2]:
            fk = fk_ref(constraint)
            if not fk:
                continue
            tcls = "".join(p[:1].upper() + p[1:] for p in fk.split("_"))
            rel_name = singular(fk)
            if hasattr_name(cls, rel_name, t) or rel_name in cls_taken:
                rel_name = rel_name + "_" + fname
            cls_taken.add(rel_name)
            lines.append('%s.%s = relationship("%s", foreign_keys=[%s.%s], lazy="select")' % (
                cls, rel_name, tcls, cls, fname))

    return "\n".join(lines) + "\n"


def singular(table):
    if table.endswith("ies"):
        return table[:-3] + "y"
    if table.endswith("sses") or table.endswith("shes") or table.endswith("ches"):
        return table[:-2]
    if table.endswith("s"):
        return table[:-1]
    return table


def hasattr_name(cls, rel_name, tab):
    """避免关系名与同表字段重名。"""
    for f in tab[2]:
        if f[0] == rel_name:
            return True
    return False


def pk_col_of(tabs, table):
    for t in tabs:
        if t[0] == table:
            for fname, ftype, nullable, constraint, desc in t[2]:
                if is_pk(constraint):
                    return fname
    return "id"


def _now_utc():
    import datetime

    return datetime.datetime.now(tz=datetime.timezone.utc)


def parse_default(constraint, ftype):
    """从约束文字提取默认值：'默认 active' / '默认 org_1' / '默认 false' / '初始为 1'。

    JSON 与 text[] 列的默认值必须是结构化的空值，不能是中文占位串；
    numeric 列的默认值必须是数值，不能是字符串。
    """
    m = re.search(r"默认\s*([^\s，,；;、]+)", constraint)
    if not m:
        m = re.search(r"初始为\s*(\d+)", constraint)
        if m:
            return int(m.group(1))
        return None
    raw = m.group(1).strip()
    if ftype == "boolean":
        if raw in ("true", "false"):
            return raw == "true"
        return None
    if ftype in ("integer", "bigint"):
        return int(raw) if re.fullmatch(r"-?\d+", raw) else None
    if ftype.startswith("numeric"):
        return float(raw) if re.fullmatch(r"-?\d+(\.\d+)?", raw) else None
    if ftype == "jsonb":
        if raw in ("空对象", "{}"):
            return dict
        if raw in ("空数组", "[]"):
            return list
        return None
    if ftype == "text[]":
        return list if raw in ("空数组", "[]") else None
    if ftype == "timestamptz":
        if raw == "now":
            return "_now_utc"
        return None
    if raw in ("true", "false"):
        return None
    if raw == "空串":
        return ""
    return raw


if __name__ == "__main__":
    src = gen()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(src)
    tabs = [t for g, ts in DB.TABLES for t in ts]
    print("tables %d  fields %d" % (len(tabs), sum(len(t[2]) for t in tabs)))
    print("写出", OUT)
