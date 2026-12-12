import math

from sqlalchemy import select

from app.config import settings
from app.documents import document_filter
from app.errors import AppError
from app.models import Chunk, Document


def embedding_key(cfg):
    return cfg.google_api_key if cfg.embedding_provider == "google" else cfg.openai_api_key


def require_vector_config():
    cfg = settings()
    if not all((embedding_key(cfg), cfg.embedding_model, cfg.pinecone_api_key, cfg.pinecone_index)):
        raise AppError(
            503,
            "vector_unconfigured",
            "Configure embeddings and Pinecone to enable indexing and document search",
        )
    return cfg


class VectorAdapter:
    def __init__(self, index_name=None, deletion_only=False):
        from pinecone import Pinecone

        cfg = settings() if deletion_only else require_vector_config()
        if not cfg.pinecone_api_key:
            raise AppError(503, "vector_unconfigured", "Pinecone credentials required for cleanup")
        self.cfg = cfg
        self.client = Pinecone(api_key=cfg.pinecone_api_key)
        configured_index = index_name or cfg.pinecone_index
        if ".pinecone.io" in configured_index:
            # Existing installations may store the data-plane host rather than the index name.
            host = configured_index.removeprefix("https://").removeprefix("http://").rstrip("/")
            info = next(
                (
                    item
                    for item in self.client.list_indexes()
                    if item.host.removeprefix("https://").removeprefix("http://").rstrip("/") == host
                ),
                None,
            )
            if info is None:
                raise AppError(
                    503, "index_not_found", "Configured Pinecone host does not match an available index"
                )
        else:
            info = self.client.describe_index(configured_index)
        schema = getattr(info, "schema", None)
        fields = getattr(schema, "fields", {})
        dense_fields = [
            (name, field) for name, field in fields.items() if getattr(field, "dimension", None) is not None
        ]
        self.vector_field = dense_fields[0][0] if len(dense_fields) == 1 else None
        vector_spec = dense_fields[0][1] if self.vector_field else info
        if not deletion_only and (
            getattr(vector_spec, "dimension", None) != cfg.embedding_dimensions
            or str(getattr(vector_spec, "metric", "")) != "cosine"
        ):
            raise AppError(
                503, "index_mismatch", "Pinecone index must match configured dimensions and cosine metric"
            )
        self.index = self.client.Index(host=info.host)
        if deletion_only:
            return
        if cfg.embedding_provider == "google":
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            self.embeddings = GoogleGenerativeAIEmbeddings(
                google_api_key=cfg.google_api_key,
                model=cfg.embedding_model,
                output_dimensionality=cfg.embedding_dimensions,
                vertexai=False,
                client_args={"http_options": {"timeout": int(cfg.provider_timeout * 1000)}},
            )
        else:
            from langchain_openai import OpenAIEmbeddings

            self.embeddings = OpenAIEmbeddings(
                api_key=cfg.openai_api_key,
                model=cfg.embedding_model,
                dimensions=cfg.embedding_dimensions,
                request_timeout=cfg.provider_timeout,
                max_retries=0,
                check_embedding_ctx_length=False,
            )

    def validate_vectors(self, vectors):
        if any(
            len(vector) != self.cfg.embedding_dimensions or not all(math.isfinite(x) for x in vector)
            for vector in vectors
        ):
            raise AppError(503, "invalid_embeddings", "Embedding provider returned an incompatible vector")

    def upsert(self, org_id, document_id, chunks):
        for offset in range(0, len(chunks), 50):
            batch = chunks[offset : offset + 50]
            vectors = self.embeddings.embed_documents([chunk.text for chunk in batch])
            self.validate_vectors(vectors)
            if len(vectors) != len(batch):
                raise AppError(503, "invalid_embeddings", "Embedding provider returned an incomplete batch")
            if self.vector_field:
                self.index.documents.upsert(
                    namespace=org_id,
                    documents=[
                        {"_id": chunk.id, self.vector_field: vector, "document_id": document_id}
                        for chunk, vector in zip(batch, vectors, strict=True)
                    ],
                    timeout=self.cfg.provider_timeout,
                )
                continue
            self.index.upsert(
                namespace=org_id,
                vectors=[
                    {"id": chunk.id, "values": vector, "metadata": {"document_id": document_id}}
                    for chunk, vector in zip(batch, vectors, strict=True)
                ],
                timeout=self.cfg.provider_timeout,
            )

    def delete(self, org_id, document_id):
        if self.vector_field:
            self.index.documents.delete(
                namespace=org_id,
                filter={"document_id": {"$eq": document_id}},
                timeout=self.cfg.provider_timeout,
            )
            return
        self.index.delete(
            namespace=org_id, filter={"document_id": {"$eq": document_id}}, timeout=self.cfg.provider_timeout
        )

    def query(self, org_id, ids, query, top_k):
        vector = self.embeddings.embed_query(query)
        self.validate_vectors([vector])
        if self.vector_field:
            from pinecone import DenseVectorQuery

            return self.index.documents.search(
                namespace=org_id,
                score_by=[DenseVectorQuery(field=self.vector_field, values=vector)],
                top_k=top_k,
                filter={"document_id": {"$in": ids}},
                include_fields=["document_id"],
                timeout=self.cfg.provider_timeout,
            ).matches
        return self.index.query(
            namespace=org_id,
            vector=vector,
            top_k=top_k,
            filter={"document_id": {"$in": ids}},
            include_metadata=True,
            timeout=self.cfg.provider_timeout,
        ).matches


def retrieve(db, user, query, top_k=5, adapter=None, document_id=None):
    cfg = require_vector_config()
    ids = list(
        db.scalars(
            select(Document.id).where(
                document_filter(user),
                Document.id == document_id if document_id else True,
                Document.index_status == "indexed",
                Document.embedding_model == cfg.embedding_model,
                Document.embedding_dimensions == cfg.embedding_dimensions,
                Document.index_name == cfg.pinecone_index,
            )
        )
    )
    if not ids:
        return []
    try:
        adapter = adapter or VectorAdapter()
        hits = []
        for offset in range(0, len(ids), 500):
            hits.extend(adapter.query(user.org_id, ids[offset : offset + 500], query, top_k))
        hits = sorted(hits, key=lambda hit: hit.score, reverse=True)[:top_k]
        result = []
        for hit in hits:
            if hit.score < cfg.retrieval_threshold:
                continue
            # Vector metadata is never an authorization source. Hydrate under current relational permissions.
            record = db.execute(
                select(Chunk, Document)
                .join(Document, (Chunk.document_id == Document.id) & (Chunk.org_id == Document.org_id))
                .where(
                    Chunk.id == hit.id,
                    Chunk.org_id == user.org_id,
                    Document.id.in_(ids),
                    document_filter(user),
                )
            ).first()
            if record:
                chunk, document = record
                result.append(
                    {
                        "chunk_id": chunk.id,
                        "document_id": document.id,
                        "title": document.title,
                        "page": chunk.page,
                        "text": chunk.text,
                        "score": hit.score,
                    }
                )
        return result
    except AppError:
        raise
    except Exception:
        raise AppError(503, "retrieval_unavailable", "Document search is temporarily unavailable") from None
