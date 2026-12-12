from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.contracts import (
    ApplicationOut,
    AssignmentsOut,
    CandidateOut,
    DashboardOut,
    HistoryOut,
    JobOut,
    Ok,
    Page,
    ProposalOut,
)
from app.database import get_db
from app.errors import AppError, missing
from app.models import Application, AuditEvent, Candidate, Job, JobAssignment, Proposal, StageHistory, User
from app.policy import (
    application_filter,
    candidate_filter,
    check_transition,
    check_version,
    get_record,
    job_filter,
    writable,
)
from app.schemas import (
    ApplicationInput,
    AssignmentsInput,
    CandidateInput,
    CandidateUpdate,
    JobInput,
    JobUpdate,
    ProposalInput,
    StageInput,
    VersionInput,
)
from app.security import current_user, now

router = APIRouter(tags=["recruitment"])


class DecisionInput(VersionInput):
    decision: Literal["advance", "reject"]


@router.post("/applications/{record_id}/decision", response_model=ApplicationOut)
def decide_application(
    record_id: str,
    body: DecisionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    record = get_record(db, Application, record_id, user, lock=True)
    check_version(record, body.expected_version)
    if record.stage in {"hired", "rejected"}:
        raise AppError(409, "terminal_application", "This application is already closed")
    if body.decision == "reject":
        move_stage(db, user, record, "rejected")
    elif record.stage == "interview" and record.round_index < len(record.rounds_snapshot):
        record.round_index += 1
        record.version += 1
        db.add(
            StageHistory(
                org_id=user.org_id,
                application_id=record.id,
                actor_id=user.id,
                previous_stage="interview",
                stage="interview",
            )
        )
        audit(db, user, "application.round_advanced", record.id)
    else:
        target = {"applied": "screening", "screening": "interview", "interview": "offer", "offer": "hired"}[
            record.stage
        ]
        move_stage(db, user, record, target)
    return serialize(record)


def serialize(record):
    return {column.name: getattr(record, column.name) for column in record.__table__.columns}


def audit(db, user, action, record_id):
    db.add(AuditEvent(org_id=user.org_id, actor_id=user.id, action=action, resource_id=record_id))


def page_result(db, statement, page, page_size):
    total = db.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
    items = db.scalars(statement.offset((page - 1) * page_size).limit(page_size)).all()
    return {
        "items": [serialize(item) for item in items],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/jobs", response_model=Page[JobOut])
def jobs(
    q: str = Query("", max_length=160),
    status: str = Query("", pattern="^(open|paused|closed)?$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    query = select(Job).where(job_filter(user))
    if status:
        query = query.where(Job.status == status)
    if q:
        query = query.where(Job.title.icontains(q, autoescape=True))
    return page_result(db, query.order_by(Job.created_at.desc(), Job.id), page, page_size)


@router.post("/jobs", status_code=201, response_model=JobOut)
def create_job(
    body: JobInput, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    writable(user, management=True)
    record = Job(org_id=user.org_id, **body.model_dump())
    db.add(record)
    db.flush()
    audit(db, user, "job.created", record.id)
    return serialize(record)


@router.get("/jobs/{record_id}", response_model=JobOut)
def job(record_id: str, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    return serialize(get_record(db, Job, record_id, user))


@router.patch("/jobs/{record_id}", response_model=JobOut)
def update_job(
    record_id: str,
    body: JobUpdate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    record = get_record(db, Job, record_id, user, lock=True)
    check_version(record, body.expected_version)
    for key, value in body.model_dump(exclude={"expected_version"}).items():
        setattr(record, key, value)
    record.version += 1
    audit(db, user, "job.updated", record.id)
    return serialize(record)


@router.delete("/jobs/{record_id}", response_model=Ok)
def delete_job(
    record_id: str,
    body: VersionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user, management=True)
    record = get_record(db, Job, record_id, user, lock=True)
    check_version(record, body.expected_version)
    from app.cleanup import erase_job_dependencies

    erase_job_dependencies(db, user, record.id)
    db.delete(record)
    audit(db, user, "job.deleted", record.id)
    return {"ok": True}


@router.put("/jobs/{record_id}/assignments", response_model=AssignmentsOut)
def assign_job(
    record_id: str,
    body: AssignmentsInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user, management=True)
    get_record(db, Job, record_id, user, lock=True)
    user_ids = set(body.user_ids)
    valid = set(
        db.scalars(
            select(User.id).where(User.org_id == user.org_id, User.active.is_(True), User.id.in_(user_ids))
        )
    )
    if valid != user_ids:
        raise missing()
    db.execute(
        delete(JobAssignment).where(JobAssignment.org_id == user.org_id, JobAssignment.job_id == record_id)
    )
    db.add_all([JobAssignment(org_id=user.org_id, job_id=record_id, user_id=uid) for uid in user_ids])
    audit(db, user, "job.assignments_updated", record_id)
    return {"user_ids": sorted(user_ids)}


@router.get("/candidates", response_model=Page[CandidateOut])
def candidates(
    q: str = Query("", max_length=160),
    max_notice_days: int | None = Query(None, ge=0, le=730),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    query = select(Candidate).where(candidate_filter(user))
    if max_notice_days is not None:
        query = query.where(Candidate.notice_days <= max_notice_days)
    if q:
        query = query.where(
            Candidate.name.icontains(q, autoescape=True) | Candidate.email.icontains(q, autoescape=True)
        )
    return page_result(db, query.order_by(Candidate.created_at.desc(), Candidate.id), page, page_size)


@router.post("/candidates", status_code=201, response_model=CandidateOut)
def create_candidate(
    body: CandidateInput, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    writable(user)
    record = Candidate(org_id=user.org_id, owner_id=user.id, **body.model_dump())
    db.add(record)
    db.flush()
    audit(db, user, "candidate.created", record.id)
    return serialize(record)


@router.get("/candidates/{record_id}", response_model=CandidateOut)
def candidate(
    record_id: str, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    return serialize(get_record(db, Candidate, record_id, user))


@router.patch("/candidates/{record_id}", response_model=CandidateOut)
def update_candidate(
    record_id: str,
    body: CandidateUpdate,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    record = get_record(db, Candidate, record_id, user, lock=True)
    check_version(record, body.expected_version)
    for key, value in body.model_dump(exclude={"expected_version"}).items():
        setattr(record, key, value)
    record.version += 1
    audit(db, user, "candidate.updated", record.id)
    return serialize(record)


@router.delete("/candidates/{record_id}", response_model=Ok)
def archive_candidate(
    record_id: str,
    body: VersionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    record = get_record(db, Candidate, record_id, user, lock=True)
    check_version(record, body.expected_version)
    record.archived = True
    record.version += 1
    audit(db, user, "candidate.archived", record.id)
    return {"ok": True}


@router.get("/applications", response_model=Page[ApplicationOut])
def applications(
    q: str = Query("", max_length=160),
    stage: str = Query("", pattern="^(applied|screening|interview|offer|hired|rejected)?$"),
    job_id: str = Query("", max_length=36),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    query = select(Application).where(application_filter(user))
    if job_id:
        get_record(db, Job, job_id, user)
        query = query.where(Application.job_id == job_id)
    if stage:
        query = query.where(Application.stage == stage)
    if q:
        query = query.where(
            Application.candidate_id.in_(
                select(Candidate.id).where(
                    candidate_filter(user), Candidate.name.icontains(q, autoescape=True)
                )
            )
        )
    result = page_result(
        db,
        query.order_by(Application.created_at.desc(), Application.id),
        page,
        page_size,
    )
    for item in result["items"]:
        candidate = get_record(db, Candidate, item["candidate_id"], user)
        job = get_record(db, Job, item["job_id"], user)
        item.update(candidate_name=candidate.name, job_title=job.title)
    return result


@router.post("/applications", status_code=201, response_model=ApplicationOut)
def create_application(
    body: ApplicationInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    job = get_record(db, Job, body.job_id, user, lock=True)
    get_record(db, Candidate, body.candidate_id, user, lock=True)
    if job.status != "open":
        raise AppError(409, "job_not_open", "Applications require an open job")
    record = Application(org_id=user.org_id, rounds_snapshot=job.rounds, **body.model_dump())
    db.add(record)
    db.flush()
    db.add(
        StageHistory(
            org_id=user.org_id,
            application_id=record.id,
            actor_id=user.id,
            previous_stage=None,
            stage="applied",
        )
    )
    audit(db, user, "application.created", record.id)
    return serialize(record)


def move_stage(db, user, record, target):
    check_transition(record.stage, target)
    if target == "offer" and record.rounds_snapshot and record.round_index < len(record.rounds_snapshot):
        raise AppError(409, "rounds_remaining", "Complete the configured interview rounds first")
    if target == "interview" and record.rounds_snapshot and not record.round_index:
        record.round_index = 1
    db.add(
        StageHistory(
            org_id=user.org_id,
            application_id=record.id,
            actor_id=user.id,
            previous_stage=record.stage,
            stage=target,
        )
    )
    record.stage = target
    record.version += 1
    audit(db, user, "application.stage_changed", record.id)


@router.patch("/applications/{record_id}/stage", response_model=ApplicationOut)
def update_stage(
    record_id: str,
    body: StageInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    record = get_record(db, Application, record_id, user, lock=True)
    check_version(record, body.expected_version)
    move_stage(db, user, record, body.stage)
    return serialize(record)


@router.get("/applications/{record_id}/history", response_model=Page[HistoryOut])
def history(
    record_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    get_record(db, Application, record_id, user)
    return page_result(
        db,
        select(StageHistory)
        .where(StageHistory.org_id == user.org_id, StageHistory.application_id == record_id)
        .order_by(StageHistory.created_at, StageHistory.id),
        page,
        page_size,
    )


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")):
    counts = {
        name: db.scalar(select(func.count()).select_from(model).where(scope(user)))
        for name, model, scope in (
            ("jobs", Job, job_filter),
            ("candidates", Candidate, candidate_filter),
            ("applications", Application, application_filter),
        )
    }
    pipeline = dict(
        db.execute(
            select(Application.stage, func.count())
            .where(application_filter(user))
            .group_by(Application.stage)
        ).all()
    )
    recent = db.scalars(
        select(StageHistory)
        .where(
            StageHistory.org_id == user.org_id,
            StageHistory.application_id.in_(select(Application.id).where(application_filter(user))),
        )
        .order_by(StageHistory.created_at.desc())
        .limit(10)
    )
    return {"counts": counts, "pipeline": pipeline, "activity": [serialize(row) for row in recent]}


@router.post("/proposals", status_code=201, response_model=ProposalOut)
def propose(
    body: ProposalInput, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    writable(user)
    if body.action_type == "stage_move":
        if not body.application_id or not body.target_stage:
            raise AppError(422, "invalid_proposal", "application_id and target_stage are required")
        application = get_record(db, Application, body.application_id, user, lock=True)
        check_version(application, body.expected_version)
        check_transition(application.stage, body.target_stage)
        candidate = get_record(db, Candidate, application.candidate_id, user)
        job = get_record(db, Job, application.job_id, user)
        proposal = Proposal(
            org_id=user.org_id,
            owner_id=user.id,
            action_type="stage_move",
            application_id=application.id,
            application_version=application.version,
            previous_stage=application.stage,
            target_stage=body.target_stage,
            summary=f"Move {candidate.name} ({job.title}) from {application.stage} to {body.target_stage}",
            candidate_name=candidate.name,
            job_title=job.title,
            expires_at=now() + timedelta(minutes=30),
        )
    elif body.action_type == "candidate_update":
        if not body.candidate_id:
            raise AppError(422, "invalid_proposal", "candidate_id is required")
        candidate = get_record(db, Candidate, body.candidate_id, user, lock=True)
        check_version(candidate, body.expected_version)
        updates = {}
        for field in ("name", "email", "phone", "skills", "notice_days"):
            val = getattr(body, field)
            if val is not None:
                updates[field] = val.casefold() if field == "email" else val
        if not updates:
            raise AppError(422, "invalid_proposal", "Specify at least one field to update")
        changes = ", ".join(f"{k} -> {v}" for k, v in updates.items())
        proposal = Proposal(
            org_id=user.org_id,
            owner_id=user.id,
            action_type="candidate_update",
            target_id=candidate.id,
            target_version=candidate.version,
            payload=updates,
            summary=f"Update {candidate.name}: {changes}"[:500],
            candidate_name=candidate.name,
            job_title="Candidate profile update",
            expires_at=now() + timedelta(minutes=30),
        )
    elif body.action_type == "candidate_delete":
        if not body.candidate_id:
            raise AppError(422, "invalid_proposal", "candidate_id is required")
        candidate = get_record(db, Candidate, body.candidate_id, user, lock=True)
        check_version(candidate, body.expected_version)
        proposal = Proposal(
            org_id=user.org_id,
            owner_id=user.id,
            action_type="candidate_delete",
            target_id=candidate.id,
            target_version=candidate.version,
            summary=f"Delete (archive) candidate {candidate.name} ({candidate.email})"[:500],
            candidate_name=candidate.name,
            job_title="Delete candidate",
            expires_at=now() + timedelta(minutes=30),
        )
    else:
        raise AppError(422, "invalid_proposal", "Unsupported proposal action")
    db.add(proposal)
    db.flush()
    return serialize(proposal)


@router.get("/proposals", response_model=Page[ProposalOut])
def proposals(
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    return page_result(
        db,
        select(Proposal)
        .where(Proposal.org_id == user.org_id, Proposal.owner_id == user.id)
        .order_by(Proposal.created_at.desc()),
        page,
        page_size,
    )


def owned_proposal(db, user, record_id):
    record = db.scalar(
        select(Proposal)
        .where(Proposal.org_id == user.org_id, Proposal.owner_id == user.id, Proposal.id == record_id)
        .with_for_update()
    )
    if not record:
        raise missing()
    return record


@router.post("/proposals/{record_id}/approve", response_model=ProposalOut)
def approve(
    record_id: str,
    body: VersionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    proposal = owned_proposal(db, user, record_id)
    if proposal.status == "approved":
        return serialize(proposal)
    check_version(proposal, body.expected_version)
    if proposal.status != "pending" or proposal.expires_at <= now():
        raise AppError(409, "proposal_unavailable", "Proposal is no longer available")
    if proposal.action_type == "stage_move":
        application = get_record(db, Application, proposal.application_id, user, lock=True)
        check_version(application, proposal.application_version)
        if application.stage != proposal.previous_stage:
            raise AppError(409, "stale_stage", "Application stage changed")
        move_stage(db, user, application, proposal.target_stage)
    elif proposal.action_type == "candidate_update":
        candidate = get_record(db, Candidate, proposal.target_id, user, lock=True)
        check_version(candidate, proposal.target_version)
        for field, value in (proposal.payload or {}).items():
            if field in {"name", "email", "phone", "skills", "notice_days"}:
                setattr(candidate, field, value)
        candidate.version += 1
        audit(db, user, "candidate.updated", candidate.id)
    elif proposal.action_type == "candidate_delete":
        candidate = get_record(db, Candidate, proposal.target_id, user, lock=True)
        check_version(candidate, proposal.target_version)
        candidate.archived = True
        candidate.version += 1
        audit(db, user, "candidate.deleted", candidate.id)
    else:
        raise AppError(409, "proposal_unavailable", "Unsupported proposal action")
    proposal.status = "approved"
    proposal.version += 1
    audit(db, user, "proposal.approved", proposal.id)
    return serialize(proposal)


@router.post("/proposals/{record_id}/cancel", response_model=ProposalOut)
def cancel(
    record_id: str,
    body: VersionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    proposal = owned_proposal(db, user, record_id)
    check_version(proposal, body.expected_version)
    if proposal.status != "pending":
        raise AppError(409, "proposal_unavailable", "Proposal is no longer pending")
    proposal.status = "cancelled"
    proposal.version += 1
    return serialize(proposal)
