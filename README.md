# DEFITEX RecruitAI — Backend

FastAPI + PostgreSQL + LangGraph REST API for DEFITEX RecruitAI.

## Architecture

![DEFITEX RecruitAI Architecture](./docs/architecture.png)

## Tech Stack

- **Python 3.12+** + **FastAPI** + **Uvicorn**
- **SQLAlchemy 2** + **Alembic** + **PostgreSQL** (`psycopg`, Row-Level Security)
- **LangGraph** (`PostgresSaver` checkpoints) + **OpenAI** / **Google Gemini** (with deterministic local fallback)
- **Pydantic v2** + **pytest** + **Ruff**

## Project Structure

```text
backend/
├── app/
│   ├── ai/              # LangGraph workflow, provider fallback, Postgres checkpoints
│   ├── main.py          # FastAPI app, CORS, middleware, /health & /ready
│   ├── config.py        # Pydantic settings (.env)
│   ├── database.py      # SQLAlchemy engine & PostgreSQL RLS scope
│   ├── models.py        # ORM models
│   ├── schemas.py       # Request validation schemas
│   ├── contracts.py     # Response schemas
│   ├── recruitment.py   # Candidates, jobs, applications, proposals/approvals
│   ├── csv_imports.py   # CSV parsing, header aliases, preview & confirm
│   ├── chat.py          # Conversations, messages, HITL resume, chat history delete
│   ├── management.py    # Directory, profile, job assignments
│   ├── security.py      # Workspace context & origin/CSRF checks
│   ├── oidc.py          # Google OAuth sign-in
│   └── maintenance.py   # Checkpoints setup & retention cleanup CLI
├── migrations/          # Alembic migrations
├── tests/               # Backend test suite
├── pyproject.toml       # Project & dependency metadata (uv)
├── requirements.txt     # Dependencies for Render pip builds
├── alembic.ini
└── .env.example
```

## Environment Variables

Copy [.env.example](.env.example) to `.env` and configure:

- `DATABASE_URL`: Restricted PostgreSQL runtime role (`postgresql+psycopg://recruitai_runtime:...@.../neondb?sslmode=require`, without `SUPERUSER` or `BYPASSRLS`)
- `MIGRATION_DATABASE_URL`: Database owner URL for Alembic migrations (`postgresql+psycopg://...`)
- `SECRET_KEY`: Random string of at least 32 characters
- `FRONTEND_ORIGIN`: Allowed frontend origin (`http://localhost:5173` locally, or your Vercel URL in production)
- `COOKIE_SECURE`: `false` for local HTTP, `true` for HTTPS production
- `OPENAI_API_KEY` / `OPENAI_MODEL` & `GOOGLE_API_KEY` / `GOOGLE_MODEL`: Optional LLM keys (falls back to Gemini if OpenAI fails, and to deterministic local retrieval if both are unavailable)

## Local Development

```powershell
cd backend
uv sync --python 3.12 --extra test
uv run alembic upgrade head
uv run python -m app.maintenance checkpoints
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

After running migrations on a fresh database, apply the `recruitai_runtime` grants from [SETUP.md](../docs/SETUP.md#L26-L33) as the database owner.

- API Docs: `http://127.0.0.1:8000/docs`
- Health Check: `http://127.0.0.1:8000/api/v1/health`
- Readiness Check: `http://127.0.0.1:8000/api/v1/ready`

## Checks & Tests

```powershell
uv run pytest -q
uv run ruff check app migrations
uv run python -m compileall -q app migrations
```

## Deploying to Render

1. Set **Root Directory** to `backend`.
2. **Build Command**: `pip install -r requirements.txt && alembic upgrade head && python -m app.maintenance checkpoints`
3. **Start Command**: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
4. **Health Check Path**: `/api/v1/health`

See [DEPLOY.md](../DEPLOY.md) for the full Render + Vercel deployment guide.
