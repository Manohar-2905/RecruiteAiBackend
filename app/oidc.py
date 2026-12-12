import base64
import hashlib
import hmac
import secrets
from datetime import timedelta
from functools import lru_cache
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import engine, get_db
from app.errors import AppError
from app.models import AuthSession, GoogleIdentity, OAuthFlow, User
from app.rate_limit import consume
from app.security import current_user, digest, issue_cookies, now

router = APIRouter(prefix="/auth/google", tags=["Google sign-in"])


def configured():
    cfg = settings()
    if not cfg.google_client_id or not cfg.google_client_secret:
        raise AppError(503, "google_unconfigured", "Google sign-in is not configured")
    return cfg


@lru_cache
def jwks():
    return jwt.PyJWKClient("https://www.googleapis.com/oauth2/v3/certs", cache_keys=True, timeout=10)


def verify_identity(token, nonce):
    cfg = configured()
    try:
        signing_key = jwks().get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=cfg.google_client_id,
            issuer=["https://accounts.google.com", "accounts.google.com"],
            options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce", "email"]},
        )
        if claims.get("email_verified") is not True or not hmac.compare_digest(
            str(claims.get("nonce", "")), nonce
        ):
            raise ValueError("invalid identity")
        if claims.get("azp", cfg.google_client_id) != cfg.google_client_id:
            raise ValueError("wrong authorized party")
        return claims
    except (jwt.PyJWTError, ValueError):
        raise AppError(401, "google_identity_invalid", "Google identity could not be verified") from None


def begin(request, db, session_id=None):
    cfg = configured()
    consume(f"google-start:{request.client.host if request.client else 'unknown'}", 20)
    state, browser, verifier, nonce = [secrets.token_urlsafe(32) for _ in range(4)]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    db.add(
        OAuthFlow(
            state_hash=digest(state),
            browser_hash=digest(browser),
            verifier=verifier,
            nonce=nonce,
            session_id=session_id,
            expires_at=now() + timedelta(minutes=5),
        )
    )
    response = RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?"
        + urlencode(
            {
                "client_id": cfg.google_client_id,
                "redirect_uri": cfg.google_redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "select_account",
            }
        ),
        status_code=303,
    )
    response.set_cookie(
        "oidc_browser",
        browser,
        max_age=300,
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="lax",
        path="/api/v1/auth/google",
    )
    return response


@router.get("/start")
def start(request: Request, db: Session = Depends(get_db, scope="function")):
    return begin(request, db)


@router.post("/link")
def link(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    response = begin(request, db, request.state.session_id)
    # Browser fetch cannot follow a cross-origin OAuth redirect. Return the URL while keeping the binding cookie.
    from fastapi.responses import JSONResponse

    result = JSONResponse({"url": response.headers["location"]})
    result.headers["set-cookie"] = response.headers["set-cookie"]
    return result


@router.get("/callback")
def callback(
    request: Request,
    state: str = Query("", max_length=200),
    code: str = Query("", max_length=4096),
    error: str = Query("", max_length=200),
):
    cfg = configured()
    consume(f"google-callback:{request.client.host if request.client else 'unknown'}", 30)
    # Consume flow in a separate transaction before contacting Google, including failed callbacks.
    with Session(engine(), expire_on_commit=False) as db, db.begin():
        flow = db.scalar(select(OAuthFlow).where(OAuthFlow.state_hash == digest(state)).with_for_update())
        if (
            not flow
            or flow.expires_at <= now()
            or not hmac.compare_digest(flow.browser_hash, digest(request.cookies.get("oidc_browser", "")))
        ):
            raise AppError(401, "oauth_state_invalid", "Google sign-in expired or browser binding is invalid")
        db.delete(flow)
    if error or not code:
        raise AppError(401, "google_cancelled", "Google sign-in was not completed")
    try:
        with httpx.Client(timeout=15) as client:
            response = client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": cfg.google_client_id,
                    "client_secret": cfg.google_client_secret,
                    "redirect_uri": cfg.google_redirect_uri,
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": flow.verifier,
                },
            )
            response.raise_for_status()
            claims = verify_identity(response.json()["id_token"], flow.nonce)
    except (httpx.HTTPError, KeyError, ValueError):
        raise AppError(
            503, "google_exchange_failed", "Google sign-in could not be completed; start again"
        ) from None
    with Session(engine(), expire_on_commit=False) as db, db.begin():
        identity = db.get(GoogleIdentity, claims["sub"])
        if flow.session_id:
            session = db.scalar(
                select(AuthSession).where(AuthSession.id == flow.session_id).with_for_update()
            )
            user = db.get(User, session.user_id) if session else None
            if not session or session.revoked or session.expires_at <= now() or not user or not user.active:
                raise AppError(401, "link_session_expired", "Sign in again before linking Google")
            if identity and identity.user_id != user.id:
                raise AppError(409, "identity_already_linked", "This Google identity is already linked")
            if not identity:
                db.add(GoogleIdentity(subject=claims["sub"], user_id=user.id))
            result = RedirectResponse(cfg.frontend_origin + "/settings", status_code=303)
        else:
            if not identity:
                # Email similarity never links identities or silently joins organizations.
                raise AppError(
                    403,
                    "identity_not_linked",
                    "Sign in with your organization password and link Google in Settings first",
                )
            user = db.get(User, identity.user_id)
            if not user or not user.active:
                raise AppError(401, "inactive_account", "This account is no longer active")
            session = AuthSession(user_id=user.id, expires_at=now() + timedelta(seconds=cfg.refresh_seconds))
            db.add(session)
            db.flush()
            result = RedirectResponse(cfg.frontend_origin, status_code=303)
            issue_cookies(result, db, user, session)
        result.delete_cookie("oidc_browser", path="/api/v1/auth/google")
        return result
