import hashlib
import uuid
from typing import Literal

import pymupdf
from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Response, UploadFile
from pydantic import Field
from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.contracts import CitationOut, DocumentOut, GrantsOut, Ok, Page, QueueOut, TaskOut
from app.database import get_db
from app.errors import AppError, missing
from app.models import Chunk, Document, DocumentGrant, User, VectorTask
from app.policy import check_version, writable
from app.recruitment import audit, page_result, serialize
from app.schemas import VersionInput
from app.security import current_user

router = APIRouter(prefix="/documents", tags=["documents"])
PDF_LIMIT = 5 * 1024 * 1024


def document_filter(user, include_deleted=False):
    scope = and_(
        Document.org_id == user.org_id,
        or_(
            Document.owner_id == user.id,
            Document.visibility == "organization",
            exists().where(
                DocumentGrant.org_id == user.org_id,
                DocumentGrant.document_id == Document.id,
                DocumentGrant.user_id == user.id,
            ),
        ),
    )
    return scope if include_deleted else and_(scope, Document.archived.is_(False))


def get_document(db, user, record_id, manage=False, lock=False):
    statement = select(Document).where(Document.id == record_id, document_filter(user))
    row = db.scalar(statement.with_for_update() if lock else statement)
    if not row:
        raise missing()
    if manage:
        writable(user)
        if row.owner_id != user.id and not (
            row.visibility == "organization" and user.role in {"admin", "manager"}
        ):
            raise missing()
    return row


def document_view(row):
    return {key: value for key, value in serialize(row).items() if key != "content"}


def extract_pdf(content: bytes):
    if len(content) > PDF_LIMIT:
        raise AppError(413, "pdf_too_large", "PDF limit is 5 MiB")
    if not content.startswith(b"%PDF-"):
        raise AppError(422, "invalid_pdf", "Upload a valid PDF file")
    try:
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise AppError(422, "encrypted_pdf", "Password-protected PDFs are not supported")
            if not 1 <= pdf.page_count <= 200:
                raise AppError(413, "pdf_page_limit", "PDF must contain between 1 and 200 pages")
            pages = []
            size = 0
            for index, page in enumerate(pdf):
                text = page.get_text("text").strip()
                size += len(text)
                if size > 500000:
                    raise AppError(413, "pdf_text_limit", "PDF extracted text exceeds 500,000 characters")
                if text:
                    pages.append((index + 1, text))
            if not pages:
                raise AppError(422, "scanned_pdf", "This PDF has no extractable text. OCR is not supported")
            return pdf.page_count, pages
    except AppError:
        raise
    except (RuntimeError, ValueError) as exc:
        raise AppError(422, "invalid_pdf", "PDF cannot be read") from exc


def chunks_for(record_id, pages):
    for page, text in pages:
        for offset in range(0, len(text), 1000):
            piece = text[offset : offset + 1200]
            yield {
                "id": str(uuid.uuid5(uuid.UUID(record_id), f"{page}:{offset}")),
                "page": page,
                "text": piece,
                "sha256": hashlib.sha256(piece.encode()).hexdigest(),
            }


@router.post("", status_code=201, response_model=DocumentOut)
def upload(
    file: UploadFile,
    background_tasks: BackgroundTasks,
    use_ai: bool = Form(False),
    title: str = Form(min_length=1, max_length=200),
    visibility: Literal["private", "organization"] = Form("private"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    writable(user)
    content = file.file.read(PDF_LIMIT + 1)
    from app.ingestion import extract_file

    extracted = extract_file(content, file.filename or "document.pdf", use_ai=use_ai)
    count, pages = extracted["count"], extracted["pages"]
    cfg = settings()
    row = Document(
        org_id=user.org_id,
        owner_id=user.id,
        title=title.strip(),
        visibility=visibility,
        content=content,
        file_type=extracted["extension"],
        mime_type=extracted["mime"],
        ingestion={
            "warnings": extracted["warnings"],
            "steps": extracted["steps"] + ["Stored text and chunks in PostgreSQL"],
        },
        sha256=hashlib.sha256(content).hexdigest(),
        page_count=count,
        embedding_model=cfg.embedding_model,
        embedding_dimensions=cfg.embedding_dimensions,
        index_name=cfg.pinecone_index,
    )
    if not row.title:
        raise AppError(422, "invalid_title", "Enter a document title")
    db.add(row)
    db.flush()
    db.add_all(
        [Chunk(org_id=user.org_id, document_id=row.id, **chunk) for chunk in chunks_for(row.id, pages)]
    )
    from app.vector_store import embedding_key

    if pages and embedding_key(cfg) and cfg.pinecone_api_key and cfg.pinecone_index and cfg.embedding_model:
        db.add(VectorTask(org_id=user.org_id, document_id=row.id, operation="upsert"))
        row.index_status = "queued"
        from app.maintenance import process_vectors

        background_tasks.add_task(process_vectors, user.id)
    audit(db, user, "document.uploaded", row.id)
    return document_view(row)


@router.get("", response_model=Page[DocumentOut])
def documents(
    q: str = Query("", max_length=160),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    from sqlalchemy import func

    statement = select(Document).where(document_filter(user), Document.title.icontains(q, autoescape=True))
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = db.scalars(
        statement.order_by(Document.created_at.desc(), Document.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return {
        "items": [document_view(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


class SearchHit(CitationOut):
    score: float


@router.get("/search", response_model=list[SearchHit])
def semantic_search(
    q: str = Query(min_length=1, max_length=2000),
    limit: int = Query(10, ge=1, le=50),
    document_id: str | None = Query(None),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    from app.vector_store import retrieve

    if not q.strip():
        raise AppError(422, "empty_search", "Enter a question or search phrase")
    if document_id:
        get_document(db, user, document_id)
    return retrieve(db, user, q.strip(), top_k=limit, document_id=document_id)


@router.get("/{record_id}/download")
def download(
    record_id: str, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    row = get_document(db, user, record_id)
    return Response(
        row.content,
        media_type=row.mime_type,
        headers={"Content-Disposition": f'attachment; filename="{row.id}.{row.file_type}"'},
    )


@router.get("/{record_id}/chunks/{chunk_id}", response_model=CitationOut)
def citation(
    record_id: str,
    chunk_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    row = get_document(db, user, record_id)
    chunk = db.scalar(
        select(Chunk).where(Chunk.id == chunk_id, Chunk.document_id == row.id, Chunk.org_id == user.org_id)
    )
    if not chunk:
        raise missing()
    return {
        "document_id": row.id,
        "chunk_id": chunk.id,
        "title": row.title,
        "page": chunk.page,
        "text": chunk.text,
    }


class GrantsInput(VersionInput):
    user_ids: list[str] = Field(max_length=100)
    visibility: Literal["private", "organization"]


@router.get("/{record_id}/grants", response_model=GrantsOut)
def grants(
    record_id: str, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")
):
    row = get_document(db, user, record_id, manage=True)
    return {
        "user_ids": list(
            db.scalars(
                select(DocumentGrant.user_id).where(
                    DocumentGrant.org_id == user.org_id, DocumentGrant.document_id == row.id
                )
            )
        ),
        "version": row.version,
        "visibility": row.visibility,
    }


@router.put("/{record_id}/grants", response_model=DocumentOut)
def grant(
    record_id: str,
    body: GrantsInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    row = get_document(db, user, record_id, manage=True, lock=True)
    check_version(row, body.expected_version)
    ids = set(body.user_ids)
    found = set(
        db.scalars(select(User.id).where(User.org_id == user.org_id, User.active.is_(True), User.id.in_(ids)))
    )
    if found != ids:
        raise missing()
    db.execute(
        delete(DocumentGrant).where(DocumentGrant.org_id == user.org_id, DocumentGrant.document_id == row.id)
    )
    db.add_all([DocumentGrant(org_id=user.org_id, document_id=row.id, user_id=uid) for uid in ids])
    row.visibility = body.visibility
    row.version += 1
    audit(db, user, "document.permissions_updated", row.id)
    return document_view(row)


@router.delete("/{record_id}", response_model=Ok)
def remove(
    record_id: str,
    background_tasks: BackgroundTasks,
    body: VersionInput,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    row = get_document(db, user, record_id, manage=True, lock=True)
    check_version(row, body.expected_version)
    from app.cleanup import erase_source_chats

    erase_source_chats(db, user, "document", row.id)
    db.execute(delete(Chunk).where(Chunk.org_id == user.org_id, Chunk.document_id == row.id))
    if not row.index_name and not row.cloudinary_public_id:
        db.execute(
            delete(VectorTask).where(VectorTask.org_id == user.org_id, VectorTask.document_id == row.id)
        )
        db.execute(
            delete(DocumentGrant).where(
                DocumentGrant.org_id == user.org_id, DocumentGrant.document_id == row.id
            )
        )
        db.delete(row)
        audit(db, user, "document.deleted", row.id)
        return {"ok": True, "message": "Document, stored content and related chats permanently deleted."}
    row.content = None
    row.ingestion = {}
    row.title = "Deleted document"
    row.storage_url = None
    row.archived = True
    row.version += 1
    db.add(VectorTask(org_id=user.org_id, document_id=row.id, operation="delete"))
    from app.maintenance import process_vectors

    background_tasks.add_task(process_vectors, row.owner_id)
    audit(db, user, "document.deleted", row.id)
    return {
        "ok": True,
        "message": "File content and related chats deleted. External storage cleanup is queued for the maintenance worker.",
    }


@router.post("/{record_id}/index", status_code=202, response_model=QueueOut)
def queue_index(
    record_id: str,
    background_tasks: BackgroundTasks,
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    from app.vector_store import require_vector_config

    cfg = require_vector_config()
    row = get_document(db, user, record_id, manage=True, lock=True)
    if row.index_name and row.index_name != cfg.pinecone_index:
        raise AppError(
            409,
            "embedding_configuration_changed",
            "Document uses a different Pinecone index; restore its index configuration before reindexing",
        )
    # Reindexing in the same index overwrites stable chunk IDs. Hide old-model
    # vectors from search until the entire replacement has succeeded.
    row.embedding_model = cfg.embedding_model
    row.embedding_dimensions = cfg.embedding_dimensions
    row.index_name = cfg.pinecone_index
    task = db.scalar(
        select(VectorTask).where(
            VectorTask.org_id == user.org_id,
            VectorTask.document_id == row.id,
            VectorTask.operation == "upsert",
            VectorTask.status == "pending",
        )
    )
    if not task:
        task = VectorTask(org_id=user.org_id, document_id=row.id, operation="upsert")
        db.add(task)
    row.index_status = "queued"
    db.flush()
    from app.maintenance import process_vectors

    background_tasks.add_task(process_vectors, row.owner_id)
    return {"task_id": task.id, "status": "queued"}


@router.get("/{record_id}/tasks", response_model=Page[TaskOut])
def tasks(
    record_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: User = Depends(current_user),
    db: Session = Depends(get_db, scope="function"),
):
    get_document(db, user, record_id, manage=True)
    return page_result(
        db,
        select(VectorTask)
        .where(VectorTask.org_id == user.org_id, VectorTask.document_id == record_id)
        .order_by(VectorTask.created_at.desc()),
        page,
        page_size,
    )
