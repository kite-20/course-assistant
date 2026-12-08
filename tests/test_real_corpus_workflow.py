import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.main import create_app
from app.storage import Storage
from app.text_tasks import extract_page_text
from tests.pdf_factory import make_pdf
from tests.test_hybrid_backend import TestEmbedding, engine, seed
from tools.evaluate_hybrid import ingest
from tools.evaluate_local import retrieval_metrics, summarize, wilson


class FragmentedPage:
    def __init__(self, layout=None, broken=False):
        self.plain = "\n".join("条件变量不会像信号量一样对信号进行累计。" * 4)
        self.layout = layout if layout is not None else self.plain.replace("\n", "")
        self.broken = broken

    def extract_text(self, **kwargs):
        if kwargs:
            if self.broken:
                raise ValueError("unsupported layout")
            return self.layout
        return self.plain


def test_fragmented_pdf_recovers_lines_without_changing_glyphs():
    page = FragmentedPage()
    assert extract_page_text(page) == page.layout
    assert "\n" not in extract_page_text(page)


@pytest.mark.parametrize("page", [
    FragmentedPage(layout="条件变量会累计信号。"),
    FragmentedPage(broken=True),
])
def test_layout_must_not_drop_negation_or_hide_parser_failure(page):
    assert extract_page_text(page) == page.plain


def test_ordinary_pdf_never_switches_layout():
    class OrdinaryPage:
        def extract_text(self, **kwargs):
            assert not kwargs
            return "第一行：最多3次。\n第二行：不能重试。"
    assert extract_page_text(OrdinaryPage()) == "第一行：最多3次。\n第二行：不能重试。"


@pytest.mark.parametrize("mode", ["vector", "bm25", "rrf", "hybrid"])
def test_ablation_modes_keep_ranks_timings_and_course_boundary(engine, mode):
    seed(engine.storage, "c2", "d2", "CPU外部课程证据。")
    result = engine.search("c1", "CPU是什么？", mode)
    assert {source["course_id"] for source in result["sources"]} == {"c1"}
    assert result["sources"][0]["ranking"]["dense_rank"] == 1
    assert result["sources"][0]["ranking"]["bm25_rank"] == 1
    assert result["diagnostics"]["index_cache"] == "rebuilt"
    assert all(value >= 0 for value in result["diagnostics"]["stage_ms"].values())
    assert engine.search("c1", "CPU是什么？", mode)["diagnostics"]["index_cache"] == "memory"


def test_rrf_ablation_does_not_invoke_feature_or_neural_reranker(engine, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("RRF ablation must bypass reranking")
    monkeypatch.setattr("app.rag.engine.feature_rerank", forbidden)
    assert engine.search("c1", "CPU是什么？", "rrf")["sources"][0]["ranking"]["rrf_score"] > 0


def test_cold_restart_reports_database_reuse(engine):
    from app.rag.engine import HybridEngine
    engine.search("c1", "CPU是什么？")
    other = HybridEngine(engine.storage, engine.config, TestEmbedding())
    other.initialize()
    try:
        assert other.search("c1", "CPU是什么？")["diagnostics"]["index_cache"] == "database"
        assert other.embedding.calls == 1
    finally:
        other.close()


def test_empty_pages_are_preserved_without_becoming_searchable_evidence(tmp_path):
    pdf = tmp_path / "lesson.pdf"
    payload = make_pdf(["TEXT", "__IMAGE_ONLY__"])
    pdf.write_bytes(payload)
    suite = {"course_name": "blank-page-test", "documents": [{
        "filename": pdf.name, "path": pdf.name,
        "sha256": hashlib.sha256(payload).hexdigest(), "physical_pages": 2,
    }], "cases": []}
    storage = Storage(tmp_path / "data")
    storage.initialize()
    course = ingest(storage, suite, tmp_path / "suite.json")
    document = storage.query("SELECT * FROM documents WHERE course_id=?", (course,))[0]
    assert document["text_status"] == "PARTIAL"
    assert document["text_pages"] == 1 and document["text_empty_pages"] == 1
    assert [row["status"] for row in storage.query(
        "SELECT status FROM document_pages ORDER BY page_number")] == ["TEXT", "EMPTY"]


def test_evidence_metrics_penalize_wrong_page_negation_and_duplicate_chunks():
    gold = [{"filename": "a.pdf", "page_number": 2, "quote": "不能重试。"}]
    wrong = {"filename": "a.pdf", "page_number": 1, "text": "不能重试。"}
    correct = {**wrong, "page_number": 2}
    changed = {**correct, "text": "能重试。"}
    assert retrieval_metrics([wrong, changed], gold)["complete_hit"] is False
    result = retrieval_metrics([wrong, correct, correct], gold)
    assert result["reciprocal_rank"] == 0.5
    assert result["ndcg"] < 1
    assert result["fact_recall"] == 1
    assert retrieval_metrics([correct] * 5, gold)["ndcg"] == 1


def test_summary_does_not_count_failures_as_refusals():
    from tools.evaluate_local import MODES
    def row(answerable, status):
        return {
            "answerable": answerable, "answer_gold_covered": False,
            "answer": {"status": status},
            **{mode: {"seconds": .01, "complete_hit": False,
                      "fact_recall": 0, "reciprocal_rank": 0, "ndcg": 0} for mode in MODES},
        }
    result = summarize([row(False, "FAILED"), row(False, "INSUFFICIENT"), row(True, "FAILED")])
    assert result["answers"]["failed"] == 2
    assert result["answers"]["unanswerable_refused"] == 1
    assert result["answers"]["answerable_denominator"] == 1
    assert result["vector"]["denominator"] == 1
    assert result["vector"]["complete_hits_at_5"] == 0
    assert wilson(0, 0) == [0, 0]
    assert wilson(8, 10)[0] < .8 < wilson(8, 10)[1]


def test_history_outage_returns_actionable_503_and_rrf_api_works(tmp_path, monkeypatch):
    monkeypatch.setenv("COURSE_RETRIEVAL_MODE", "hybrid")
    app = create_app(tmp_path / "api")
    app.state.rag.embedding = TestEmbedding()
    with TestClient(app) as client:
        seed(app.state.storage)
        response = client.post("/api/rag/courses/c1/search", json={"question": "CPU是什么？", "mode": "rrf"})
        assert response.status_code == 200
        assert response.json()["diagnostics"]["reranker"] is None
        def unavailable(*args):
            raise OperationalError("select", {}, RuntimeError("unavailable"))
        monkeypatch.setattr(app.state.rag.repository, "history", unavailable)
        assert client.get("/api/rag/courses/c1/history").status_code == 503
        assert client.get("/api/rag/courses/other/history").status_code == 404
