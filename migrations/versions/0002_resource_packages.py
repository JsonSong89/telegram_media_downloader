"""resource package index tables

Revision ID: 0002_resource_packages
Revises: 0001_initial
Create Date: 2026-12-18
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_resource_packages"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _table_kwargs() -> dict:
    bind = op.get_bind()
    if bind is not None and bind.dialect.name == "mysql":
        return {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}
    return {}


def upgrade() -> None:
    kwargs = _table_kwargs()
    op.create_table(
        "packages",
        sa.Column("id", _PK, autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("anchor_message_id", sa.BigInteger(), nullable=False),
        sa.Column("package_type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("total_items", sa.Integer(), nullable=False),
        sa.Column("total_size", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "chat_id", "anchor_message_id", name="uq_packages_chat_anchor"
        ),
        **kwargs,
    )
    op.create_index("ix_packages_chat_id", "packages", ["chat_id"])
    op.create_index("ix_packages_status", "packages", ["status"])
    op.create_index("ix_packages_chat_status", "packages", ["chat_id", "status"])

    op.create_table(
        "package_items",
        sa.Column("id", _PK, autoincrement=True, nullable=False),
        sa.Column("package_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", sa.BigInteger(), nullable=False),
        sa.Column("file_unique_id", sa.String(length=128), nullable=True),
        sa.Column("file_name", sa.String(length=512), nullable=True),
        sa.Column("media_type", sa.String(length=32), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("downloaded", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "package_id", "message_id", name="uq_package_items_package_msg"
        ),
        **kwargs,
    )
    op.create_index("ix_package_items_package_id", "package_items", ["package_id"])
    op.create_index(
        "ix_package_items_unique_id", "package_items", ["file_unique_id"]
    )

    op.create_table(
        "scan_state",
        sa.Column("id", _PK, autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("last_scanned_message_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chat_id"),
        **kwargs,
    )
    op.create_index("ix_scan_state_status", "scan_state", ["status"])

    op.create_table(
        "keyword_rules",
        sa.Column("id", _PK, autoincrement=True, nullable=False),
        sa.Column("group_name", sa.String(length=128), nullable=False),
        sa.Column("required_keywords", sa.JSON(), nullable=True),
        sa.Column("include_keywords", sa.JSON(), nullable=True),
        sa.Column("exclude_keywords", sa.JSON(), nullable=True),
        sa.Column("enabled", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        **kwargs,
    )


def downgrade() -> None:
    op.drop_table("keyword_rules")
    op.drop_index("ix_scan_state_status", table_name="scan_state")
    op.drop_table("scan_state")
    op.drop_index("ix_package_items_unique_id", table_name="package_items")
    op.drop_index("ix_package_items_package_id", table_name="package_items")
    op.drop_table("package_items")
    op.drop_index("ix_packages_chat_status", table_name="packages")
    op.drop_index("ix_packages_status", table_name="packages")
    op.drop_index("ix_packages_chat_id", table_name="packages")
    op.drop_table("packages")
