"""Extend proposals for candidate update and delete actions."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = depends_on = None


def upgrade():
    op.alter_column("proposals", "application_id", existing_type=sa.String(36), nullable=True)
    op.alter_column("proposals", "application_version", existing_type=sa.Integer(), nullable=True)
    op.alter_column("proposals", "previous_stage", existing_type=sa.String(20), nullable=True)
    op.alter_column("proposals", "target_stage", existing_type=sa.String(20), nullable=True)
    op.add_column("proposals", sa.Column("action_type", sa.String(30), nullable=False, server_default="stage_move"))
    op.add_column("proposals", sa.Column("target_id", sa.String(36), nullable=True))
    op.add_column("proposals", sa.Column("target_version", sa.Integer(), nullable=True))
    op.add_column("proposals", sa.Column("payload", sa.JSON(), nullable=True))
    op.add_column("proposals", sa.Column("summary", sa.String(500), nullable=False, server_default=""))


def downgrade():
    op.drop_column("proposals", "summary")
    op.drop_column("proposals", "payload")
    op.drop_column("proposals", "target_version")
    op.drop_column("proposals", "target_id")
    op.drop_column("proposals", "action_type")
    op.alter_column("proposals", "target_stage", existing_type=sa.String(20), nullable=False)
    op.alter_column("proposals", "previous_stage", existing_type=sa.String(20), nullable=False)
    op.alter_column("proposals", "application_version", existing_type=sa.Integer(), nullable=False)
    op.alter_column("proposals", "application_id", existing_type=sa.String(36), nullable=False)
