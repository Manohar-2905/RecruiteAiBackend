"""Cloudinary cloud storage and image support for documents."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = depends_on = None


def upgrade():
    op.alter_column("documents", "content", existing_type=sa.LargeBinary(), nullable=True)
    op.add_column("documents", sa.Column("file_type", sa.String(20), nullable=False, server_default="pdf"))
    op.add_column(
        "documents",
        sa.Column("mime_type", sa.String(100), nullable=False, server_default="application/pdf"),
    )
    op.add_column("documents", sa.Column("storage_url", sa.String(500), nullable=True))
    op.add_column("documents", sa.Column("cloudinary_public_id", sa.String(300), nullable=True))
    op.add_column("documents", sa.Column("cloudinary_resource_type", sa.String(20), nullable=True))


def downgrade():
    op.drop_column("documents", "cloudinary_resource_type")
    op.drop_column("documents", "cloudinary_public_id")
    op.drop_column("documents", "storage_url")
    op.drop_column("documents", "mime_type")
    op.drop_column("documents", "file_type")
    op.alter_column("documents", "content", existing_type=sa.LargeBinary(), nullable=False)
