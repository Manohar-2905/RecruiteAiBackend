from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import AppError


@lru_cache
def engine():
    return create_engine(settings().database_url, pool_pre_ping=True)


def get_db():
    with Session(engine(), expire_on_commit=False) as db, db.begin():
        yield db


def set_scope(db: Session, org_id: str, user_id: str, role: str):
    unsafe = db.execute(
        text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
    ).scalar_one()
    if unsafe:
        raise AppError(503, "unsafe_database_role", "Runtime database role must enforce row security")
    for key, value in (("org_id", org_id), ("user_id", user_id), ("role", role)):
        db.execute(text("SELECT set_config(:key, :value, true)"), {"key": f"app.{key}", "value": value})
