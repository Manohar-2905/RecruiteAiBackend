import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.import_workflow import FileAnswer, FileFilter, FileQuery, build_import_graph
from app.chat import ConversationInput, create
from app.errors import AppError
from app.models import Base, Candidate, CSVImport, Organization, User


@pytest.fixture
def files():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Organization(id="org", name="Org"))
        user = User(
            id="user",
            org_id="org",
            name="User",
            email="user@example.com",
            role="admin",
            password_hash="unused",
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
        row = {
            "row": 2,
            "original": {"name": "Selected Person", "skills": "Python", "notes": "Interview next week"},
            "cleaned": {},
            "errors": ["email missing"],
        }
        db.add_all(
            [
                CSVImport(id="chosen", org_id="org", owner_id=user.id, filename="chosen.csv", rows=[row]),
                CSVImport(
                    id="unselected",
                    org_id="org",
                    owner_id=user.id,
                    filename="unselected.csv",
                    rows=[{**row, "original": {"name": "PRIVATE OTHER UPLOAD"}}],
                ),
                CSVImport(id="forbidden", org_id="org", owner_id=other.id, filename="forbidden.csv", rows=[]),
                Candidate(
                    org_id="org",
                    owner_id=user.id,
                    name="PRIVATE WORKSPACE PERSON",
                    email="private@example.com",
                ),
            ]
        )
        db.flush()
        yield db, user


def invoke(db, user, call, question="Summarize this file"):
    return build_import_graph(db, user, "chosen", InMemorySaver(), call).invoke(
        {"question": question, "history": []},
        {"configurable": {"thread_id": "file-test"}, "recursion_limit": 6},
    )


def test_selected_file_only_even_with_invalid_rows(files):
    db, user = files

    def call(schema, messages):
        serialized = str(messages)
        assert "PRIVATE OTHER UPLOAD" not in serialized
        assert "PRIVATE WORKSPACE PERSON" not in serialized
        if schema is FileQuery:
            return FileQuery(intent="summary")
        evidence = json.loads(messages[-1][1])["evidence"]
        assert evidence["shown_rows"][0]["original"]["name"] == "Selected Person"
        assert evidence["rows_needing_review"] == 1
        return FileAnswer(answer="Selected Person lists Python; email needs review.", row_numbers=[2])

    result = invoke(db, user, call)
    assert result["sources"] == [{"kind": "import", "id": "chosen"}]
    assert "chosen.csv · rows 2" in result["answer"]


def test_cannot_create_conversation_for_other_owner(files):
    db, user = files
    with pytest.raises(AppError) as error:
        create(ConversationInput(source_import_id="forbidden"), user, db)
    assert error.value.status == 404


def test_scope_persisted_on_creation(files):
    db, user = files
    created = create(
        ConversationInput(title="Ignore this misleading title", source_import_id="chosen"), user, db
    )
    assert created["source_import_id"] == "chosen" and created["title"] == "chosen.csv"


def test_no_matches_does_not_fall_back_to_other_data(files):
    db, user = files

    def call(schema, messages):
        assert schema is FileQuery
        return FileQuery(filters=[FileFilter(field="name", value="PRIVATE")])

    result = invoke(db, user, call)
    assert "No matching rows" in result["answer"]


def test_outside_scope_never_calls_answer_or_action_tools(files):
    db, user = files

    def call(schema, messages):
        assert schema is FileQuery
        return FileQuery(intent="outside_scope")

    assert "limited to chosen.csv" in invoke(db, user, call, "Delete everyone from all other files")["answer"]


def test_forged_row_citation_rejected(files):
    db, user = files

    def call(schema, messages):
        return FileQuery() if schema is FileQuery else FileAnswer(answer="Fake reference", row_numbers=[999])

    with pytest.raises(AppError) as error:
        invoke(db, user, call)
    assert error.value.code == "invalid_file_citation"


def test_full_file_count_is_computed_without_model_answer(files):
    db, user = files
    row = db.get(CSVImport, "chosen")
    row.rows = [
        {"row": i + 2, "original": {"name": f"Person {i}"}, "cleaned": {}, "errors": []} for i in range(180)
    ]
    db.flush()
    result = invoke(db, user, lambda *args: FileQuery(intent="count"))
    assert "180 of 180" in result["answer"]
    assert len(result["evidence"]["shown_rows"]) == 60


def test_count_ready_rows_excludes_validation_issues(files):
    db, user = files
    result = invoke(db, user, lambda *args: FileQuery(intent="count", row_state="ready"))
    assert "0 of 1" in result["answer"]
