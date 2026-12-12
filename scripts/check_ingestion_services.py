"""Explicit, synthetic-data live check; does not write application records or print secrets."""

from pydantic import BaseModel
from sqlalchemy import text

from app.ai.provider import structured
from app.database import engine
from app.vector_store import VectorAdapter


class Reply(BaseModel):
    result: str


def main():
    with engine().connect() as connection:
        print(
            "database:",
            "connected" if connection.execute(text("SELECT 1")).scalar_one() == 1 else "unexpected",
        )
        print(
            "ingestion_column:",
            bool(
                connection.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns WHERE table_name='documents' AND column_name='ingestion'"
                    )
                ).scalar()
            ),
        )
    try:
        reply = structured(Reply, [("human", "Return result as ok. This is a synthetic connectivity test.")])
        print("structured_model:", "passed" if reply.result.lower() == "ok" else "unexpected response")
    except Exception as exc:
        print("structured_model:", getattr(exc, "code", type(exc).__name__))
    try:
        adapter = VectorAdapter()
        vector = adapter.embeddings.embed_query("Synthetic recruitment policy test")
        adapter.validate_vectors([vector])
        print("embedding_and_index:", "passed", "dimensions:", len(vector))
    except Exception as exc:
        print("embedding_and_index:", getattr(exc, "code", type(exc).__name__))


if __name__ == "__main__":
    main()
