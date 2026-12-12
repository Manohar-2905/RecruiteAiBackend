"""Policy and job conversation scopes; stable applicant interview plans."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = depends_on = None


def upgrade():
    for name in ("source_document_id", "source_job_id"):
        op.add_column("conversations", sa.Column(name, sa.String(36), nullable=True))
    op.add_column("jobs", sa.Column("rounds", sa.JSON(), nullable=False, server_default="[]"))
    op.add_column(
        "applications", sa.Column("rounds_snapshot", sa.JSON(), nullable=False, server_default="[]")
    )
    op.add_column("applications", sa.Column("round_index", sa.Integer(), nullable=False, server_default="0"))
    op.create_check_constraint(
        "one_conversation_source",
        "conversations",
        "num_nonnulls(source_import_id, source_document_id, source_job_id) <= 1",
    )


def downgrade():
    op.drop_constraint("one_conversation_source", "conversations")
    for name in ("source_document_id", "source_job_id"):
        op.drop_column("conversations", name)
    op.drop_column("jobs", "rounds")
    op.drop_column("applications", "rounds_snapshot")
    op.drop_column("applications", "round_index")
