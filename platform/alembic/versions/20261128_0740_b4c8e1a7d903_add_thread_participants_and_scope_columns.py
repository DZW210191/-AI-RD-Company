"""add_thread_participants_and_scope_columns

Revision ID: b4c8e1a7d903
Revises: f3b7a91c4d2e
Create Date: 2026-11-28 07:40:00.000000

对应 13 文档的表结构补充：
- thread 增加 participants、related_task_ids、last_activity_at
  （契约 POST /v1/threads 要求返回 participants；
   GET /v1/threads 要求返回 participants 与 last_activity_at）
- message.recipient_scope 由 text 改为 jsonb
  （契约 POST /v1/threads/{id}/messages 定义为数组，元素含 agent_id 或 org_id）
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'b4c8e1a7d903'
down_revision = 'f3b7a91c4d2e'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('thread', schema=None) as batch_op:
        batch_op.add_column(sa.Column('participants', sa.JSON(), nullable=False,
                                      server_default=sa.text("'[]'")))
        batch_op.add_column(sa.Column('related_task_ids', sa.JSON(), nullable=False,
                                      server_default=sa.text("'[]'")))
        batch_op.add_column(sa.Column('last_activity_at', sa.DateTime(timezone=True),
                                      nullable=True))

    with op.batch_alter_table('message', schema=None) as batch_op:
        batch_op.alter_column('recipient_scope', existing_type=sa.Text(),
                              type_=sa.JSON(), postgresql_using='recipient_scope::jsonb')


def downgrade() -> None:
    with op.batch_alter_table('message', schema=None) as batch_op:
        batch_op.alter_column('recipient_scope', existing_type=sa.JSON(),
                              type_=sa.Text(),
                              postgresql_using="recipient_scope::text")

    with op.batch_alter_table('thread', schema=None) as batch_op:
        batch_op.drop_column('last_activity_at')
        batch_op.drop_column('related_task_ids')
        batch_op.drop_column('participants')
