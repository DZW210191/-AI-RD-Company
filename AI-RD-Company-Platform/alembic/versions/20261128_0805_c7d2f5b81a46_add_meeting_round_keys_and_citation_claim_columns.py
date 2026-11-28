"""add_meeting_round_keys_and_citation_claim_columns

Revision ID: c7d2f5b81a46
Revises: b4c8e1a7d903
Create Date: 2026-11-28 08:05:00.000000

对应 13 文档的表结构补充：
- meeting 增加 round_keys（轮次幂等键台账）
  契约 POST /v1/meetings/{id}/rounds 要求「同一键重复提交只记一轮」，
  需要按会议留存的幂等键台账来判定重复轮次。
- citation 增加 claim_id、statement
  契约 GET /v1/sources/{id} 要求 claims 含 claim_id、statement、locator。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'c7d2f5b81a46'
down_revision = 'b4c8e1a7d903'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('meeting', schema=None) as batch_op:
        batch_op.add_column(sa.Column('round_keys', sa.JSON(), nullable=False,
                                      server_default=sa.text("'[]'")))

    with op.batch_alter_table('citation', schema=None) as batch_op:
        batch_op.add_column(sa.Column('claim_id', sa.Text(), nullable=False,
                                      server_default=sa.text("''")))
        batch_op.add_column(sa.Column('statement', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('citation', schema=None) as batch_op:
        batch_op.drop_column('statement')
        batch_op.drop_column('claim_id')

    with op.batch_alter_table('meeting', schema=None) as batch_op:
        batch_op.drop_column('round_keys')
