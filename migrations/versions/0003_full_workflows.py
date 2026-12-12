"""Documents, conversations, teams and OIDC."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = depends_on = None


def col(name, kind=None, **kwargs):
    return sa.Column(name, kind if kind is not None else sa.String(36), nullable=False, **kwargs)


def business(name, *columns, owner=False, unique_id=False, refs=()):
    constraints = [
        sa.ForeignKeyConstraint(["org_id", key], [f"{table}.org_id", f"{table}.id"]) for key, table in refs
    ]
    if owner:
        columns = (*columns, col("owner_id"))
        constraints.append(sa.ForeignKeyConstraint(["org_id", "owner_id"], ["users.org_id", "users.id"]))
    if unique_id:
        constraints.append(sa.UniqueConstraint("org_id", "id"))
    op.create_table(
        name,
        col("id", primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        *columns,
        *constraints,
    )


def upgrade():
    business("teams", col("name", sa.String(160)), unique_id=True)
    op.create_unique_constraint("team_org_name", "teams", ["org_id", "name"])
    op.add_column("users", sa.Column("team_id", sa.String(36)))
    op.add_column("users", sa.Column("version", sa.Integer, nullable=False, server_default="1"))
    op.create_foreign_key("user_team_tenant", "users", "teams", ["org_id", "team_id"], ["org_id", "id"])
    op.create_table(
        "google_identities",
        col("subject", sa.String(255), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False, unique=True),
    )
    op.create_table(
        "oauth_flows",
        col("state_hash", sa.String(64), primary_key=True),
        col("browser_hash", sa.String(64)),
        col("verifier", sa.String(128)),
        col("nonce", sa.String(128)),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("auth_sessions.id")),
        col("expires_at", sa.DateTime(timezone=True)),
    )
    business(
        "documents",
        col("title", sa.String(200)),
        col("visibility", sa.String(20)),
        col("content", sa.LargeBinary),
        col("sha256", sa.String(64)),
        col("page_count", sa.Integer),
        col("embedding_model", sa.String(200)),
        col("embedding_dimensions", sa.Integer),
        col("index_name", sa.String(200)),
        col("index_status", sa.String(20)),
        col("version", sa.Integer),
        col("archived", sa.Boolean),
        owner=True,
        unique_id=True,
    )
    op.create_table(
        "document_grants",
        sa.Column("org_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        col("document_id", primary_key=True),
        col("user_id", primary_key=True),
        sa.ForeignKeyConstraint(["org_id", "document_id"], ["documents.org_id", "documents.id"]),
        sa.ForeignKeyConstraint(["org_id", "user_id"], ["users.org_id", "users.id"]),
    )
    op.create_table(
        "chunks",
        col("id", primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        col("document_id", index=True),
        col("page", sa.Integer),
        col("text", sa.Text),
        col("sha256", sa.String(64)),
        sa.ForeignKeyConstraint(["org_id", "document_id"], ["documents.org_id", "documents.id"]),
    )
    business(
        "vector_tasks",
        col("document_id", index=True),
        col("operation", sa.String(20)),
        col("status", sa.String(20)),
        col("attempts", sa.Integer),
        sa.Column("error", sa.String(100)),
        refs=[("document_id", "documents")],
    )
    business(
        "conversations",
        col("title", sa.String(160)),
        sa.Column("pending_proposal_id", sa.String(36)),
        sa.Column("thread_id", sa.String(200)),
        owner=True,
        unique_id=True,
    )
    business(
        "messages",
        col("conversation_id", index=True),
        col("role", sa.String(20)),
        col("content", sa.Text),
        col("citations", sa.JSON),
        col("sources", sa.JSON),
        col("summaries", sa.JSON),
        refs=[("conversation_id", "conversations")],
    )
    scopes = {
        "teams": "true",
        "document_grants": "true",
        "documents": "owner_id = current_setting('app.user_id', true) OR visibility = 'organization' OR EXISTS (SELECT 1 FROM document_grants g WHERE g.document_id = documents.id AND g.org_id = documents.org_id AND g.user_id = current_setting('app.user_id', true))",
        "chunks": "EXISTS (SELECT 1 FROM documents d WHERE d.id = chunks.document_id AND d.org_id = chunks.org_id AND NOT d.archived)",
        "vector_tasks": "EXISTS (SELECT 1 FROM documents d WHERE d.id = vector_tasks.document_id AND d.org_id = vector_tasks.org_id)",
        "conversations": "owner_id = current_setting('app.user_id', true)",
        "messages": "EXISTS (SELECT 1 FROM conversations c WHERE c.id = messages.conversation_id AND c.org_id = messages.org_id)",
    }
    for table, scope in scopes.items():
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        check = f"org_id = current_setting('app.org_id', true) AND ({scope})"
        op.execute(f"CREATE POLICY scoped_access ON {table} USING ({check}) WITH CHECK ({check})")


def downgrade():
    for table in (
        "messages",
        "conversations",
        "vector_tasks",
        "chunks",
        "document_grants",
        "documents",
        "oauth_flows",
        "google_identities",
    ):
        op.drop_table(table)
    op.drop_constraint("user_team_tenant", "users", type_="foreignkey")
    op.drop_column("users", "team_id")
    op.drop_column("users", "version")
    op.drop_table("teams")
