"""Local maintenance commands: checkpoints, vectors and authentication retention."""

import argparse
from datetime import timedelta

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.ai.checkpoints import connection_url
from app.config import settings
from app.database import engine
from app.models import AuthSession, OAuthFlow, RateBucket, RefreshToken
from app.security import now


def setup_checkpoints():
    cfg = settings()
    if not cfg.migration_database_url:
        raise SystemExit("MIGRATION_DATABASE_URL is required")
    with psycopg.connect(connection_url(cfg.migration_database_url), autocommit=True) as connection:
        PostgresSaver(connection).setup()
        scope = "split_part(thread_id, ':', 1) = current_setting('app.org_id', true) AND split_part(thread_id, ':', 2) = current_setting('app.user_id', true)"
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            connection.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            connection.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            connection.execute(f"DROP POLICY IF EXISTS owner_scope ON {table}")
            connection.execute(f"CREATE POLICY owner_scope ON {table} USING ({scope}) WITH CHECK ({scope})")
    print("Checkpoint schema and owner policies installed; grant runtime table privileges")


def cleanup():
    with Session(engine()) as db, db.begin():
        old = select(AuthSession.id).where(AuthSession.expires_at < now() - timedelta(days=7))
        db.execute(delete(RefreshToken).where(RefreshToken.session_id.in_(old)))
        db.execute(delete(OAuthFlow).where(OAuthFlow.expires_at < now()))
        db.execute(delete(AuthSession).where(AuthSession.expires_at < now() - timedelta(days=7)))
        db.execute(delete(RateBucket).where(RateBucket.window < int(now().timestamp()) // 60 - 1440))
    print("Expired authentication data and rate counters removed")


def process_vectors(owner_id=None):
    """Retry durable indexing/deletion tasks. Never log provider errors or file content."""
    import hashlib
    import time

    import httpx

    from app.database import set_scope
    from app.models import Chunk, Document, DocumentGrant, User, VectorTask
    from app.vector_store import VectorAdapter

    with Session(engine()) as discovery:
        users = (
            list(discovery.scalars(select(User).where(User.id == owner_id)))
            if owner_id
            else list(discovery.scalars(select(User)))
        )
        identities = [(u.id, u.org_id, u.role) for u in users]
    for uid, org, role in identities:
        with Session(engine()) as db, db.begin():
            set_scope(db, org, uid, role)
            documents = list(
                db.scalars(
                    select(Document)
                    .where(Document.org_id == org, Document.owner_id == uid)
                    .with_for_update(skip_locked=True)
                )
            )
            for document in documents:
                tasks = list(
                    db.scalars(
                        select(VectorTask).where(
                            VectorTask.org_id == org,
                            VectorTask.document_id == document.id,
                            VectorTask.status == "pending",
                        )
                    )
                )
                if not tasks:
                    continue
                try:
                    if document.archived:
                        if document.index_name:
                            try:
                                VectorAdapter(document.index_name, deletion_only=True).delete(
                                    org, document.id
                                )
                            except Exception as exc:
                                if (
                                    getattr(exc, "status", None) != 404
                                    and getattr(exc, "status_code", None) != 404
                                ):
                                    raise
                        if document.cloudinary_public_id:
                            cfg = settings()
                            if not all(
                                (cfg.cloudinary_cloud_name, cfg.cloudinary_api_key, cfg.cloudinary_api_secret)
                            ):
                                raise ValueError("storage_unconfigured")
                            stamp = str(int(time.time()))
                            signed = f"invalidate=true&public_id={document.cloudinary_public_id}&timestamp={stamp}{cfg.cloudinary_api_secret}"
                            response = httpx.post(
                                f"https://api.cloudinary.com/v1_1/{cfg.cloudinary_cloud_name}/{document.cloudinary_resource_type or 'raw'}/destroy",
                                data={
                                    "public_id": document.cloudinary_public_id,
                                    "timestamp": stamp,
                                    "invalidate": "true",
                                    "api_key": cfg.cloudinary_api_key,
                                    "signature": hashlib.sha1(signed.encode()).hexdigest(),
                                },
                                timeout=cfg.provider_timeout,
                            )
                            response.raise_for_status()
                            if response.json().get("result") not in {"ok", "not found"}:
                                raise ValueError("storage_delete_failed")
                        db.execute(
                            delete(VectorTask).where(
                                VectorTask.org_id == org, VectorTask.document_id == document.id
                            )
                        )
                        db.execute(
                            delete(DocumentGrant).where(
                                DocumentGrant.org_id == org, DocumentGrant.document_id == document.id
                            )
                        )
                        db.execute(delete(Chunk).where(Chunk.org_id == org, Chunk.document_id == document.id))
                        db.delete(document)
                    else:
                        chunks = list(
                            db.scalars(
                                select(Chunk).where(Chunk.org_id == org, Chunk.document_id == document.id)
                            )
                        )
                        adapter = VectorAdapter(document.index_name)
                        if document.index_name != adapter.cfg.pinecone_index:
                            raise ValueError("index_configuration_changed")
                        adapter.upsert(org, document.id, chunks)
                        document.embedding_model = adapter.cfg.embedding_model
                        document.embedding_dimensions = adapter.cfg.embedding_dimensions
                        document.index_status = "indexed"
                        for task in tasks:
                            task.status = "complete"
                            task.error = None
                except Exception:
                    for task in tasks:
                        task.attempts += 1
                        task.error = (
                            "external_cleanup_unavailable" if document.archived else "indexing_unavailable"
                        )
                    if not document.archived:
                        document.index_status = "failed"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["checkpoints", "cleanup", "vectors"])
    args = parser.parse_args()
    if args.command == "checkpoints":
        setup_checkpoints()
    elif args.command == "vectors":
        process_vectors()
    else:
        cleanup()


if __name__ == "__main__":
    main()
