"""add_meeting_and_knowledge_source_columns

Revision ID: f3b7a91c4d2e
Revises: c92eba79e203
Create Date: 2026-11-28 06:10:00.000000

对应 13 文档的表结构补充：
- action_item 增加 due_at（行动项截止时间，契约 GET /v1/meetings/{id} 要求返回）
- knowledge_source 增加 authors、version、confidence（契约 GET /v1/sources 要求返回）
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'f3b7a91c4d2e'
down_revision = 'c92eba79e203'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('action_item', schema=None) as batch_op:
        batch_op.add_column(sa.Column('due_at', sa.DateTime(timezone=True),
                                      nullable=True))

    with op.batch_alter_table('knowledge_source', schema=None) as batch_op:
        batch_op.add_column(sa.Column('authors', sa.JSON(), nullable=False,
                                      server_default=sa.text("'[]'")))
        batch_op.add_column(sa.Column('version', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('confidence', sa.Numeric(10, 4),
                                      nullable=False, server_default=sa.text('1')))


def downgrade() -> None:
    with op.batch_alter_table('knowledge_source', schema=None) as batch_op:
        batch_op.drop_column('confidence')
        batch_op.drop_column('version')
        batch_op.drop_column('authors')

    with op.batch_alter_table('action_item', schema=None) as batch_op:
        batch_op.drop_column('due_at')
