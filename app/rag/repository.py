"""PostgreSQL in deployment, SQLite for an independent local installation."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON, Column, Float, Integer, MetaData, String, Table, Text,
    create_engine, delete, insert, select,
)

metadata = MetaData()
snapshots = Table(
    "rag_snapshots", metadata,
    Column("course_id", String(64), primary_key=True),
    Column("revision", String(64), nullable=False),
    Column("embedding", JSON, nullable=False),
    Column("created_at", String(64), nullable=False),
)
chunks = Table(
    "rag_chunks", metadata,
    Column("id", String(64), primary_key=True),
    Column("course_id", String(64), index=True, nullable=False),
    Column("document_id", String(64), index=True, nullable=False),
    Column("page_number", Integer, nullable=False),
    Column("text", Text, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("vector", JSON, nullable=False),
)
turns = Table(
    "rag_turns", metadata,
    Column("id", String(64), primary_key=True),
    Column("course_id", String(64), index=True, nullable=False),
    Column("question", Text, nullable=False),
    Column("mode", String(24), nullable=False),
    Column("result", JSON, nullable=False),
    Column("seconds", Float, nullable=False),
    Column("created_at", String(64), nullable=False),
)


class KnowledgeRepository:
    def __init__(self, url):
        options = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            options["connect_args"] = {"check_same_thread": False, "timeout": 20}
        self.engine = create_engine(url, **options)

    def initialize(self):
        metadata.create_all(self.engine)

    def load(self, course_id):
        with self.engine.connect() as db:
            snapshot = db.execute(
                select(snapshots).where(snapshots.c.course_id == course_id)
            ).mappings().first()
            if snapshot is None:
                return None
            rows = db.execute(
                select(chunks).where(chunks.c.course_id == course_id).order_by(chunks.c.id)
            ).mappings().all()
            ordered = sorted((dict(row) for row in rows), key=lambda row: (
                row["document_id"], row["page_number"], row["payload"]["offset"],
            ))
            return dict(snapshot), ordered

    def replace(self, course_id, revision, embedding, sources, vectors):
        if len(sources) != len(vectors):
            raise ValueError("Chunk/vector count mismatch")
        with self.engine.begin() as db:
            db.execute(delete(chunks).where(chunks.c.course_id == course_id))
            db.execute(delete(snapshots).where(snapshots.c.course_id == course_id))
            db.execute(insert(snapshots).values(
                course_id=course_id, revision=revision, embedding=embedding,
                created_at=datetime.now(timezone.utc).isoformat(),
            ))
            if sources:
                db.execute(insert(chunks), [
                    {"id": source["chunk_id"], "course_id": course_id,
                     "document_id": source["document_id"],
                     "page_number": source["page_number"], "text": source["text"],
                     "payload": source, "vector": vector}
                    for source, vector in zip(sources, vectors)
                ])

    def record(self, course_id, question, mode, result, seconds):
        turn_id = uuid.uuid4().hex
        with self.engine.begin() as db:
            db.execute(insert(turns).values(
                id=turn_id, course_id=course_id, question=question, mode=mode,
                result=result, seconds=seconds,
                created_at=datetime.now(timezone.utc).isoformat(),
            ))
        return turn_id

    def history(self, course_id, limit=30):
        with self.engine.connect() as db:
            return [dict(row) for row in db.execute(
                select(turns).where(turns.c.course_id == course_id)
                .order_by(turns.c.created_at.desc()).limit(limit)
            ).mappings()]

    def close(self):
        self.engine.dispose()
