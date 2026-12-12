"""Public response contracts. ORM fields are allowlisted to keep credentials and PDF bytes out."""

from typing import Any

from pydantic import BaseModel, ConfigDict, create_model
from sqlalchemy import JSON

from app import models


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


def record(name, model, exclude=(), extra=None):
    fields = {}
    for column in model.__table__.columns:
        if column.name in exclude:
            continue
        kind = Any if isinstance(column.type, JSON) else column.type.python_type
        fields[column.name] = (kind | None if column.nullable else kind, None if column.nullable else ...)
    fields.update(extra or {})
    return create_model(name, __base__=Output, **fields)


class Page[T](Output):
    items: list[T]
    total: int
    page: int
    page_size: int


class Items[T](Output):
    items: list[T]


class Ok(Output):
    ok: bool
    message: str | None = None


class UserOut(Output):
    id: str
    org_id: str
    name: str
    email: str
    role: str
    active: bool
    version: int
    team_id: str | None


class AssignmentsOut(Output):
    user_ids: list[str]


class GrantsOut(AssignmentsOut):
    version: int
    visibility: str


class CitationOut(Output):
    document_id: str
    chunk_id: str
    title: str
    page: int
    text: str | None = None


class SourceOut(Output):
    kind: str
    id: str


class ImportSummary(Output):
    imported: int
    skipped: int
    invalid: int


class ImportRow(Output):
    row: int
    original: dict[str, str]
    cleaned: dict[str, Any]
    errors: list[str]


JobOut = record("JobOut", models.Job)
CandidateOut = record("CandidateOut", models.Candidate)
ApplicationOut = record(
    "ApplicationOut",
    models.Application,
    extra={"candidate_name": (str | None, None), "job_title": (str | None, None)},
)
HistoryOut = record("HistoryOut", models.StageHistory)
AuditOut = record("AuditOut", models.AuditEvent)
ProposalOut = record("ProposalOut", models.Proposal)
TeamOut = record("TeamOut", models.Team)
DocumentOut = record("DocumentOut", models.Document, exclude=("content",))
TaskOut = record("TaskOut", models.VectorTask)
ConversationOut = record("ConversationOut", models.Conversation)
ImportOut = record(
    "ImportOut",
    models.CSVImport,
    extra={"rows": (list[ImportRow], ...), "summary": (ImportSummary | None, None)},
)
ImportListOut = record(
    "ImportListOut", models.CSVImport, exclude=("rows",), extra={"summary": (ImportSummary | None, None)}
)
MessageOut = record(
    "MessageOut",
    models.Message,
    extra={
        "citations": (list[CitationOut], ...),
        "sources": (list[SourceOut], ...),
        "summaries": (list[str], ...),
    },
)


class DashboardOut(Output):
    counts: dict[str, int]
    pipeline: dict[str, int]
    activity: list[HistoryOut]


class ChatHistory(Page[MessageOut]):
    conversation: ConversationOut
    proposal: ProposalOut | None


class ChatReply(Output):
    message: MessageOut
    proposal: ProposalOut | None = None


class QueueOut(Output):
    task_id: str
    status: str


class CsrfOut(Output):
    token: str
