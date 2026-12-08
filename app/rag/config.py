import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RagConfig:
    database_url: str
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_revision: str | None = None
    local_files_only: bool = False
    reranker_model: str | None = None
    chunk_size: int = 560
    chunk_overlap: int = 60
    recall_k: int = 24
    rrf_k: int = 60
    min_similarity: float = 0.48
    max_chunks: int = 20000

    @classmethod
    def from_env(cls, data_dir):
        default_db = "sqlite:///" + (Path(data_dir) / "knowledge.sqlite3").as_posix()
        return cls(
            database_url=os.getenv("RAG_DATABASE_URL", default_db),
            embedding_model=os.getenv("RAG_EMBEDDING_MODEL", cls.embedding_model),
            embedding_revision=os.getenv("RAG_EMBEDDING_REVISION") or None,
            local_files_only=os.getenv("RAG_LOCAL_FILES_ONLY", "0") == "1",
            reranker_model=os.getenv("RAG_RERANKER_MODEL") or None,
            min_similarity=float(os.getenv("RAG_MIN_SIMILARITY", "0.48")),
        )
