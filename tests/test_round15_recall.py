import hashlib

import pytest

from app import independent_retrieval as independent
from app.local_model import AnswerValidationError
from app.qa import validate_answer
from app.retrieval import retrieve
from tools.evaluate_round5 import corpus


def replace_page(db, doc, page, text, run=None):
    db.execute(
        "UPDATE document_pages SET text=?,text_hash=? WHERE document_id=? AND page_number=?",
        (text, hashlib.sha256(text.encode()).hexdigest(), doc, page),
    )
    if run:
        db.execute("UPDATE document_pages SET run_id=? WHERE document_id=?", (run, doc))
        db.execute("UPDATE documents SET text_run_id=? WHERE id=?", (run, doc))


@pytest.mark.parametrize("mode", ["bm25", "rrf"])
def test_independent_lane_recovers_material_removed_by_subject_filter(tmp_path, mode):
    storage = corpus(tmp_path / "isolated")
    with storage.connect() as db:
        replace_page(db, "foundation", 1, "缓存用于保留读取副本。")
        replace_page(db, "foundation", 2, "线程是独立执行路径。")
    question = "缓存和线程有什么区别？"
    legacy = retrieve(storage, "evaluation", question)
    assert not any("缓存" in s["text"] for s in legacy["sources"])
    result = independent.retrieve_independent(storage, "evaluation", question, mode)
    assert any("缓存" in s["text"] for s in result["sources"])
    assert result["diagnostics"]["bm25_only_passages"] > 0
    assert independent.retrieve_independent(storage, "evaluation", question, mode) == result


@pytest.mark.parametrize("mode", ["bm25", "rrf"])
def test_current_course_exact_sources_budgets_and_strict_validation(tmp_path, mode):
    storage = corpus(tmp_path / "isolated")
    result = independent.retrieve_independent(storage, "evaluation", "进程是什么？", mode)
    assert result["sources"]
    sources = result["sources"]
    assert [s["source_id"] for s in sources] == list(range(1, len(sources) + 1))
    assert len({independent.identity(s) for s in sources}) == len(sources) <= 6
    assert len({(s["document_id"], s["page_number"]) for s in sources}) <= 4
    assert sum(len(s["text"]) for s in sources) <= 2400
    with storage.connect() as db:
        for source in sources:
            page = db.execute(
                "SELECT * FROM document_pages WHERE document_id=? AND page_number=?",
                (source["document_id"], source["page_number"]),
            ).fetchone()
            assert source["document_id"] != "foreign"
            assert source["run_id"] == page["run_id"]
            assert source["text_hash"] == page["text_hash"]
            assert len(source["text"]) <= 600
            assert page["text"][source["offset"]:source["offset"] + len(source["text"])] == source["text"]
        db.execute("INSERT INTO courses(id,name,created_at) VALUES('empty','Empty','now')")
    assert not independent.retrieve_independent(storage, "empty", "进程是什么？", mode)["sources"]
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [
            {"source_id": 1, "text": "原文中没有的答案。"},
        ]}, sources)


def test_same_text_different_origins_is_not_merged(tmp_path):
    storage = corpus(tmp_path / "isolated")
    with storage.connect() as db:
        replace_page(db, "foundation", 1, "缓存用于保留读取副本。")
        replace_page(db, "foundation", 2, "缓存用于保留读取副本。")
    result = independent.retrieve_independent(storage, "evaluation", "缓存", "rrf")
    sources = [s for s in result["sources"] if s["document_id"] == "foundation"]
    assert len(sources) == 2
    assert {s["page_number"] for s in sources} == {1, 2}
    assert all(s["ranking"]["from_baseline"] and s["ranking"]["from_bm25"] for s in sources)


@pytest.mark.parametrize("mode", ["bm25", "rrf"])
def test_reextraction_and_unavailable_documents_have_no_stale_text(tmp_path, mode):
    storage = corpus(tmp_path / "isolated")
    before = independent.retrieve_independent(storage, "evaluation", "进程", mode)
    assert any(s["document_id"] == "foundation" for s in before["sources"])
    with storage.connect() as db:
        replace_page(db, "foundation", 1, "星云是星际物质。", "new-batch")
        replace_page(db, "foundation", 2, "星云是星际物质。")
    after = independent.retrieve_independent(storage, "evaluation", "星云", mode)
    assert any(s["run_id"] == "new-batch" for s in after["sources"])
    assert not any(s["document_id"] == "foundation" for s in
                   independent.retrieve_independent(storage, "evaluation", "进程", mode)["sources"])
    for state in ["QUEUED", "FAILED", "NO_TEXT", "NOT_STARTED"]:
        with storage.connect() as db:
            db.execute("UPDATE documents SET text_status=? WHERE id='foundation'", (state,))
        assert not any(s["document_id"] == "foundation" for s in
                       independent.retrieve_independent(storage, "evaluation", "星云", mode)["sources"])
    with storage.connect() as db:
        db.execute("UPDATE documents SET text_status='COMPLETE',text_run_id='unmatched' "
                   "WHERE id='foundation'")
    assert not independent.retrieve_independent(storage, "evaluation", "星云", mode)["sources"]


def test_rrf_branches_share_snapshot_during_concurrent_reextraction(tmp_path, monkeypatch):
    storage = corpus(tmp_path / "isolated")
    with storage.connect() as db:
        replace_page(db, "foundation", 1, "缓存用于保留读取副本。")
        replace_page(db, "foundation", 2, "缓存用于保留读取副本。")
    original = independent.retrieve

    def concurrent_update(snapshot, course, question):
        result = original(snapshot, course, question)
        with storage.connect() as writer:
            replace_page(writer, "foundation", 1, "缓存用于保存新的快照。", "changed")
            replace_page(writer, "foundation", 2, "缓存用于保存新的快照。")
        return result

    monkeypatch.setattr(independent, "retrieve", concurrent_update)
    old = independent.retrieve_independent(storage, "evaluation", "缓存", "rrf")
    assert old["sources"]
    assert all(s["run_id"] == "frozen-foundation" for s in old["sources"])
    assert all(s["ranking"]["from_baseline"] and s["ranking"]["from_bm25"]
               for s in old["sources"])
    monkeypatch.setattr(independent, "retrieve", original)
    new = independent.retrieve_independent(storage, "evaluation", "缓存", "rrf")
    assert all(s["run_id"] == "changed" for s in new["sources"])
    assert old["revision"] != new["revision"]


@pytest.mark.parametrize("limit,value,message", [
    ("MAX_SCANNED_CHARACTERS", 1, "文字量"),
    ("MAX_POOL_PASSAGES", 0, "段落"),
    ("RETRIEVAL_SECONDS", -1, "超时"),
])
def test_budget_failure_is_explicit_not_partial_success(tmp_path, monkeypatch, limit, value, message):
    storage = corpus(tmp_path / "isolated")
    monkeypatch.setattr(independent, limit, value)
    with pytest.raises(ValueError, match=message):
        independent.retrieve_independent(storage, "evaluation", "进程")


def test_source_selection_respects_all_budgets():
    sources = [{
        "document_id": str(index), "page_number": 1, "text": "a" * 600, "_score": 1,
    } for index in range(10)]
    chosen = independent._select(sources, float("inf"))
    assert len(chosen) == 4
    assert sum(len(s["text"]) for s in chosen) == 2400
    assert all("_score" not in s for s in chosen)


def test_invalid_mode_is_explicit(tmp_path):
    with pytest.raises(ValueError, match="模式"):
        independent.retrieve_independent(corpus(tmp_path / "isolated"), "evaluation", "进程", "bad")
