"""Transactional conversation erasure, including every persisted graph turn."""

from sqlalchemy import delete, inspect, select, text

from app.database import set_scope
from app.models import Application, Conversation, JobAssignment, Message, Proposal, StageHistory, User


def erase_conversation(db, user, row):
    if db.bind.dialect.name == "postgresql":
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            if inspect(db.connection()).has_table(table):
                db.execute(
                    text(
                        f"DELETE FROM {table} WHERE split_part(thread_id, ':', 1)=:org AND split_part(thread_id, ':', 2)=:owner AND split_part(thread_id, ':', 3)=:conversation"
                    ),
                    {"org": user.org_id, "owner": user.id, "conversation": row.id},
                )
    if row.pending_proposal_id:
        proposal = db.scalar(
            select(Proposal).where(
                Proposal.id == row.pending_proposal_id,
                Proposal.owner_id == user.id,
                Proposal.org_id == user.org_id,
            )
        )
        if proposal and proposal.status == "pending":
            proposal.status = "cancelled"
    db.execute(delete(Message).where(Message.org_id == user.org_id, Message.conversation_id == row.id))
    db.delete(row)
    db.flush()


def erase_source_chats(db, actor, kind, source_id):
    # Called only after the caller has authorized deletion of the source.
    # Shared-document answers can belong to other users; never return those messages.
    members = (
        list(db.scalars(select(User).where(User.org_id == actor.org_id)))
        if kind in {"document", "job"}
        else [actor]
    )
    try:
        for member in members:
            if db.bind.dialect.name == "postgresql":
                set_scope(db, member.org_id, member.id, member.role)
            conversations = list(
                db.scalars(
                    select(Conversation).where(
                        Conversation.org_id == actor.org_id, Conversation.owner_id == member.id
                    )
                )
            )
            for conversation in conversations:
                direct = getattr(conversation, f"source_{kind}_id") == source_id
                messages = db.scalars(
                    select(Message).where(
                        Message.org_id == actor.org_id, Message.conversation_id == conversation.id
                    )
                )
                referenced = any(
                    any(s.get("kind") == kind and s.get("id") == source_id for s in m.sources)
                    for m in messages
                )
                if direct or referenced:
                    erase_conversation(db, member, conversation)
    finally:
        if db.bind.dialect.name == "postgresql":
            set_scope(db, actor.org_id, actor.id, actor.role)


def erase_job_dependencies(db, actor, job_id):
    """Called after management authorization and locking the job."""
    application_ids = list(
        db.scalars(
            select(Application.id).where(Application.org_id == actor.org_id, Application.job_id == job_id)
        )
    )
    erase_source_chats(db, actor, "job", job_id)
    members = list(db.scalars(select(User).where(User.org_id == actor.org_id)))
    try:
        for member in members:
            if db.bind.dialect.name == "postgresql":
                set_scope(db, member.org_id, member.id, member.role)
            proposals = list(
                db.scalars(
                    select(Proposal).where(
                        Proposal.org_id == actor.org_id,
                        Proposal.owner_id == member.id,
                        Proposal.application_id.in_(application_ids),
                    )
                )
            )
            proposal_ids = {proposal.id for proposal in proposals}
            for conversation in db.scalars(
                select(Conversation).where(
                    Conversation.org_id == actor.org_id,
                    Conversation.owner_id == member.id,
                    Conversation.pending_proposal_id.in_(proposal_ids),
                )
            ):
                conversation.pending_proposal_id = None
            for proposal in proposals:
                db.delete(proposal)
            db.flush()
    finally:
        if db.bind.dialect.name == "postgresql":
            set_scope(db, actor.org_id, actor.id, actor.role)
    db.execute(
        delete(StageHistory).where(
            StageHistory.org_id == actor.org_id, StageHistory.application_id.in_(application_ids)
        )
    )
    db.execute(delete(Application).where(Application.org_id == actor.org_id, Application.job_id == job_id))
    db.execute(
        delete(JobAssignment).where(JobAssignment.org_id == actor.org_id, JobAssignment.job_id == job_id)
    )
