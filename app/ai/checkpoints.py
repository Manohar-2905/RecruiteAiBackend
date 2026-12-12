from contextlib import contextmanager

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from sqlalchemy.engine import make_url

from app.config import settings
from app.errors import AppError


def connection_url(value):
    return make_url(value).set(drivername="postgresql").render_as_string(hide_password=False)


@contextmanager
def checkpoint_store(user):
    with psycopg.connect(
        connection_url(settings().database_url), autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as connection, connection.transaction():
        row = connection.execute(
            "SELECT rolsuper OR rolbypassrls AS unsafe FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        if row["unsafe"]:
            raise AppError(503, "unsafe_database_role", "Checkpoint role must enforce row security")
        for name, value in (("org_id", user.org_id), ("user_id", user.id), ("role", user.role)):
            connection.execute("SELECT set_config(%s, %s, true)", (f"app.{name}", value))
        yield PostgresSaver(connection)
