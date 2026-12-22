"""add retry scheduling fields to tasks

Revision ID: 0004_task_retry_schedule
Revises: 0003_package_item_message_date
Create Date: 2026-12-22
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_task_retry_schedule"
down_revision: Union[str, None] = "0003_package_item_message_date"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column(
            "retry_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "tasks", sa.Column("next_retry_at", sa.DateTime(), nullable=True)
    )
    op.add_column(
        "tasks", sa.Column("error_type", sa.String(length=32), nullable=True)
    )
    op.create_index(
        "ix_tasks_status_next_retry",
        "tasks",
        ["status", "next_retry_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_tasks_status_next_retry", table_name="tasks")
    op.drop_column("tasks", "error_type")
    op.drop_column("tasks", "next_retry_at")
    op.drop_column("tasks", "retry_count")
