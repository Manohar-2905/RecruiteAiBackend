"""Opt-in local integration check. Creates and removes a synthetic policy and chat."""

import httpx
import pymupdf
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import engine, set_scope


def main():
    client = httpx.Client(base_url="http://127.0.0.1:8000/api/v1", timeout=90)
    response = client.get("/auth/me")
    response.raise_for_status()
    identity = response.json()
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Synthetic test policy: Employees receive 18 days of annual leave per year.")
    data = pdf.tobytes()
    pdf.close()
    doc_id = chat_id = None
    try:
        response = client.post(
            "/documents",
            data={"title": "Synthetic validation policy", "visibility": "private"},
            files={"file": ("validation.pdf", data, "application/pdf")},
        )
        response.raise_for_status()
        doc_id = response.json()["id"]
        print("Policy upload: passed")
        response = client.post("/conversations", json={"source_document_id": doc_id})
        response.raise_for_status()
        chat_id = response.json()["id"]
        response = client.post(
            f"/conversations/{chat_id}/messages",
            json={"content": "How many days of annual leave does this policy provide?"},
        )
        response.raise_for_status()
        answer = response.json()["message"]
        assert "18" in answer["content"]
        assert answer["citations"][0]["document_id"] == doc_id
        print("Live policy LLM answer and page citation: passed")
        with Session(engine()) as db, db.begin():
            set_scope(db, identity["org_id"], identity["id"], identity["role"])
            assert (
                db.scalar(
                    text("SELECT count(*) FROM checkpoints WHERE split_part(thread_id, ':', 3)=:id"),
                    {"id": chat_id},
                )
                > 0
            )
        client.delete(f"/conversations/{chat_id}").raise_for_status()
        with Session(engine()) as db, db.begin():
            set_scope(db, identity["org_id"], identity["id"], identity["role"])
            for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                assert (
                    db.scalar(
                        text(f"SELECT count(*) FROM {table} WHERE split_part(thread_id, ':', 3)=:id"),
                        {"id": chat_id},
                    )
                    == 0
                )
        print("PostgreSQL checkpoint erasure: passed")
    finally:
        if chat_id:
            client.delete(f"/conversations/{chat_id}")
        if doc_id:
            response = client.request("DELETE", f"/documents/{doc_id}", json={"expected_version": 1})
            response.raise_for_status()
            print("Policy content deletion: passed")
        client.close()


if __name__ == "__main__":
    main()
