import json
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.ai.scoped_workflow import JobQuery, ScopedAnswer, build_scoped_graph
from app.chat import ConversationInput, create, remove_conversation
from app.csv_imports import delete_import
from app.documents import remove
from app.errors import AppError
from app.models import (
    Application,
    Base,
    Candidate,
    Chunk,
    Conversation,
    CSVImport,
    Document,
    DocumentGrant,
    Job,
    JobAssignment,
    Message,
    Organization,
    Proposal,
    StageHistory,
    User,
    VectorTask,
)
from app.recruitment import DecisionInput, decide_application, delete_job, move_stage
from app.schemas import VersionInput
from app.security import now


@pytest.fixture
def workspace():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Organization(id="org", name="Test"))
        user = User(
            id="u", org_id="org", name="User", email="u@example.com", role="admin", password_hash="unused"
        )
        other = User(
            id="other",
            org_id="org",
            name="Other",
            email="other@example.com",
            role="admin",
            password_hash="unused",
        )
        db.add_all([user, other])
        db.flush()
        for key, owner, content in [
            ("policy", "u", "Annual leave allowance is 18 days."),
            ("secret", "other", "SECRET POLICY"),
        ]:
            db.add(
                Document(
                    id=key,
                    org_id="org",
                    owner_id=owner,
                    title=key,
                    visibility="private",
                    content=b"pdf",
                    sha256="hash",
                    page_count=1,
                )
            )
            db.add(
                Chunk(id=f"chunk-{key}", org_id="org", document_id=key, page=1, text=content, sha256="hash")
            )
        db.add(
            Job(
                id="job",
                org_id="org",
                title="Developer",
                rounds=[{"name": "Coding", "type": "Technical"}, {"name": "People", "type": "HR"}],
            )
        )
        db.add(Candidate(id="candidate", org_id="org", owner_id="u", name="Applicant", email="a@example.com"))
        db.flush()
        db.add(
            Application(
                id="application",
                org_id="org",
                candidate_id="candidate",
                job_id="job",
                stage="screening",
                rounds_snapshot=db.get(Job, "job").rounds,
            )
        )
        db.flush()
        yield db, user


def test_policy_scope_and_citations(workspace):
    db, user = workspace
    row = create(ConversationInput(source_document_id="policy"), user, db)
    conversation = db.get(Conversation, row["id"])

    def call(schema, messages):
        assert "SECRET POLICY" not in str(messages)
        assert "Applicant" not in str(messages)
        return ScopedAnswer(
            answer="The policy provides 18 days of annual leave.", evidence_ids=["chunk-policy"]
        )

    result = build_scoped_graph(db, user, conversation, call=call).invoke(
        {"question": "What is the leave allowance?"}
    )
    assert result["citations"][0]["page"] == 1
    assert result["sources"] == [{"kind": "document", "id": "policy"}]


def test_scope_authorization_and_exclusivity(workspace):
    db, user = workspace
    with pytest.raises(AppError):
        create(ConversationInput(source_document_id="secret"), user, db)
    with pytest.raises(AppError):
        create(ConversationInput(source_document_id="policy", source_job_id="job"), user, db)


def test_job_scope_excludes_other_jobs(workspace):
    db, user = workspace
    db.add(Job(id="otherjob", org_id="org", title="SECRET JOB"))
    db.flush()
    row = create(ConversationInput(source_job_id="job"), user, db)

    def call(schema, messages):
        if schema is JobQuery:
            return JobQuery()
        data = json.loads(messages[-1]["content"])
        assert data["evidence"][0]["total_applicants"] == 1
        assert "SECRET JOB" not in str(messages)
        return ScopedAnswer(answer="One applicant.", evidence_ids=["job"])

    build_scoped_graph(db, user, db.get(Conversation, row["id"]), call=call).invoke(
        {"question": "How many applicants?"}
    )


def test_job_filtered_count_is_not_limited_to_display_sample(workspace):
    db, user = workspace
    for i in range(65):
        candidate = Candidate(
            org_id="org",
            owner_id=user.id,
            name=f"Python {i}",
            email=f"python{i}@example.com",
            skills="Python",
        )
        db.add(candidate)
        db.flush()
        db.add(Application(org_id="org", candidate_id=candidate.id, job_id="job"))
    db.flush()
    row = create(ConversationInput(source_job_id="job"), user, db)

    def call(schema, messages):
        if schema is JobQuery:
            return JobQuery(skill="Python")
        evidence = json.loads(messages[-1]["content"])["evidence"]
        assert evidence[0]["matching_applicants"] == 65
        assert evidence[0]["total_applicants"] == 66
        assert len(evidence) == 61
        return ScopedAnswer(answer="65 applicants list Python.", evidence_ids=["job"])

    build_scoped_graph(db, user, db.get(Conversation, row["id"]), call=call).invoke(
        {"question": "How many applicants list Python?"}
    )


def test_policy_rejects_citations_from_another_file(workspace):
    db, user = workspace
    row = create(ConversationInput(source_document_id="policy"), user, db)
    with pytest.raises(AppError):
        build_scoped_graph(
            db,
            user,
            db.get(Conversation, row["id"]),
            call=lambda *_: ScopedAnswer(answer="Unsupported", evidence_ids=["chunk-secret"]),
        ).invoke({"question": "Leave?"})


def test_round_progression_versions_and_rejection(workspace):
    db, user = workspace
    application = db.get(Application, "application")

    def advance():
        decide_application(
            application.id, DecisionInput(expected_version=application.version, decision="advance"), user, db
        )
        db.flush()

    advance()
    assert (application.stage, application.round_index) == ("interview", 1)
    with pytest.raises(AppError):
        move_stage(db, user, application, "offer")
    advance()
    assert application.round_index == 2
    with pytest.raises(AppError):
        decide_application(application.id, DecisionInput(expected_version=1, decision="advance"), user, db)
    advance()
    assert application.stage == "offer"
    decide_application(
        application.id, DecisionInput(expected_version=application.version, decision="reject"), user, db
    )
    assert application.stage == "rejected"
    with pytest.raises(AppError):
        advance()


def test_delete_chat_removes_messages(workspace):
    db, user = workspace
    row = create(ConversationInput(), user, db)
    db.add(Message(org_id="org", conversation_id=row["id"], role="user", content="Delete me"))
    db.flush()
    remove_conversation(row["id"], user, db)
    assert db.scalar(select(Message)) is None
    assert db.get(Conversation, row["id"]) is None


def test_delete_import_removes_scoped_chat_but_keeps_candidate(workspace):
    db, user = workspace
    db.add(CSVImport(id="file", org_id="org", owner_id="u", filename="file.xlsx", rows=[]))
    db.flush()
    row = create(ConversationInput(source_import_id="file"), user, db)
    delete_import("file", user, db)
    db.flush()
    assert db.get(CSVImport, "file") is None
    assert db.get(Conversation, row["id"]) is None
    assert db.get(Candidate, "candidate") is not None


def test_delete_document_removes_text_and_chat_immediately(workspace):
    db, user = workspace
    row = create(ConversationInput(source_document_id="policy"), user, db)
    remove("policy", BackgroundTasks(), VersionInput(expected_version=1), user, db)
    db.flush()
    assert db.get(Document, "policy") is None
    assert db.scalar(select(Chunk).where(Chunk.document_id == "policy")) is None
    assert db.get(Conversation, row["id"]) is None
    assert db.get(Document, "secret").content == b"pdf"


def test_delete_job_removes_dependencies_for_all_owners(workspace):
    db, user = workspace
    other = db.get(User, "other")
    chat = create(ConversationInput(source_job_id="job"), other, db)
    db.add(Message(org_id="org", conversation_id=chat["id"], role="user", content="Job details"))
    db.add(JobAssignment(org_id="org", job_id="job", user_id="other"))
    db.add(StageHistory(org_id="org", application_id="application", actor_id="other", stage="screening"))
    db.add(
        Proposal(
            org_id="org",
            owner_id="other",
            application_id="application",
            candidate_name="Applicant",
            job_title="Developer",
            expires_at=now(),
        )
    )
    db.add(Job(id="unrelated", org_id="org", title="Keep me"))
    db.flush()
    delete_job("job", VersionInput(expected_version=1), user, db)
    db.flush()
    for model in (Application, StageHistory, JobAssignment, Proposal, Message, Conversation):
        assert db.scalar(select(model)) is None
    assert db.get(Job, "job") is None
    assert db.get(Job, "unrelated") is not None
    assert db.get(Candidate, "candidate") is not None


def test_delete_job_rejects_stale_version_and_unauthorized_role(workspace):
    db, user = workspace
    with pytest.raises(AppError):
        delete_job("job", VersionInput(expected_version=2), user, db)
    user.role = "recruiter"
    with pytest.raises(AppError):
        delete_job("job", VersionInput(expected_version=1), user, db)
    assert db.get(Job, "job") is not None
    assert db.get(Application, "application") is not None


@pytest.mark.parametrize("file_type", ["pdf", "xlsx"])
def test_delete_local_document_removes_database_records(workspace, file_type):
    db, user = workspace
    db.get(Document, "policy").file_type = file_type
    db.add(DocumentGrant(org_id="org", document_id="policy", user_id="other"))
    db.add(VectorTask(org_id="org", document_id="policy", operation="upsert", status="complete"))
    db.flush()
    remove("policy", BackgroundTasks(), VersionInput(expected_version=1), user, db)
    db.flush()
    assert db.get(Document, "policy") is None
    assert db.scalar(select(DocumentGrant)) is None
    assert db.scalar(select(VectorTask)) is None


def test_external_document_retains_cleanup_task_until_storage_deleted(workspace):
    db, user = workspace
    db.get(Document, "policy").index_name = "external-index"
    background = BackgroundTasks()
    remove("policy", background, VersionInput(expected_version=1), user, db)
    db.flush()
    row = db.get(Document, "policy")
    assert row.archived and row.content is None
    assert db.scalar(select(VectorTask)).operation == "delete"
    assert len(background.tasks) == 1


def test_semantic_search_enforces_selected_document_and_permissions(workspace, monkeypatch):
    from app import vector_store
    from app.documents import semantic_search

    db, user = workspace
    cfg = SimpleNamespace(
        embedding_model="test", embedding_dimensions=3, pinecone_index="test-index", retrieval_threshold=0.5
    )
    monkeypatch.setattr(vector_store, "require_vector_config", lambda: cfg)
    for doc in db.scalars(select(Document)):
        doc.index_status = "indexed"
        doc.embedding_model = "test"
        doc.embedding_dimensions = 3
        doc.index_name = "test-index"
    db.add(
        Document(
            id="public",
            org_id="org",
            owner_id="u",
            title="Other document",
            visibility="organization",
            sha256="hash",
            page_count=1,
            index_status="indexed",
            embedding_model="test",
            embedding_dimensions=3,
            index_name="test-index",
        )
    )
    db.flush()
    db.add(
        Chunk(
            id="chunk-public",
            org_id="org",
            document_id="public",
            page=1,
            text="Unrelated document",
            sha256="hash",
        )
    )
    db.flush()

    class Adapter:
        def query(self, org, ids, query, top_k):
            assert org == "org" and ids == ["policy"]
            assert query == "time off allowance"
            return [
                SimpleNamespace(id=key, score=0.9) for key in ["chunk-secret", "chunk-public", "chunk-policy"]
            ]

    monkeypatch.setattr(vector_store, "VectorAdapter", Adapter)
    hits = semantic_search(" time off allowance ", 10, "policy", user, db)
    assert [hit["chunk_id"] for hit in hits] == ["chunk-policy"]
    assert hits[0]["page"] == 1
    with pytest.raises(AppError):
        semantic_search("leave", 10, "secret", user, db)
    with pytest.raises(AppError):
        semantic_search("  ", 10, None, user, db)


@pytest.mark.parametrize("host", ["example.svc.pinecone.io", "https://example.svc.pinecone.io"])
def test_vector_adapter_accepts_configured_host(monkeypatch, host):
    import pinecone

    from app import vector_store

    info = SimpleNamespace(host=host, dimension=3, metric="cosine")
    cfg = SimpleNamespace(pinecone_api_key="test", pinecone_index="https://example.svc.pinecone.io")

    class Client:
        def __init__(self, **kwargs):
            pass

        def list_indexes(self):
            return [info]

        def Index(self, host):
            assert host == info.host
            return "connected"

    monkeypatch.setattr(vector_store, "settings", lambda: cfg)
    monkeypatch.setattr(pinecone, "Pinecone", Client)
    assert vector_store.VectorAdapter(deletion_only=True).index == "connected"


def test_google_embedding_config_does_not_require_openai(monkeypatch):
    from app import vector_store

    cfg = SimpleNamespace(
        embedding_provider="google",
        google_api_key="test-google",
        openai_api_key="",
        embedding_model="gemini-embedding-001",
        pinecone_api_key="test-pinecone",
        pinecone_index="test",
    )
    monkeypatch.setattr(vector_store, "settings", lambda: cfg)
    assert vector_store.require_vector_config() is cfg
    cfg.google_api_key = ""
    with pytest.raises(AppError):
        vector_store.require_vector_config()


def test_reindex_existing_document_with_gemini(workspace, monkeypatch):
    from app import vector_store
    from app.documents import queue_index

    db, user = workspace
    document = db.get(Document, "policy")
    document.embedding_model = "text-embedding-3-small"
    document.index_name = "test"
    document.index_status = "failed"
    cfg = SimpleNamespace(
        embedding_model="gemini-embedding-001", embedding_dimensions=1536, pinecone_index="test"
    )
    monkeypatch.setattr(vector_store, "require_vector_config", lambda: cfg)
    queue_index(document.id, BackgroundTasks(), user, db)
    assert document.embedding_model == "gemini-embedding-001"
    assert document.index_status == "queued"
    assert db.scalar(select(VectorTask)).operation == "upsert"


def test_document_schema_vector_operations_keep_tenant_and_source_filters():
    from unittest.mock import Mock

    from app.vector_store import VectorAdapter

    adapter = VectorAdapter.__new__(VectorAdapter)
    adapter.cfg = SimpleNamespace(embedding_dimensions=3, provider_timeout=20)
    adapter.vector_field = "embedding"
    adapter.index = Mock()
    adapter.embeddings = Mock()
    adapter.embeddings.embed_documents.return_value = [[1.0, 0.0, 0.0]]
    adapter.embeddings.embed_query.return_value = [1.0, 0.0, 0.0]
    adapter.upsert("tenant", "document", [SimpleNamespace(id="chunk", text="Policy")])
    adapter.index.documents.upsert.assert_called_once_with(
        namespace="tenant",
        documents=[{"_id": "chunk", "embedding": [1.0, 0.0, 0.0], "document_id": "document"}],
        timeout=20,
    )
    adapter.query("tenant", ["document"], "time off", 5)
    kwargs = adapter.index.documents.search.call_args.kwargs
    assert kwargs["namespace"] == "tenant"
    assert kwargs["filter"] == {"document_id": {"$in": ["document"]}}
    adapter.delete("tenant", "document")
    adapter.index.documents.delete.assert_called_once_with(
        namespace="tenant",
        filter={"document_id": {"$eq": "document"}},
        timeout=20,
    )
