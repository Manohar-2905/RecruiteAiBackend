from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from starlette.requests import Request

from app.errors import AppError
from app.main import app
from app.models import User
from app.policy import candidate_filter, check_transition, check_version, job_filter, writable
from app.security import check_csrf, csrf_token, passwords, verify_password


def test_password_hash():
    encoded = passwords.hash("correct horse battery staple")
    assert encoded.startswith("$argon2id$")
    assert verify_password(encoded, "correct horse battery staple")
    assert not verify_password(encoded, "incorrect")


def test_csrf_is_session_bound_and_requires_origin():
    token = csrf_token("session-a")
    headers = [
        (b"origin", b"http://localhost:5173"),
        (b"cookie", f"csrf={token}".encode()),
        (b"x-csrf-token", token.encode()),
    ]
    request = Request({"type": "http", "headers": headers})
    check_csrf(request, "session-a")
    with pytest.raises(AppError):
        check_csrf(request, "session-b")
    with pytest.raises(AppError):
        check_csrf(Request({"type": "http", "headers": headers[1:]}), "session-a")


def test_viewer_cannot_mutate_and_unknown_role_denied():
    for role in ("viewer", "owner", "unknown"):
        with pytest.raises(AppError):
            writable(User(role=role))


def test_recruiter_cannot_manage_jobs():
    with pytest.raises(AppError):
        writable(User(role="recruiter"), management=True)


def test_recruiter_scope_contains_tenant_and_assignments():
    user = User(id="user-a", org_id="org-a", role="recruiter")
    for scope in (job_filter(user), candidate_filter(user)):
        compiled = str(scope.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        assert "org-a" in compiled and "user-a" in compiled and "job_assignments" in compiled


def test_stale_versions_and_invalid_stage_changes_rejected():
    with pytest.raises(AppError):
        check_version(SimpleNamespace(version=2), 1)
    check_transition("interview", "offer")
    for previous, target in (("applied", "hired"), ("hired", "interview"), ("applied", "applied")):
        with pytest.raises(AppError):
            check_transition(previous, target)


def test_unauthenticated_api_is_closed_without_database():
    client = TestClient(app)
    response = client.get("/api/v1/candidates")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.headers["cache-control"] == "no-store"


def test_openapi_and_health():
    client = TestClient(app)
    assert client.get("/api/v1/health").status_code == 200
    schema = client.get("/openapi.json").json()
    assert "/api/v1/proposals/{record_id}/approve" in schema["paths"]


def test_oversized_request_rejected_before_auth_or_parsing():
    response = TestClient(app).post("/api/v1/imports/preview", content=b"x" * (6 * 1024 * 1024 + 1))
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_password_whitespace_preserved():
    from app.schemas import Login, PasswordInput

    assert Login(email="test@example.com", password="  pass  ").password == "  pass  "
    assert (
        PasswordInput(current_password=" pass ", new_password="  long new password  ").new_password
        == "  long new password  "
    )


def test_commit_conflict_returns_error_before_success_is_sent():
    from unittest.mock import MagicMock

    from sqlalchemy.exc import IntegrityError

    from app.database import get_db
    from app.security import current_user

    def failing_transaction():
        from datetime import UTC, datetime

        db = MagicMock()

        def set_defaults(row):
            if hasattr(row, "title"):
                row.id = "job-id"
                row.created_at = datetime.now(UTC)
                row.version = 1
                row.archived = False

        db.add.side_effect = set_defaults
        yield db
        raise IntegrityError("test commit", {}, Exception("duplicate"))

    app.dependency_overrides[get_db] = failing_transaction
    app.dependency_overrides[current_user] = lambda: User(id="admin", org_id="org", role="admin")
    try:
        response = TestClient(app).post("/api/v1/jobs", json={"title": "Engineer"})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "conflict"
    finally:
        app.dependency_overrides.clear()
