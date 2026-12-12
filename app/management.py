from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.contracts import AssignmentsOut, Page, UserOut
from app.database import get_db
from app.models import Job, JobAssignment, User
from app.policy import check_version, get_record, writable
from app.recruitment import audit
from app.schemas import VersionInput
from app.security import current_user, user_view

router = APIRouter(tags=["management"])


@router.get("/directory", response_model=Page[UserOut])
def directory(
    q: str = Query("", max_length=160),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    query = select(User).where(User.org_id == user.org_id, User.active.is_(True))
    if q:
        query = query.where(
            User.name.icontains(q, autoescape=True) | User.email.icontains(q, autoescape=True)
        )
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.order_by(User.name, User.id).offset((page - 1) * page_size).limit(page_size))
    return {"items": [user_view(row) for row in rows], "total": total, "page": page, "page_size": page_size}


class ProfileUpdate(VersionInput):
    name: str = Field(min_length=1, max_length=160)


@router.patch("/profile", response_model=UserOut)
def profile(
    body: ProfileUpdate, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    row = db.scalar(
        select(User)
        .where(User.id == user.id, User.org_id == user.org_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    check_version(row, body.expected_version)
    row.name = body.name
    row.version += 1
    audit(db, user, "profile.updated", row.id)
    return user_view(row)


@router.get("/jobs/{record_id}/assignments", response_model=AssignmentsOut)
def assignments(
    record_id: str, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    writable(user, management=True)
    get_record(db, Job, record_id, user)
    return {
        "user_ids": list(
            db.scalars(
                select(JobAssignment.user_id).where(
                    JobAssignment.org_id == user.org_id, JobAssignment.job_id == record_id
                )
            )
        )
    }
