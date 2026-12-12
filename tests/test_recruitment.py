"""Isolated policy/service tests. SQLite does not establish PostgreSQL RLS or locking correctness."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import recruitment
from app.errors import AppError
from app.models import Application, Base, Candidate, Job, JobAssignment, Organization, User
from app.policy import candidate_filter, get_record, job_filter
from app.schemas import VersionInput


@pytest.fixture
def records():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add_all([Organization(id="org-a", name="A"), Organization(id="org-b", name="B")])
        recruiter = User(
            id="recruiter",
            org_id="org-a",
            name="Recruiter",
            email="recruiter@example.com",
            password_hash="not-used",
            role="recruiter",
        )
        colleague = User(
            id="colleague",
            org_id="org-a",
            name="Colleague",
            email="colleague@example.com",
            password_hash="not-used",
            role="recruiter",
        )
        other = User(
            id="other",
            org_id="org-b",
            name="Other",
            email="other@example.com",
            password_hash="not-used",
            role="admin",
        )
        db.add_all([recruiter, colleague, other])
        db.flush()
        db.add_all(
            [
                Job(id="assigned", org_id="org-a", title="Assigned"),
                Job(id="unassigned", org_id="org-a", title="Unassigned"),
                Job(id="foreign", org_id="org-b", title="Other tenant"),
            ]
        )
        db.add_all(
            [
                Candidate(
                    id="owned", org_id="org-a", owner_id=recruiter.id, name="Owned", email="owned@example.com"
                ),
                Candidate(
                    id="shared",
                    org_id="org-a",
                    owner_id=colleague.id,
                    name="Shared",
                    email="shared@example.com",
                ),
                Candidate(
                    id="private",
                    org_id="org-a",
                    owner_id=colleague.id,
                    name="Private",
                    email="private@example.com",
                ),
                Candidate(
                    id="foreign",
                    org_id="org-b",
                    owner_id=other.id,
                    name="Foreign",
                    email="foreign@example.com",
                ),
            ]
        )
        db.flush()
        db.add(JobAssignment(org_id="org-a", job_id="assigned", user_id="recruiter"))
        db.add(Application(org_id="org-a", job_id="assigned", candidate_id="shared"))
        db.flush()
        yield db, recruiter


def test_owned_and_assigned_candidates_only(records):
    db, recruiter = records
    assert set(db.scalars(select(Candidate.id).where(candidate_filter(recruiter)))) == {"owned", "shared"}
    assert list(db.scalars(select(Job.id).where(job_filter(recruiter)))) == ["assigned"]


def test_assignment_revocation_removes_shared_candidate(records):
    db, recruiter = records
    assignment = db.get(JobAssignment, ("assigned", "recruiter"))
    db.delete(assignment)
    db.flush()
    assert set(db.scalars(select(Candidate.id).where(candidate_filter(recruiter)))) == {"owned"}


@pytest.mark.parametrize("record_id", ["foreign", "private", "missing"])
def test_hidden_and_missing_candidates_return_same_error(records, record_id):
    db, recruiter = records
    with pytest.raises(AppError) as exc:
        get_record(db, Candidate, record_id, recruiter)
    assert exc.value.status == 404 and exc.value.code == "not_found"


def proposal_fixture(monkeypatch, version=3):
    user = SimpleNamespace(id="owner", org_id="org", role="recruiter")
    application = SimpleNamespace(
        id="application", version=version, stage="screening", rounds_snapshot=[], round_index=0
    )
    proposal = SimpleNamespace(
        action_type="stage_move",
        id="proposal",
        status="pending",
        version=1,
        application_id="application",
        application_version=3,
        previous_stage="screening",
        target_stage="interview",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    monkeypatch.setattr(recruitment, "owned_proposal", lambda *args: proposal)
    monkeypatch.setattr(recruitment, "get_record", lambda *args, **kwargs: application)
    monkeypatch.setattr(
        recruitment, "serialize", lambda record: {"status": record.status, "version": record.version}
    )
    return MagicMock(), user, application, proposal


def test_approval_replay_does_not_repeat_stage_change(monkeypatch):
    db, user, application, proposal = proposal_fixture(monkeypatch)
    first = recruitment.approve("proposal", VersionInput(expected_version=1), user, db)
    writes = db.add.call_count
    second = recruitment.approve("proposal", VersionInput(expected_version=1), user, db)
    assert first == second == {"status": "approved", "version": 2}
    assert application.stage == "interview" and application.version == 4
    assert db.add.call_count == writes


def test_stale_approval_does_not_mutate(monkeypatch):
    db, user, application, proposal = proposal_fixture(monkeypatch, version=4)
    with pytest.raises(AppError) as exc:
        recruitment.approve("proposal", VersionInput(expected_version=1), user, db)
    assert exc.value.code == "stale_version"
    assert application.stage == "screening" and proposal.status == "pending"
    db.add.assert_not_called()


def test_approval_body_cannot_override_stored_target():
    with pytest.raises(ValidationError):
        VersionInput.model_validate({"expected_version": 1, "target_stage": "hired"})
