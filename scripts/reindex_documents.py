"""Reindex owned documents in the configured index using the current embedding model."""

from fastapi import BackgroundTasks
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import engine, set_scope
from app.documents import queue_index
from app.maintenance import process_vectors
from app.models import Document, User


def main():
    cfg = settings()
    with Session(engine()) as db:
        identities = [(u.id, u.org_id, u.role) for u in db.scalars(select(User))]
    queued = 0
    for uid, org, role in identities:
        if role == "viewer":
            continue
        with Session(engine()) as db, db.begin():
            set_scope(db, org, uid, role)
            user = db.get(User, uid)
            documents = list(
                db.scalars(
                    select(Document).where(
                        Document.org_id == org,
                        Document.owner_id == uid,
                        Document.archived.is_(False),
                        Document.index_name == cfg.pinecone_index,
                    )
                )
            )
            for document in documents:
                queue_index(document.id, BackgroundTasks(), user, db)
                queued += 1
        process_vectors(uid)
    print(f"Queued {queued} documents for {cfg.embedding_provider} embeddings.")
    statuses = {}
    for uid, org, role in identities:
        with Session(engine()) as db, db.begin():
            set_scope(db, org, uid, role)
            for status in db.scalars(
                select(Document.index_status).where(
                    Document.org_id == org,
                    Document.owner_id == uid,
                    Document.archived.is_(False),
                    Document.index_name == cfg.pinecone_index,
                )
            ):
                statuses[status] = statuses.get(status, 0) + 1
    print("Document indexing status:", statuses)
    if statuses.get("failed") or statuses.get("queued"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
