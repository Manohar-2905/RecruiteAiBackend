"""Initial recruitment schema. Auth tables are accessible only through controlled API paths."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def identity():
    return sa.Column("id", sa.String(36), primary_key=True)


def timestamp():
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def tenant():
    return sa.Column("org_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False, index=True)


def string(name, length=160):
    return sa.Column(name, sa.String(length), nullable=False)


def versioned():
    return [
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("archived", sa.Boolean, nullable=False),
    ]


def reference(name, target):
    return sa.ForeignKeyConstraint(["org_id", name], [f"{target}.org_id", f"{target}.id"])


def upgrade():
    op.create_table("organizations", identity(), timestamp(), string("name"))
    op.create_table(
        "users",
        identity(),
        timestamp(),
        tenant(),
        string("email", 254),
        string("name"),
        sa.Column("password_hash", sa.Text, nullable=False),
        string("role", 20),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.UniqueConstraint("email"),
        sa.UniqueConstraint("org_id", "id"),
        sa.CheckConstraint("role IN ('admin','manager','recruiter','viewer')", name="user_role"),
    )
    op.create_table(
        "auth_sessions",
        identity(),
        timestamp(),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False, index=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean, nullable=False),
    )
    op.create_table(
        "refresh_tokens",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("auth_sessions.id"), nullable=False, index=True),
        sa.Column("used", sa.Boolean, nullable=False),
    )
    op.create_table(
        "jobs",
        identity(),
        tenant(),
        timestamp(),
        *versioned(),
        string("title"),
        string("department"),
        string("location"),
        sa.Column("description", sa.Text, nullable=False),
        string("status", 20),
        sa.UniqueConstraint("org_id", "id"),
    )
    op.create_table(
        "job_assignments",
        tenant(),
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), primary_key=True),
        reference("job_id", "jobs"),
        reference("user_id", "users"),
    )
    op.create_table(
        "candidates",
        identity(),
        tenant(),
        timestamp(),
        *versioned(),
        string("owner_id", 36),
        string("name"),
        string("email", 254),
        string("phone", 40),
        sa.Column("skills", sa.Text, nullable=False),
        sa.Column("notice_days", sa.Integer, nullable=False),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "email"),
        reference("owner_id", "users"),
    )
    op.create_table(
        "applications",
        identity(),
        tenant(),
        timestamp(),
        *versioned(),
        sa.Column("job_id", sa.String(36), nullable=False, index=True),
        sa.Column("candidate_id", sa.String(36), nullable=False, index=True),
        string("stage", 20),
        reference("job_id", "jobs"),
        reference("candidate_id", "candidates"),
        sa.UniqueConstraint("org_id", "id"),
        sa.UniqueConstraint("org_id", "job_id", "candidate_id"),
        sa.CheckConstraint(
            "stage IN ('applied','screening','interview','offer','hired','rejected')",
            name="application_stage",
        ),
    )
    op.create_table(
        "stage_history",
        identity(),
        tenant(),
        timestamp(),
        sa.Column("application_id", sa.String(36), nullable=False, index=True),
        string("actor_id", 36),
        sa.Column("previous_stage", sa.String(20)),
        string("stage", 20),
        reference("application_id", "applications"),
        reference("actor_id", "users"),
    )
    op.create_table(
        "audit_events",
        identity(),
        tenant(),
        timestamp(),
        string("actor_id", 36),
        string("action", 80),
        string("resource_id", 36),
        reference("actor_id", "users"),
    )
    op.create_table(
        "csv_imports",
        identity(),
        tenant(),
        timestamp(),
        string("owner_id", 36),
        string("filename", 255),
        sa.Column("rows", sa.JSON, nullable=False),
        sa.Column("confirmed", sa.Boolean, nullable=False),
        sa.Column("summary", sa.JSON),
        reference("owner_id", "users"),
    )
    op.create_table(
        "proposals",
        identity(),
        tenant(),
        timestamp(),
        string("owner_id", 36),
        string("application_id", 36),
        sa.Column("application_version", sa.Integer, nullable=False),
        string("previous_stage", 20),
        string("target_stage", 20),
        string("candidate_name"),
        string("job_title"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        string("status", 20),
        sa.Column("version", sa.Integer, nullable=False),
        reference("owner_id", "users"),
        reference("application_id", "applications"),
    )

    tenant_check = "org_id = current_setting('app.org_id', true)"
    owner_check = "owner_id = current_setting('app.user_id', true)"
    broad = "current_setting('app.role', true) IN ('admin','manager','viewer')"
    scopes = {
        "job_assignments": "true",
        "jobs": f"({broad} OR EXISTS (SELECT 1 FROM job_assignments ja WHERE ja.job_id = jobs.id AND ja.org_id = jobs.org_id AND ja.user_id = current_setting('app.user_id', true)))",
        "applications": "EXISTS (SELECT 1 FROM jobs j WHERE j.id = applications.job_id AND j.org_id = applications.org_id AND NOT j.archived)",
        "candidates": f"({broad} OR {owner_check} OR EXISTS (SELECT 1 FROM applications a WHERE a.candidate_id = candidates.id AND a.org_id = candidates.org_id AND NOT a.archived))",
        "stage_history": "EXISTS (SELECT 1 FROM applications a WHERE a.id = stage_history.application_id AND a.org_id = stage_history.org_id)",
        "audit_events": "true",
        "csv_imports": owner_check,
        "proposals": owner_check,
    }
    for table, scope in scopes.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY scoped_access ON {table} USING ({tenant_check} AND ({scope})) WITH CHECK ({tenant_check} AND ({scope}))"
        )


def downgrade():
    for table in (
        "proposals",
        "csv_imports",
        "audit_events",
        "stage_history",
        "applications",
        "candidates",
        "job_assignments",
        "jobs",
        "refresh_tokens",
        "auth_sessions",
        "users",
        "organizations",
    ):
        op.drop_table(table)
