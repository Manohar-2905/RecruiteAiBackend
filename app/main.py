import uuid

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.exceptions import HTTPException

from app.body_limit import BodyLimitMiddleware
from app.chat import router as chat_router
from app.config import settings
from app.csv_imports import router as imports_router
from app.database import engine
from app.documents import router as documents_router
from app.errors import AppError
from app.management import router as management_router
from app.oidc import router as oidc_router
from app.recruitment import router as recruitment_router
from app.security import current_user
from app.security import router as auth_router


def create_app():
    app = FastAPI(title="DEFITEX RecruitAI", version="0.1.0")
    cfg = settings()
    origins = [o.strip().rstrip("/") for o in cfg.frontend_origin.split(",") if o.strip()]
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    def error_response(request, status, code, message):
        return JSONResponse(
            status_code=status,
            content={"error": {"code": code, "message": message}, "request_id": request.state.request_id},
        )

    @app.exception_handler(AppError)
    async def application_error(request: Request, exc: AppError):
        return error_response(request, exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Never reflect password fields or uploaded candidate data in diagnostics.
        return error_response(request, 422, "validation_error", "Check the supplied fields and try again")

    @app.exception_handler(IntegrityError)
    async def conflict_error(request: Request, exc: IntegrityError):
        return error_response(request, 409, "conflict", "A duplicate or conflicting record exists")

    @app.exception_handler(OperationalError)
    async def database_error(request: Request, exc: OperationalError):
        return error_response(request, 503, "database_unavailable", "The database is unavailable")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return error_response(request, exc.status_code, "http_error", str(exc.detail))

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok", "service": "DEFITEX RecruitAI"}

    @app.get("/api/v1/ready")
    def ready():
        with engine().connect() as connection:
            connection.execute(text("SELECT 1"))
        return {"status": "ready"}

    @app.get("/api/v1/capabilities")
    def capabilities(user=Depends(current_user)):
        return {
            "recruitment": True,
            "csv_imports": True,
            "approvals": True,
            "assistant": bool(
                (cfg.openai_api_key and cfg.openai_model) or (cfg.google_api_key and cfg.google_model)
            ),
            "google_sign_in": bool(cfg.google_client_id and cfg.google_client_secret),
        }

    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(recruitment_router, prefix="/api/v1")
    app.include_router(imports_router, prefix="/api/v1")
    for router in (chat_router, management_router, oidc_router, documents_router):
        app.include_router(router, prefix="/api/v1")
    return app


app = create_app()
