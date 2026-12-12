"""Bind file conversations to an immutable import source."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = depends_on = None


def upgrade():
    op.add_column("conversations", sa.Column("source_import_id", sa.String(36), nullable=True))
    op.create_foreign_key(
        "conversation_import_source", "conversations", "csv_imports", ["source_import_id"], ["id"]
    )


def downgrade():
    op.drop_constraint("conversation_import_source", "conversations", type_="foreignkey")
    op.drop_column("conversations", "source_import_id")
