from sqlalchemy import and_, exists, or_, select
from sqlalchemy.orm import Session

from app.errors import AppError, missing
from app.models import Application, Candidate, Job, JobAssignment, User


def writable(user: User, management: bool = False):
    allowed = {"admin", "manager"} if management else {"admin", "manager", "recruiter"}
    if user.role not in allowed:
        raise AppError(403, "forbidden", "Your role cannot perform this action")


def job_filter(user: User):
    tenant = and_(Job.org_id == user.org_id, Job.archived.is_(False))
    if user.role in {"admin", "manager", "viewer"}:
        return tenant
    return and_(
        tenant,
        exists().where(
            JobAssignment.job_id == Job.id,
            JobAssignment.org_id == user.org_id,
            JobAssignment.user_id == user.id,
        ),
    )


def application_filter(user: User):
    return and_(
        Application.org_id == user.org_id,
        Application.archived.is_(False),
        Application.candidate_id.in_(
            select(Candidate.id).where(Candidate.org_id == user.org_id, Candidate.archived.is_(False))
        ),
        Application.job_id.in_(select(Job.id).where(job_filter(user))),
    )


def candidate_filter(user: User):
    tenant = and_(Candidate.org_id == user.org_id, Candidate.archived.is_(False))
    if user.role in {"admin", "manager", "viewer"}:
        return tenant
    return and_(
        tenant,
        or_(
            Candidate.owner_id == user.id,
            Candidate.id.in_(select(Application.candidate_id).where(application_filter(user))),
        ),
    )


def get_record(db: Session, model, record_id: str, user: User, lock=False):
    scopes = {Job: job_filter, Candidate: candidate_filter, Application: application_filter}
    statement = select(model).where(model.id == record_id, scopes[model](user))
    if lock:
        statement = statement.with_for_update()
    record = db.scalar(statement)
    if record is None:
        raise missing()
    return record


def check_version(record, expected: int):
    if record.version != expected:
        raise AppError(409, "stale_version", "Record changed. Refresh and review before retrying.")


def check_transition(previous: str, target: str):
    transitions = {
        "applied": {"screening", "rejected"},
        "screening": {"interview", "rejected"},
        "interview": {"offer", "rejected"},
        "offer": {"hired", "rejected"},
        "hired": set(),
        "rejected": {"applied"},
    }
    if target not in transitions.get(previous, set()):
        raise AppError(409, "invalid_transition", f"Cannot move from {previous} to {target}")
