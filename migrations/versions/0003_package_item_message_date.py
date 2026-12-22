"""add message_date to package_items

Revision ID: 0003_package_item_message_date
Revises: 0002_resource_packages
Create Date: 2026-12-18
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_package_item_message_date"
down_revision: Union[str, None] = "0002_resource_packages"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "package_items", sa.Column("message_date", sa.DateTime(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("package_items", "message_date")
