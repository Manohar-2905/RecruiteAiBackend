"""Persist extraction provenance and review notices."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = depends_on = None


def upgrade():
    op.add_column("documents", sa.Column("ingestion", sa.JSON(), nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("documents", "ingestion")
