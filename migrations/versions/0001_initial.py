"""initial unified mysql schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-18
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_kwargs() -> dict:
    bind = op.get_bind()
    if bind is not None and bind.dialect.name == "mysql":
        return {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}
    return {}


def upgrade() -> None:
    kwargs = _table_kwargs()
    op.create_table(
        "tasks",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("task_key", sa.String(length=64), nullable=True),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("total_count", sa.Integer(), nullable=False),
        sa.Column("success_count", sa.Integer(), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("skipped_count", sa.Integer(), nullable=False),
        sa.Column("progress_message_id", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_key"),
        **kwargs,
    )
    op.create_index("ix_tasks_chat_id", "tasks", ["chat_id"])
    op.create_index("ix_tasks_status", "tasks", ["status"])
    op.create_index("ix_tasks_status_created", "tasks", ["status", "created_at"])
    op.create_index("ix_tasks_chat_created", "tasks", ["chat_id", "created_at"])

    op.create_table(
        "download_history",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("file_unique_id", sa.String(length=128), nullable=True),
        sa.Column("file_name", sa.String(length=512), nullable=True),
        sa.Column("media_type", sa.String(length=32), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("task_id", sa.String(length=64), nullable=True),
        sa.Column("local_path", sa.String(length=1024), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "chat_id", "message_id", name="uq_download_history_chat_msg"
        ),
        **kwargs,
    )
    op.create_index("ix_download_history_status", "download_history", ["status"])
    op.create_index("ix_download_history_task_id", "download_history", ["task_id"])
    op.create_index(
        "ix_download_history_file_unique_id",
        "download_history",
        ["file_unique_id"],
    )
    op.create_index(
        "ix_download_history_chat_created",
        "download_history",
        ["chat_id", "created_at"],
    )
    op.create_index(
        "ix_download_history_status_created",
        "download_history",
        ["status", "created_at"],
    )

    op.create_table(
        "media_fingerprints",
        sa.Column(
            "id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("file_unique_id", sa.String(length=128), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("chat_id", sa.BigInteger(), nullable=True),
        sa.Column("message_id", sa.BigInteger(), nullable=True),
        sa.Column("file_name", sa.String(length=512), nullable=True),
        sa.Column("local_path", sa.String(length=1024), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "file_unique_id", name="uq_media_fingerprints_unique_id"
        ),
        **kwargs,
    )
    op.create_index(
        "ix_media_fingerprints_sha256", "media_fingerprints", ["sha256"]
    )
    op.create_index(
        "ix_media_fingerprints_chat_msg",
        "media_fingerprints",
        ["chat_id", "message_id"],
    )

    op.create_table(
        "chat_progress",
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("last_read_message_id", sa.BigInteger(), nullable=False),
        sa.Column("ids_to_retry", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("chat_id"),
        **kwargs,
    )


def downgrade() -> None:
    op.drop_table("chat_progress")
    op.drop_index("ix_media_fingerprints_chat_msg", table_name="media_fingerprints")
    op.drop_index("ix_media_fingerprints_sha256", table_name="media_fingerprints")
    op.drop_table("media_fingerprints")
    op.drop_index(
        "ix_download_history_status_created", table_name="download_history"
    )
    op.drop_index(
        "ix_download_history_chat_created", table_name="download_history"
    )
    op.drop_index(
        "ix_download_history_file_unique_id", table_name="download_history"
    )
    op.drop_index("ix_download_history_task_id", table_name="download_history")
    op.drop_index("ix_download_history_status", table_name="download_history")
    op.drop_table("download_history")
    op.drop_index("ix_tasks_chat_created", table_name="tasks")
    op.drop_index("ix_tasks_status_created", table_name="tasks")
    op.drop_index("ix_tasks_status", table_name="tasks")
    op.drop_index("ix_tasks_chat_id", table_name="tasks")
    op.drop_table("tasks")
