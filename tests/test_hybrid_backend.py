import asyncio
import hashlib
import json
import os
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.main import create_app
from app.mcp_server import ToolLimits, create_mcp
from app.rag.chunking import split_pages
from app.rag.config import RagConfig
from app.rag.engine import HybridEngine, RagBusy
from app.rag.ranking import expand_query, reciprocal_rank_fusion, sparse_rank
from app.rag.repository import KnowledgeRepository
from app.storage import Storage, utc_now
from app.retrieval import definition_subjects


class TestEmbedding:
    """Small explicit test vectors; never used by application or benchmark."""
    __test__ = False
    fingerprint = {"name": "test-vectors", "sha256": "fixed", "dimension": 3}

    def __init__(self):
        self.calls = 0

    def encode(self, texts, query=False):
        self.calls += 1
        values = []
        for text in texts:
            value = np.array([
                1.0 if "CPU" in text or "中央处理器" in text else 0.01,
                1.0 if "TCP" in text else 0.01,
                1.0 if "新版本" in text else 0.01,
            ], dtype="float32")
            values.append(value / np.linalg.norm(value))
        return np.array(values, dtype="float32")


def seed(storage, course="c1", document="d1", text="1.1 处理器\n中央处理器（CPU）是执行指令的部件。"):
    now = utc_now()
    storage.file_path(document).write_bytes(b"%PDF-test-source")
    with storage.connect() as db:
        db.execute("INSERT OR IGNORE INTO courses(id,name,created_at) VALUES(?,?,?)",
                   (course, "course-" + course, now))
        db.execute(
            """INSERT INTO documents(id,course_id,name,size_bytes,sha256,status,page_count,
               created_at,updated_at,text_status,text_run_id,text_pages,text_processed_pages)
               VALUES(?,?,?,16,?,'READY',1,?,?,'COMPLETE','run1',1,1)""",
            (document, course, document + ".pdf", document, now, now),
        )
        db.execute("INSERT INTO document_pages VALUES(?,1,'run1','TEXT',?,?,NULL,?)",
                   (document, text, hashlib.sha256(text.encode()).hexdigest(), now))


@pytest.fixture
def engine(tmp_path):
    storage = Storage(tmp_path / "library")
    storage.initialize()
    seed(storage)
    config = RagConfig(database_url="sqlite:///" + (tmp_path / "knowledge.sqlite3").as_posix())
    result = HybridEngine(storage, config, TestEmbedding())
    result.initialize()
    yield result
    result.close()


def test_rrf_fuses_ranks_without_comparing_raw_scores():
    order, scores = reciprocal_rank_fusion([["a", "b"], ["b", "c"]], 60)
    assert order[0] == "b"
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)


def test_abbreviation_and_formula_expansion_preserve_query():
    assert "中央处理器" in expand_query("CPU是什么？")
    assert "质能方程" in expand_query("E=mc²描述什么？")
    assert "central processing unit" not in expand_query("cpuinfo文件")
    assert "这是新词" == expand_query("这是新词")


def test_sparse_search_does_not_return_zero_overlap():
    assert sparse_rank([{"context": "", "text": "TCP", "chunk_id": "a"}], "完全无关", 5) == []


def test_chunk_offsets_recover_exact_source_and_sections():
    text = "1.1 中央处理器\n" + "CPU执行机器指令。\n" * 70 + "1.2 内存\n内存保存程序数据。"
    rows = [{"course_id": "c", "document_id": "d", "filename": "a.pdf", "page_count": 1,
             "page_number": 1, "run_id": "r", "text_hash": "h", "text": text}]
    chunks = split_pages(rows, 120, 20)
    assert len(chunks) > 5
    assert len({chunk["chunk_id"] for chunk in chunks}) == len(chunks)
    for chunk in chunks:
        assert chunk["text"] == text[chunk["offset"]:chunk["offset"] + len(chunk["text"])]
        assert len(chunk["text"]) <= 120
    assert chunks[-1]["section"] == "1.2 内存"


def test_heading_only_sections_never_become_evidence():
    rows = [{"course_id": "c", "document_id": "d", "filename": "a.pdf", "page_count": 1,
             "page_number": 1, "run_id": "r", "text_hash": "h",
             "text": "第1章 处理器\n1.1 定义\nCPU是执行指令的部件。"}]
    chunks = split_pages(rows)
    assert len(chunks) == 1
    assert "CPU是" in chunks[0]["text"]


def test_definition_subject_excludes_trailing_locative_phrase():
    assert definition_subjects("进程在资源管理中是什么单位？") == ["进程"]


@pytest.mark.parametrize("mode", ["vector", "bm25", "hybrid"])
def test_course_isolation_for_every_retriever(engine, mode):
    seed(engine.storage, "c2", "d2", "1.1 外部资料\nCPU不属于第一门课程。")
    result = engine.search("c1", "CPU是什么？", mode)
    assert result["sources"]
    assert {source["document_id"] for source in result["sources"]} == {"d1"}
    assert result["sources"][0]["page_number"] == 1
    assert "/file#page=1" in result["sources"][0]["url"]


def test_invalid_course_cannot_read_search_or_history(engine):
    with pytest.raises(LookupError):
        engine.search("other", "CPU是什么？")


def test_reextraction_rebuilds_index_and_removes_old_evidence(engine):
    first = engine.search("c1", "CPU是什么？")
    text = "1.1 新版本\n新版本的CPU是演示条目。"
    with engine.storage.connect() as db:
        db.execute("UPDATE documents SET text_run_id='run2' WHERE id='d1'")
        db.execute("UPDATE document_pages SET run_id='run2',text=?,text_hash='changed' WHERE document_id='d1'",
                   (text,))
    second = engine.search("c1", "新版本CPU是什么？")
    assert first["revision"] != second["revision"]
    assert all(source["run_id"] == "run2" for source in second["sources"])
    assert all("执行指令" not in source["text"] for source in second["sources"])


def test_missing_pdf_removes_indexed_sources(engine):
    assert engine.search("c1", "CPU是什么？")["sources"]
    engine.storage.file_path("d1").unlink()
    assert not engine.search("c1", "CPU是什么？")["sources"]


def test_restart_reuses_persisted_embeddings(engine):
    first = engine.search("c1", "CPU是什么？")
    embedding = TestEmbedding()
    other = HybridEngine(engine.storage, engine.config, embedding)
    other.initialize()
    try:
        second = other.search("c1", "CPU是什么？")
        assert embedding.calls == 1  # Query only, not corpus encoding.
        assert first["sources"] == second["sources"]
    finally:
        other.close()


def test_repository_transaction_rolls_back_failed_snapshot(engine):
    engine.search("c1", "CPU是什么？")
    before = engine.repository.load("c1")
    sources = [row["payload"] for row in before[1]]
    with pytest.raises(IntegrityError):
        engine.repository.replace("c1", "bad", {}, sources * 2, [[1, 0, 0]] * 2)
    assert engine.repository.load("c1") == before


def test_search_concurrency_is_bounded(engine):
    assert engine.slots.acquire(False)
    assert engine.slots.acquire(False)
    try:
        with pytest.raises(RagBusy):
            engine.search("c1", "CPU是什么？")
    finally:
        engine.slots.release()
        engine.slots.release()


def test_api_validation_history_and_hybrid_default(tmp_path, monkeypatch):
    monkeypatch.setenv("COURSE_RETRIEVAL_MODE", "hybrid")
    app = create_app(tmp_path / "api")
    app.state.rag.embedding = TestEmbedding()
    with TestClient(app) as client:
        seed(app.state.storage)
        path = "/api/rag/courses/c1/search"
        assert client.post(path, json={"question": "CPU是什么？", "top_k": True}).status_code == 422
        assert client.post(path, json={"question": "CPU是什么？", "mode": "oops"}).status_code == 422
        assert client.post(path, json={"question": "CPU是什么？", "extra": 1}).status_code == 422
        result = client.post(path, json={"question": "CPU是什么？"}).json()
        assert result["diagnostics"]["retriever"] == "faiss-bm25-rrf-v1"
        assert client.get("/api/health").json()["retrieval"] == "hybrid"
        assert len(client.get("/api/rag/courses/c1/history").json()["items"]) == 1
        assert client.get("/api/rag/courses/c2/history").status_code == 404
        assert client.get("/api/rag/status").json()["storage"] == "sqlite"


def test_mcp_rate_limit_timeout_and_semaphore_cleanup():
    async def scenario():
        limits = ToolLimits(concurrency=1, calls=2, timeout=0.03)
        with pytest.raises(ValueError, match="超时"):
            async with limits.invocation("slow"):
                await asyncio.sleep(0.1)
        assert limits.active == 0 and limits.semaphore._value == 1
        async with limits.invocation("second"):
            pass
        with pytest.raises(ValueError, match="次数"):
            async with limits.invocation("third"):
                pass
    asyncio.run(scenario())


def test_mcp_rejects_unbounded_or_deadlocked_configuration():
    with pytest.raises(ValueError):
        ToolLimits(concurrency=0)
    with pytest.raises(ValueError):
        ToolLimits(timeout=0)


def test_benchmark_has_fixed_evidence_for_80_plus_20_cases():
    from tools.evaluate_hybrid import validate_suite
    suite = json.loads((Path(__file__).resolve().parents[1] / "benchmark/suite.json").read_text(encoding="utf-8"))
    validate_suite(suite)
    assert len(suite["documents"]) == 20
    assert len(suite["cases"]) == 100
    assert sum(case["answerable"] for case in suite["cases"]) == 80
    suite["cases"][0]["gold"] = []
    with pytest.raises(ValueError):
        validate_suite(suite)


def test_mcp_concurrent_work_never_exceeds_limit():
    async def scenario():
        limits = ToolLimits(concurrency=2, calls=10, timeout=1)
        maximum = 0
        async def call():
            nonlocal maximum
            async with limits.invocation("parallel"):
                maximum = max(maximum, limits.active)
                await asyncio.sleep(0.01)
        await asyncio.gather(*(call() for _ in range(6)))
        assert maximum == 2 and limits.active == 0
    asyncio.run(scenario())


def test_mcp_rejects_remote_backend():
    with pytest.raises(ValueError):
        create_mcp("https://example.com")


def test_mcp_sdk_discovers_tools_and_validates_before_http():
    async def scenario():
        server = create_mcp()
        tools = await server.list_tools()
        names = {tool.name for tool in tools}
        assert names == {"list_courses", "search_course", "ask_course", "get_question", "generate_exercises"}
        with pytest.raises(Exception):
            await server.call_tool("search_course", {"course_id": "../", "question": "CPU是什么？"})
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_URL"), reason="Set TEST_POSTGRES_URL for a dedicated PostgreSQL database")
def test_real_postgres_repository_round_trip():
    repository = KnowledgeRepository(os.environ["TEST_POSTGRES_URL"])
    repository.initialize()
    course = "pytest-" + hashlib.sha256(str(time.time_ns()).encode()).hexdigest()[:20]
    repository.replace(course, "revision1", {"sha256": "weights"}, [], [])
    assert repository.load(course)[0]["revision"] == "revision1"
    identity = repository.record(course, "question", "hybrid", {"sources": []}, 0.1)
    assert repository.history(course)[0]["id"] == identity
    repository.close()
