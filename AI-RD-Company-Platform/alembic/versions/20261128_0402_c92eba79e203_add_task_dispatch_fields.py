"""add_task_dispatch_fields

Revision ID: c92eba79e203
Revises: 47c5661d08f2
Create Date: 2026-11-28 04:02:45.990187
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = 'c92eba79e203'
down_revision = '47c5661d08f2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('task', schema=None) as batch_op:
        batch_op.add_column(sa.Column('review_only', sa.Boolean(),
                                      nullable=False, server_default=sa.text('0')))
        batch_op.add_column(sa.Column('producer_agent_id', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('prefer_role', sa.Text(), nullable=True))
        batch_op.create_index('idx_task_review', ['review_only', 'project_id'], unique=False)
        batch_op.create_foreign_key('fk_task_producer_agent', 'agent',
                                    ['producer_agent_id'], ['agent_id'])


def downgrade() -> None:
    with op.batch_alter_table('task', schema=None) as batch_op:
        batch_op.drop_constraint('fk_task_producer_agent', type_='foreignkey')
        batch_op.drop_index('idx_task_review')
        batch_op.drop_column('prefer_role')
        batch_op.drop_column('producer_agent_id')
        batch_op.drop_column('review_only')
