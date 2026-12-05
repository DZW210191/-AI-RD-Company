# -*- coding: utf-8 -*-
"""数据模型门禁：模型必须与 13 文档的 51 表 / 483 字段一致。

13 文档的 schema 数据由 _db_schema.py 提供；models.py 由 generate_models.py 生成。
本测试防止模型与文档脱节。
"""
from __future__ import annotations

import importlib.util
import io
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT = os.path.dirname(ROOT)
SCHEMA_PATH = os.path.join(KIT, "AI-RD-Company-Development-Kit", "_src", "_db_schema.py")
sys.path.insert(0, ROOT)

from packages.db.models import Base  # noqa: E402


@pytest.fixture(scope="module")
def schema():
    spec = importlib.util.spec_from_file_location("_db_schema", SCHEMA_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def tables(schema):
    return [t for g, ts in schema.TABLES for t in ts]


def test_table_and_field_counts(tables):
    assert len(tables) == 51
    assert sum(len(t[2]) for t in tables) == 483


def test_model_tables_match_doc(tables):
    doc_tables = {t[0] for t in tables}
    model_tables = set(Base.metadata.tables)
    assert model_tables == doc_tables, \
        "差异: 仅文档有 %s / 仅模型有 %s" % (
            sorted(doc_tables - model_tables), sorted(model_tables - doc_tables))


def test_model_fields_match_doc(tables):
    for name, cname, fields, _idx in tables:
        model = Base.metadata.tables[name]
        doc_cols = [f[0] for f in fields]
        model_cols = [c.name for c in model.columns]
        assert model_cols == doc_cols, "%s 字段不一致: 文档 %s / 模型 %s" % (
            name, doc_cols, model_cols)


def test_primary_keys_match_doc(tables):
    for name, _cname, fields, _idx in tables:
        model = Base.metadata.tables[name]
        doc_pk = [f[0] for f in fields if "PK" in f[3]]
        model_pk = [c.name for c in model.primary_key.columns]
        assert model_pk == doc_pk, "%s 主键不一致" % name


def test_foreign_keys_reference_existing_tables(tables):
    names = {t[0] for t in tables}
    for name, _c, fields, _i in tables:
        for fname, _ft, _n, constraint, _d in fields:
            if "FK" not in constraint:
                continue
            # 约束写作 'FK → organization.org_id' 或 'FK → agent.agent_id 自引用'
            ref = constraint.split("→")[1].strip().split()[0]
            ref_table = ref.rsplit(".", 1)[0]
            assert ref_table in names, "%s.%s 指向不存在的表 %s" % (name, fname, ref_table)


def test_nullability_matches_doc(tables):
    for name, _c, fields, _i in tables:
        model = Base.metadata.tables[name]
        for fname, _ft, nullable, _constraint, _d in fields:
            col = model.columns[fname]
            expected = nullable == "是"
            assert col.nullable == expected, "%s.%s 可空性不一致" % (name, fname)


def test_seeded_discipline_activation():
    """十学科全部激活（工具包已补齐），缺口说明在未激活时必填、已激活时清空。"""
    from packages.db.seed import DISCIPLINES

    assert len(DISCIPLINES) == 10
    available = [d for d in DISCIPLINES if d[4] == "available"]
    assert [d[0] for d in available] == ["DS-%02d" % i for i in range(1, 11)]
    for code, _name, _inst, _order, status, gap, _tools in DISCIPLINES:
        if status != "available":
            assert gap, "%s 未激活但缺 gap_reason" % code
        else:
            assert not gap, "%s 已激活不应残留缺口说明" % code


def test_seed_updates_existing_discipline_rows():
    """存量库的学科行必须被种子对齐。

    种子只插入不存在的行的话，规格改了存量库就够不到 —— 工具表
    上已经踩过一次，学科表不能再踩一遍。这里直接验「跑一次种子，
    存量行的状态与缺口说明会跟着走」。
    """
    from packages.db.models import Discipline
    from packages.db.seed import DISCIPLINES, seed
    from packages.db.session import session_scope

    with session_scope() as session:
        row = session.get(Discipline, "DS-07")
        assert row is not None, "学科行未播种"
        # 故意写旧状态，再跑种子，看它是否被纠正回来。
        row.status = "pending"
        row.gap_reason = "求解器未锁定"
        session.flush()

        seed(session)

        session.expire_all()
        fixed = session.get(Discipline, "DS-07")
        expected = [d for d in DISCIPLINES if d[0] == "DS-07"][0]
        assert fixed.status == expected[4]
        assert fixed.gap_reason == expected[5]
        assert fixed.primary_tools == list(expected[6])


def test_tool_registry_two_layers():
    """工具登记册两层：7 平台基础设施 + 13 学科研究工具。"""
    from packages.db.seed import DISCIPLINE_TOOLS, PLATFORM_TOOLS

    assert len(PLATFORM_TOOLS) == 7
    assert len(DISCIPLINE_TOOLS) == 13
    # PLATFORM_TOOLS: (tool_id, name, layer, discipline_code, owner, availability, gap)
    assert all(t[2] == "platform" and t[3] is None for t in PLATFORM_TOOLS)
    # DISCIPLINE_TOOLS: (tool_id, name, discipline_code, owner, availability, gap)
    assert all(t[2] and t[2].startswith("DS-") for t in DISCIPLINE_TOOLS)
    ids = {t[0] for t in PLATFORM_TOOLS} | {t[0] for t in DISCIPLINE_TOOLS}
    assert len(ids) == 20


def test_actor_id_prefixes():
    """主体标识带类型前缀 user: / agent: / service: / auditor:。"""
    from packages.db.seed import AGENTS

    allowed = {"user:", "agent:", "service:", "auditor:"}
    for aid, _name, atype, *_rest in AGENTS:
        assert aid.startswith(tuple(allowed)), aid
        assert aid.split(":", 1)[0] == atype, aid
