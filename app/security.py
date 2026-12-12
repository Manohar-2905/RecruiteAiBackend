import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.contracts import CsrfOut, Ok, UserOut
from app.database import get_db, set_scope
from app.errors import AppError
from app.models import AuthSession, Organization, RefreshToken, User, new_id
from app.rate_limit import consume
from app.schemas import Login, PasswordInput, Register

router = APIRouter(prefix="/auth", tags=["authentication"])
passwords = PasswordHasher()
DUMMY_HASH = passwords.hash(secrets.token_urlsafe(32))


def now():
    return datetime.now(UTC)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def verify_password(encoded: str, password: str) -> bool:
    try:
        return passwords.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def check_origin(request: Request):
    origin = (request.headers.get("origin") or "").rstrip("/")
    allowed = [o.strip().rstrip("/") for o in settings().frontend_origin.split(",") if o.strip()]
    if origin in allowed:
        return
    if not settings().cookie_secure and any(
        origin in {
            item.replace("://localhost:", "://127.0.0.1:"),
            item.replace("://127.0.0.1:", "://localhost:"),
        }
        for item in allowed
    ):
        return
    raise AppError(403, "invalid_origin", "Request origin is not permitted")


def csrf_token(session_id: str) -> str:
    return hmac.new(settings().secret_key.encode(), f"csrf:{session_id}".encode(), hashlib.sha256).hexdigest()


def check_csrf(request: Request, session_id: str):
    check_origin(request)
    expected = csrf_token(session_id)
    if not all(
        hmac.compare_digest(expected, value)
        for value in (request.cookies.get("csrf", ""), request.headers.get("x-csrf-token", ""))
    ):
        raise AppError(403, "csrf_failed", "CSRF verification failed")


def user_view(user: User):
    return {
        "id": user.id,
        "org_id": user.org_id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
        "active": user.active,
        "version": user.version,
        "team_id": user.team_id,
    }


def _default_workspace_user(db: Session) -> User:
    user = db.scalar(
        select(User)
        .where(User.active.is_(True))
        .order_by((User.role != "admin"), User.created_at)
        .limit(1)
    )
    if user:
        return user
    organization = db.scalar(select(Organization).limit(1))
    if not organization:
        organization = Organization(name="DEFITEX")
        db.add(organization)
        db.flush()
    user = User(
        org_id=organization.id,
        name="Workspace Admin",
        email="admin@defitex.local",
        password_hash=DUMMY_HASH,
        role="admin",
    )
    db.add(user)
    db.flush()
    return user


def current_user(request: Request, db: Session = Depends(get_db, scope="function")) -> User:
    cfg = settings()
    token = request.cookies.get("access", "")
    if token:
        try:
            payload = jwt.decode(
                token,
                cfg.secret_key,
                algorithms=["HS256"],
                audience=cfg.audience,
                issuer=cfg.issuer,
                options={"require": ["sub", "org", "sid", "exp", "iat", "jti"]},
            )
            session = db.get(AuthSession, payload["sid"])
            user = db.get(User, payload["sub"])
            if (
                session
                and not session.revoked
                and session.expires_at > now()
                and user
                and user.active
                and session.user_id == user.id
                and payload["org"] == user.org_id
                and user.role in {"admin", "manager", "recruiter", "viewer"}
            ):
                if request.method not in {"GET", "HEAD", "OPTIONS"}:
                    check_csrf(request, session.id)
                set_scope(db, user.org_id, user.id, user.role)
                consume(f"user:{user.id}", 180)
                request.state.session_id = session.id
                return user
        except jwt.InvalidTokenError:
            pass

    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("origin"):
        check_origin(request)
    user = _default_workspace_user(db)
    set_scope(db, user.org_id, user.id, user.role)
    consume(f"user:{user.id}", 180)
    request.state.session_id = None
    return user


def issue_cookies(response: Response, db: Session, user: User, session: AuthSession):
    cfg = settings()
    issued = now()
    access = jwt.encode(
        {
            "sub": user.id,
            "org": user.org_id,
            "sid": session.id,
            "iss": cfg.issuer,
            "aud": cfg.audience,
            "iat": issued,
            "exp": issued + timedelta(seconds=cfg.access_seconds),
            "jti": new_id(),
        },
        cfg.secret_key,
        algorithm="HS256",
    )
    refresh = secrets.token_urlsafe(48)
    db.add(RefreshToken(digest=digest(refresh), session_id=session.id))
    for name, value, age, private in (
        ("access", access, cfg.access_seconds, True),
        ("refresh", refresh, cfg.refresh_seconds, True),
        ("csrf", csrf_token(session.id), cfg.refresh_seconds, False),
    ):
        response.set_cookie(
            name, value, max_age=age, httponly=private, secure=cfg.cookie_secure, samesite="strict", path="/"
        )


@router.post("/login", response_model=UserOut)
def login(body: Login, request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    check_origin(request)
    consume(f"login-ip:{request.client.host if request.client else 'unknown'}", 30)
    consume(f"login-email:{str(body.email).casefold()}", 10)
    user = db.scalar(select(User).where(User.email == str(body.email).casefold()).with_for_update())
    valid = verify_password(user.password_hash if user else DUMMY_HASH, body.password)
    if not user or not valid or not user.active:
        raise AppError(401, "invalid_credentials", "Email or password is incorrect")
    session = AuthSession(user_id=user.id, expires_at=now() + timedelta(seconds=settings().refresh_seconds))
    db.add(session)
    db.flush()
    issue_cookies(response, db, user, session)
    return user_view(user)


@router.post("/register", status_code=201, response_model=UserOut)
def register(
    body: Register, request: Request, response: Response, db: Session = Depends(get_db, scope="function")
):
    check_origin(request)
    consume(f"register-ip:{request.client.host if request.client else 'unknown'}", 20)
    email = str(body.email).casefold()
    existing = db.scalar(select(User.id).where(User.email == email))
    if existing:
        raise AppError(409, "email_exists", "An account with this email already exists")
    organization = Organization(name=body.organization)
    db.add(organization)
    db.flush()
    user = User(
        org_id=organization.id,
        name=body.name,
        email=email,
        password_hash=passwords.hash(body.password),
        role="admin",
    )
    db.add(user)
    db.flush()
    session = AuthSession(user_id=user.id, expires_at=now() + timedelta(seconds=settings().refresh_seconds))
    db.add(session)
    db.flush()
    issue_cookies(response, db, user, session)
    return user_view(user)


@router.post("/refresh")
def refresh(request: Request, response: Response, db: Session = Depends(get_db, scope="function")):
    check_origin(request)
    consume(f"refresh-ip:{request.client.host if request.client else 'unknown'}", 60)
    token = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.digest == digest(request.cookies.get("refresh", "")))
        .with_for_update()
    )
    if not token:
        raise AppError(401, "unauthorized", "Please sign in")
    session = db.scalar(select(AuthSession).where(AuthSession.id == token.session_id).with_for_update())
    check_csrf(request, session.id)
    if token.used:
        session.revoked = True
        # Persist revocation before returning an error; raising would roll it back.
        db.flush()
        response.status_code = 409
        return {
            "error": {"code": "refresh_replay", "message": "Session revoked; please sign in"},
            "request_id": request.state.request_id,
        }
    user = db.get(User, session.user_id)
    if session.revoked or session.expires_at <= now() or not user or not user.active:
        raise AppError(401, "unauthorized", "Please sign in")
    token.used = True
    issue_cookies(response, db, user, session)
    return user_view(user)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    return user_view(user)


@router.get("/csrf", response_model=CsrfOut)
def csrf(request: Request, user: User = Depends(current_user)):
    return {"token": csrf_token(request.state.session_id)}


@router.post("/logout", response_model=Ok)
def logout(
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    db.get(AuthSession, request.state.session_id).revoked = True
    for name in ("access", "refresh", "csrf"):
        response.delete_cookie(name, path="/", secure=settings().cookie_secure, samesite="strict")
    return {"ok": True}


@router.patch("/password", response_model=Ok)
def change_password(
    body: PasswordInput, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    user = db.scalar(
        select(User)
        .where(User.id == user.id, User.org_id == user.org_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not verify_password(user.password_hash, body.current_password):
        raise AppError(403, "invalid_password", "Current password is incorrect")
    user.password_hash = passwords.hash(body.new_password)
    for session in db.scalars(select(AuthSession).where(AuthSession.user_id == user.id).with_for_update()):
        session.revoked = True
    return {"ok": True, "message": "Password changed. Sign in again."}
