"""alter_meeting_agenda_to_jsonb

Revision ID: e6a1b2c3d4e5
Revises: c7d2f5b81a46
Create Date: 2026-11-28 08:30:00.000000

对应 13 文档的表结构补充：
- meeting.agenda 由 text[] 改为 jsonb
  契约 POST /v1/meetings 定义 agenda 元素含 topic、related_task_ids，
  是对象数组而非字符串数组，须以 jsonb 承载。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'e6a1b2c3d4e5'
down_revision = 'c7d2f5b81a46'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('meeting', schema=None) as batch_op:
        batch_op.alter_column('agenda',
                              existing_type=sa.Text(),
                              type_=sa.JSON(),
                              postgresql_using='agenda::jsonb')


def downgrade() -> None:
    with op.batch_alter_table('meeting', schema=None) as batch_op:
        batch_op.alter_column('agenda',
                              existing_type=sa.JSON(),
                              type_=sa.Text(),
                              postgresql_using='agenda::text')
