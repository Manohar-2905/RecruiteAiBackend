import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Identity:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)


class Timestamp:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Organization(Identity, Timestamp, Base):
    __tablename__ = "organizations"
    name: Mapped[str] = mapped_column(String(160))


class User(Identity, Timestamp, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        CheckConstraint("role IN ('admin','manager','recruiter','viewer')", name="user_role"),
        ForeignKeyConstraint(["org_id", "team_id"], ["teams.org_id", "teams.id"], name="user_team_tenant"),
    )
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), index=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(20), default="recruiter")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    team_id: Mapped[str | None] = mapped_column(String(36))


class AuthSession(Identity, Timestamp, Base):
    __tablename__ = "auth_sessions"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("auth_sessions.id"), index=True)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class RateBucket(Base):
    __tablename__ = "rate_buckets"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    window: Mapped[int] = mapped_column(Integer, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)


class Tenant:
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id"), index=True)


class Versioned:
    version: Mapped[int] = mapped_column(Integer, default=1)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)


class Job(Identity, Tenant, Timestamp, Versioned, Base):
    __tablename__ = "jobs"
    rounds: Mapped[list] = mapped_column(JSON, default=list)
    __table_args__ = (UniqueConstraint("org_id", "id"),)
    title: Mapped[str] = mapped_column(String(160))
    department: Mapped[str] = mapped_column(String(160), default="")
    location: Mapped[str] = mapped_column(String(160), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="open")


class JobAssignment(Tenant, Base):
    __tablename__ = "job_assignments"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "job_id"], ["jobs.org_id", "jobs.id"]),
        ForeignKeyConstraint(["org_id", "user_id"], ["users.org_id", "users.id"]),
    )
    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class Candidate(Identity, Tenant, Timestamp, Versioned, Base):
    __tablename__ = "candidates"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "email"),
        ForeignKeyConstraint(["org_id", "owner_id"], ["users.org_id", "users.id"]),
    )
    owner_id: Mapped[str] = mapped_column(String(36))
    name: Mapped[str] = mapped_column(String(160))
    email: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(40), default="")
    skills: Mapped[str] = mapped_column(Text, default="")
    notice_days: Mapped[int] = mapped_column(Integer, default=0)


STAGES = ("applied", "screening", "interview", "offer", "hired", "rejected")


class Application(Identity, Tenant, Timestamp, Versioned, Base):
    __tablename__ = "applications"
    round_index: Mapped[int] = mapped_column(Integer, default=0)
    rounds_snapshot: Mapped[list] = mapped_column(JSON, default=list)
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        UniqueConstraint("org_id", "job_id", "candidate_id"),
        ForeignKeyConstraint(["org_id", "job_id"], ["jobs.org_id", "jobs.id"]),
        ForeignKeyConstraint(["org_id", "candidate_id"], ["candidates.org_id", "candidates.id"]),
        CheckConstraint(
            "stage IN ('applied','screening','interview','offer','hired','rejected')",
            name="application_stage",
        ),
    )
    job_id: Mapped[str] = mapped_column(String(36), index=True)
    candidate_id: Mapped[str] = mapped_column(String(36), index=True)
    stage: Mapped[str] = mapped_column(String(20), default="applied")


class StageHistory(Identity, Tenant, Timestamp, Base):
    __tablename__ = "stage_history"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "application_id"], ["applications.org_id", "applications.id"]),
        ForeignKeyConstraint(["org_id", "actor_id"], ["users.org_id", "users.id"]),
    )
    application_id: Mapped[str] = mapped_column(String(36), index=True)
    actor_id: Mapped[str] = mapped_column(String(36))
    previous_stage: Mapped[str | None] = mapped_column(String(20))
    stage: Mapped[str] = mapped_column(String(20))


class AuditEvent(Identity, Tenant, Timestamp, Base):
    __tablename__ = "audit_events"
    __table_args__ = (ForeignKeyConstraint(["org_id", "actor_id"], ["users.org_id", "users.id"]),)
    actor_id: Mapped[str] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[str] = mapped_column(String(36))


class CSVImport(Identity, Tenant, Timestamp, Base):
    __tablename__ = "csv_imports"
    __table_args__ = (ForeignKeyConstraint(["org_id", "owner_id"], ["users.org_id", "users.id"]),)
    owner_id: Mapped[str] = mapped_column(String(36))
    filename: Mapped[str] = mapped_column(String(255))
    rows: Mapped[list] = mapped_column(JSON)
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    summary: Mapped[dict | None] = mapped_column(JSON)


class Proposal(Identity, Tenant, Timestamp, Base):
    __tablename__ = "proposals"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "owner_id"], ["users.org_id", "users.id"]),
        ForeignKeyConstraint(["org_id", "application_id"], ["applications.org_id", "applications.id"]),
    )
    owner_id: Mapped[str] = mapped_column(String(36))
    action_type: Mapped[str] = mapped_column(String(30), default="stage_move")
    application_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    application_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_stage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    target_stage: Mapped[str | None] = mapped_column(String(20), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str] = mapped_column(String(500), default="")
    candidate_name: Mapped[str] = mapped_column(String(160))
    job_title: Mapped[str] = mapped_column(String(160))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    version: Mapped[int] = mapped_column(Integer, default=1)


class Team(Identity, Tenant, Timestamp, Base):
    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("org_id", "id"), UniqueConstraint("org_id", "name"))
    name: Mapped[str] = mapped_column(String(160))


class GoogleIdentity(Base):
    __tablename__ = "google_identities"
    subject: Mapped[str] = mapped_column(String(255), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True)


class OAuthFlow(Base):
    __tablename__ = "oauth_flows"
    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    browser_hash: Mapped[str] = mapped_column(String(64))
    verifier: Mapped[str] = mapped_column(String(128))
    nonce: Mapped[str] = mapped_column(String(128))
    session_id: Mapped[str | None] = mapped_column(ForeignKey("auth_sessions.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Document(Identity, Tenant, Timestamp, Versioned, Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        ForeignKeyConstraint(["org_id", "owner_id"], ["users.org_id", "users.id"]),
    )
    owner_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(200))
    visibility: Mapped[str] = mapped_column(String(20), default="private")
    content: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    file_type: Mapped[str] = mapped_column(String(20), default="pdf")
    mime_type: Mapped[str] = mapped_column(String(100), default="application/pdf")
    storage_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    cloudinary_public_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    cloudinary_resource_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64))
    page_count: Mapped[int] = mapped_column(Integer)
    embedding_model: Mapped[str] = mapped_column(String(200), default="")
    embedding_dimensions: Mapped[int] = mapped_column(Integer, default=1536)
    index_name: Mapped[str] = mapped_column(String(200), default="")
    index_status: Mapped[str] = mapped_column(String(20), default="not_indexed")
    ingestion: Mapped[dict] = mapped_column(JSON, default=dict)


class DocumentGrant(Tenant, Base):
    __tablename__ = "document_grants"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "document_id"], ["documents.org_id", "documents.id"]),
        ForeignKeyConstraint(["org_id", "user_id"], ["users.org_id", "users.id"]),
    )
    document_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)


class Chunk(Identity, Tenant, Base):
    __tablename__ = "chunks"
    __table_args__ = (ForeignKeyConstraint(["org_id", "document_id"], ["documents.org_id", "documents.id"]),)
    document_id: Mapped[str] = mapped_column(String(36), index=True)
    page: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))


class VectorTask(Identity, Tenant, Timestamp, Base):
    __tablename__ = "vector_tasks"
    __table_args__ = (ForeignKeyConstraint(["org_id", "document_id"], ["documents.org_id", "documents.id"]),)
    document_id: Mapped[str] = mapped_column(String(36), index=True)
    operation: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(100))


class Conversation(Identity, Tenant, Timestamp, Base):
    __tablename__ = "conversations"
    source_document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        ForeignKeyConstraint(["org_id", "owner_id"], ["users.org_id", "users.id"]),
    )
    owner_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(160), default="New conversation")
    pending_proposal_id: Mapped[str | None] = mapped_column(String(36))
    thread_id: Mapped[str | None] = mapped_column(String(200))
    source_import_id: Mapped[str | None] = mapped_column(ForeignKey("csv_imports.id"), nullable=True)


class Message(Identity, Tenant, Timestamp, Base):
    __tablename__ = "messages"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "conversation_id"], ["conversations.org_id", "conversations.id"]),
    )
    conversation_id: Mapped[str] = mapped_column(String(36), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSON, default=list)
    sources: Mapped[list] = mapped_column(JSON, default=list)
    summaries: Mapped[list] = mapped_column(JSON, default=list)
