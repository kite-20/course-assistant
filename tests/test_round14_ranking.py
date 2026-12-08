import math

import pytest

from app.lexical_ranking import BM25Statistics, reciprocal_rank_fusion, tokenize
from app.qa import validate_answer
from app.local_model import AnswerValidationError
from app.retrieval import retrieve
from tools.evaluate_round5 import corpus


def test_bm25_matches_hand_computed_two_document_corpus():
    statistics = BM25Statistics("apple")
    first = statistics.add("apple apple banana")
    second = statistics.add("banana")
    expected = math.log(2) * 2 * 2.2 / (2 + 1.2 * (0.25 + 0.75 * 3 / 2))
    assert statistics.population == 2
    assert statistics.score(first) == pytest.approx(expected)
    assert statistics.score(second) == 0


def test_bm25_counts_frequency_per_passage_not_occurrences():
    statistics = BM25Statistics("cache")
    statistics.add("cache cache cache")
    statistics.add("cache")
    assert statistics.frequencies["cache"] == 2
    assert statistics.total_length == 4


def test_tokenizer_handles_chinese_layout_and_identifiers_without_dictionary():
    assert tokenize("死 锁\n条件") == tokenize("死锁条件")
    assert "pthread_join" in tokenize("PTHREAD_JOIN()等待线程")
    assert "死锁" in tokenize("死锁")
    assert "PC" not in tokenize("PC")


def test_rrf_uses_ranks_and_never_counts_duplicate_source_in_one_list():
    scores = reciprocal_rank_fusion([["a", "b"], ["b", "c"]])
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert scores["b"] > scores["a"] > scores["c"]
    with pytest.raises(ValueError):
        reciprocal_rank_fusion([["a", "a"]])


@pytest.mark.parametrize("mode", ["baseline", "score", "bm25", "hybrid"])
def test_modes_preserve_exact_sources_and_course_isolation(tmp_path, mode):
    storage = corpus(tmp_path / "isolated")
    result = retrieve(storage, "evaluation", "进程是什么？", mode)
    assert result["sources"]
    with storage.connect() as db:
        for source in result["sources"]:
            page = db.execute(
                "SELECT text FROM document_pages WHERE document_id=? AND page_number=?",
                (source["document_id"], source["page_number"]),
            ).fetchone()[0]
            assert page[source["offset"]:source["offset"] + len(source["text"])] == source["text"]
            assert source["document_id"] != "other"
    with storage.connect() as db:
        db.execute("INSERT INTO courses(id,name,created_at) VALUES('empty','Empty','now')")
    assert not retrieve(storage, "empty", "进程是什么？", mode)["sources"]
    assert retrieve(storage, "evaluation", "进程是什么？", mode) == result
    source = result["sources"][0]
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [
            {"source_id": source["source_id"], "text": "原文没有写的答案。"},
        ]}, result["sources"])


@pytest.mark.parametrize("mode", ["bm25", "hybrid"])
def test_reextraction_uses_current_text_without_stale_index(tmp_path, mode):
    storage = corpus(tmp_path / "isolated")
    assert retrieve(storage, "evaluation", "进程是什么？", mode)["sources"]
    with storage.connect() as db:
        db.execute("UPDATE document_pages SET text='星云是星际物质。',run_id='new' "
                   "WHERE document_id='foundation'")
        db.execute("UPDATE documents SET text_run_id='new' WHERE id='foundation'")
    assert not any(s["document_id"] == "foundation" for s in
                   retrieve(storage, "evaluation", "进程是什么？", mode)["sources"])
    assert any(s["document_id"] == "foundation" for s in
               retrieve(storage, "evaluation", "星云是什么？", mode)["sources"])


def test_invalid_mode_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="模式"):
        retrieve(corpus(tmp_path / "isolated"), "evaluation", "进程是什么？", "unknown")
