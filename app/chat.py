from fastapi import APIRouter, Depends, Query
from langgraph.types import Command
from langsmith import tracing_context
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.checkpoints import checkpoint_store
from app.ai.import_workflow import build_import_graph
from app.ai.scoped_workflow import build_scoped_graph
from app.ai.workflow import build_graph, evidence_allowed
from app.cleanup import erase_conversation
from app.contracts import ChatHistory, ChatReply, ConversationOut, Ok, Page
from app.csv_imports import owned_import
from app.database import get_db
from app.documents import get_document
from app.errors import AppError, missing
from app.models import Application, Conversation, Job, Message, Proposal, User, new_id
from app.policy import application_filter, get_record
from app.recruitment import page_result, propose, serialize
from app.schemas import Input, ProposalInput
from app.security import current_user

router = APIRouter(prefix="/conversations", tags=["assistant"])


class ConversationInput(Input):
    title: str = Field(default="New conversation", min_length=1, max_length=160)
    source_import_id: str | None = Field(default=None, max_length=36)
    source_document_id: str | None = Field(default=None, max_length=36)
    source_job_id: str | None = Field(default=None, max_length=36)


class MessageInput(Input):
    content: str = Field(min_length=1, max_length=8000)


def owned_conversation(db, user, record_id, lock=False):
    query = select(Conversation).where(
        Conversation.id == record_id, Conversation.org_id == user.org_id, Conversation.owner_id == user.id
    )
    row = db.scalar(query.with_for_update() if lock else query)
    if not row:
        raise missing()
    return row


def safe_message(db, user, row):
    value = serialize(row)
    if not all(evidence_allowed(db, user, source) for source in row.sources):
        value.update(
            content="This message is hidden because access to its supporting records has changed.",
            citations=[],
            sources=[],
            summaries=[],
        )
    return value


@router.get("", response_model=Page[ConversationOut])
def conversations(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    return page_result(
        db,
        select(Conversation)
        .where(Conversation.org_id == user.org_id, Conversation.owner_id == user.id)
        .order_by(Conversation.created_at.desc()),
        page,
        page_size,
    )


@router.post("", status_code=201, response_model=ConversationOut)
def create(
    body: ConversationInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    if sum(bool(value) for value in (body.source_import_id, body.source_document_id, body.source_job_id)) > 1:
        raise AppError(422, "invalid_scope", "Choose one conversation source")
    document = get_document(db, user, body.source_document_id, lock=True) if body.source_document_id else None
    job = get_record(db, Job, body.source_job_id, user) if body.source_job_id else None
    source = owned_import(db, user, body.source_import_id, lock=True) if body.source_import_id else None
    row = Conversation(
        org_id=user.org_id,
        owner_id=user.id,
        title=(
            source.filename if source else document.title if document else job.title if job else body.title
        )[:160],
        source_document_id=document.id if document else None,
        source_job_id=job.id if job else None,
        source_import_id=source.id if source else None,
    )
    db.add(row)
    db.flush()
    return serialize(row)


@router.delete("/{record_id}", response_model=Ok)
def remove_conversation(
    record_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    row = owned_conversation(db, user, record_id, lock=True)
    erase_conversation(db, user, row)
    return {"ok": True}


@router.delete("", response_model=Ok)
def clear_conversations(
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    rows = list(
        db.scalars(
            select(Conversation)
            .where(Conversation.org_id == user.org_id, Conversation.owner_id == user.id)
            .with_for_update()
        )
    )
    for row in rows:
        erase_conversation(db, user, row)
    return {"ok": True}


@router.get("/{record_id}", response_model=ChatHistory)
def history(
    record_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    row = owned_conversation(db, user, record_id)
    from sqlalchemy import func

    query = select(Message).where(Message.org_id == user.org_id, Message.conversation_id == row.id)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    messages = db.scalars(
        query.order_by(Message.created_at, Message.id).offset((page - 1) * page_size).limit(page_size)
    )
    proposal = (
        db.scalar(
            select(Proposal).where(
                Proposal.id == row.pending_proposal_id,
                Proposal.org_id == user.org_id,
                Proposal.owner_id == user.id,
            )
        )
        if row.pending_proposal_id
        else None
    )
    value = serialize(proposal) if proposal else None
    if (
        proposal
        and proposal.action_type == "stage_move"
        and not db.scalar(
            select(Application.id).where(Application.id == proposal.application_id, application_filter(user))
        )
    ):
        value["candidate_name"] = "Unavailable candidate"
        value["job_title"] = "Unavailable job"
    return {
        "conversation": serialize(row),
        "items": [safe_message(db, user, message) for message in messages],
        "total": total,
        "page": page,
        "page_size": page_size,
        "proposal": value,
    }


def persist_answer(db, user, conversation, result):
    # Recheck after provider calls: permission revocation is authoritative even during a request.
    if not all(evidence_allowed(db, user, source) for source in result.get("sources", [])):
        raise AppError(409, "evidence_changed", "Evidence access changed; please ask again")
    row = Message(
        org_id=user.org_id,
        conversation_id=conversation.id,
        role="assistant",
        content=result["answer"],
        citations=result.get("citations", []),
        sources=result.get("sources", []),
        summaries=result.get("summaries", []),
    )
    db.add(row)
    db.flush()
    return safe_message(db, user, row)


@router.post("/{record_id}/messages", response_model=ChatReply)
def message(
    record_id: str,
    body: MessageInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    conversation = owned_conversation(db, user, record_id, lock=True)
    if conversation.source_import_id:
        owned_import(db, user, conversation.source_import_id)
    if conversation.pending_proposal_id:
        raise AppError(
            409, "pending_action", "Resolve the pending proposal and continue the conversation first"
        )
    history_rows = list(
        db.scalars(
            select(Message)
            .where(Message.org_id == user.org_id, Message.conversation_id == record_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(12)
        )
    )
    safe_history = [safe_message(db, user, row) for row in reversed(history_rows)]
    # Sources used by conversation history propagate to new answers to prevent laundering revoked evidence.
    inherited = [source for row in safe_history for source in row["sources"]]
    thread_id = f"{user.org_id}:{user.id}:{conversation.id}:{new_id()}"
    with checkpoint_store(user) as saver, tracing_context(enabled=False):
        graph = (
            build_import_graph(db, user, conversation.source_import_id, saver)
            if conversation.source_import_id
            else build_scoped_graph(db, user, conversation, saver)
            if conversation.source_document_id or conversation.source_job_id
            else build_graph(db, user, saver)
        )
        result = graph.invoke(
            {
                "question": body.content,
                "history_sources": inherited,
                "history": [{"role": row["role"], "content": row["content"]} for row in safe_history],
            },
            {"configurable": {"thread_id": thread_id}, "recursion_limit": 12, "callbacks": []},
        )
    result["sources"] = result.get("sources", []) + inherited
    conversation.thread_id = thread_id
    db.add(
        Message(
            org_id=user.org_id,
            conversation_id=record_id,
            role="user",
            content=body.content,
            sources=inherited,
        )
    )
    if result.get("__interrupt__"):
        draft = ProposalInput.model_validate(result["__interrupt__"][0].value["draft"])
        proposal = propose(draft, user, db)
        conversation.pending_proposal_id = proposal["id"]
        result["answer"] = (
            f"Approval required: {proposal.get('summary') or 'Review the proposed change below.'} "
            "Approve to apply this change, or reject to revoke the request."
        )
        result["citations"] = []
    else:
        proposal = None
    answer = persist_answer(db, user, conversation, result)
    return {"message": answer, "proposal": proposal}


@router.post("/{record_id}/resume", response_model=ChatReply)
def resume(
    record_id: str, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    row = owned_conversation(db, user, record_id, lock=True)
    proposal = db.scalar(
        select(Proposal).where(
            Proposal.id == row.pending_proposal_id,
            Proposal.org_id == user.org_id,
            Proposal.owner_id == user.id,
        )
    )
    if not proposal or proposal.status == "pending":
        raise AppError(409, "action_unresolved", "Approve or cancel the stored proposal first")
    with checkpoint_store(user) as saver, tracing_context(enabled=False):
        graph = build_graph(db, user, saver)
        config = {"configurable": {"thread_id": row.thread_id}, "recursion_limit": 12, "callbacks": []}
        snapshot = graph.get_state(config)
        # Do not expose or pass revoked checkpoint evidence back into the response agent.
        allowed = all(evidence_allowed(db, user, source) for source in snapshot.values.get("sources", []))
        if allowed:
            result = graph.invoke(Command(resume={"status": proposal.status}), config)
        else:
            result = {
                "answer": f"The proposal was {proposal.status}. Earlier evidence is no longer available.",
                "sources": [],
            }
    row.pending_proposal_id = None
    return {"message": persist_answer(db, user, row, result)}
