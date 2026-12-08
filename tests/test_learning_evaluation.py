"""Evidence metrics and isolation must remain valid even when retrieval fails."""

import copy
import sqlite3

import pytest
from pydantic import ValidationError

from app.local_model import ModelError
from app.storage import DEFAULT_DATA_DIR
from tests.pdf_factory import make_pdf
from tools import learning_evaluation as evaluation


@pytest.fixture
def bundle(tmp_path):
    return evaluation.sample_bundle(tmp_path / "sample")


def load(bundle):
    _, storage, corpus = evaluation.load_bundle(bundle)
    suite = evaluation.Suite.model_validate(evaluation.read_json(bundle / "questions.json"))
    return storage, corpus, suite


def test_sample_scale_not_inflated_and_all_original_gold_verified(bundle):
    _, corpus, suite = load(bundle)
    assert evaluation.validate_suite(suite, corpus) == suite.corpus_sha256
    assert len(suite.cases) == 12
    assert sum(c.answerable for c in suite.cases) == 7
    assert all(c.split == "development" for c in suite.cases)
    meta = evaluation.read_json(bundle / "provenance.json")
    assert meta["original_source_documents"] == 1
    assert meta["original_source_physical_pages"] == 3
    assert meta["evaluation_documents"] == 2
    assert meta["isolation_control_documents"] == 1


@pytest.mark.parametrize("change", ["page", "quote", "other_course", "draft", "incomplete_absence_review", "fingerprint"])
def test_reject_invalid_gold_and_course_or_version(bundle, change):
    _, corpus, suite = load(bundle)
    if change == "page":
        suite.cases[0].facts[0].page_number = 1
    elif change == "quote":
        suite.cases[0].facts[0].quote = "线程通常是操作系统分配和管理资源的基本单位。"
    elif change == "other_course":
        suite.cases[0].facts[0].document_id = "foreign"
    elif change == "draft":
        suite.cases[0].review_status = "draft"
    elif change == "incomplete_absence_review":
        suite.cases[-1].reviewed_document_ids = ["foundation"]
    else:
        suite.corpus_sha256 = "0" * 64
    with pytest.raises(evaluation.EvaluationError):
        evaluation.validate_suite(suite, corpus)


def test_duplicate_questions_facts_and_invalid_labels_cannot_count_twice(bundle):
    original = evaluation.read_json(bundle / "questions.json")
    for kind in ("id", "question", "facts", "label"):
        value = copy.deepcopy(original)
        if kind == "id":
            value["cases"][1]["id"] = value["cases"][0]["id"]
        elif kind == "question":
            value["cases"][1]["question"] = value["cases"][0]["question"]
        elif kind == "facts":
            value["cases"][0]["facts"] *= 2
        else:
            value["cases"][0]["answerable"] = False
        with pytest.raises(ValidationError):
            evaluation.Suite.model_validate(value)


def test_top_five_any_vs_all_and_source_identity_have_different_scores():
    facts = [evaluation.Fact(document_id="a", page_number=2, quote="不能取走。"),
             evaluation.Fact(document_id="b", page_number=1, quote="最多3次。")]
    sources = [{"document_id": "a", "page_number": 2, "text": "条件：不能\n取走。"}] + [
        {"document_id": "noise", "page_number": 1, "text": "干扰材料。"} for _ in range(4)
    ] + [{"document_id": "b", "page_number": 1, "text": "最多3次。"}]
    assert evaluation.fact_hits(facts, sources[:5]) == [True, False]
    assert evaluation.fact_hits(facts, sources) == [True, True]
    assert evaluation.fact_hits(facts, [{"document_id": "other", "page_number": 2, "text": "不能取走。"}]) == [False, False]
    assert evaluation.fact_hits(facts, [{"document_id": "a", "page_number": 1, "text": "不能取走。"}]) == [False, False]
    assert evaluation.fact_hits(facts, [{"document_id": "a", "page_number": 2, "text": "能取走。"}]) == [False, False]


def test_default_run_is_read_only_reproducible_and_never_calls_model(bundle, tmp_path, monkeypatch):
    from app.local_model import LocalModel
    monkeypatch.setattr(LocalModel, "request", lambda *_: pytest.fail("No model/network access in retrieval-only mode"))
    database = bundle / "data/library.sqlite3"
    before = database.read_bytes()
    first = evaluation.run_evaluation(bundle, output=tmp_path / "first")
    second = evaluation.run_evaluation(bundle, output=tmp_path / "second")
    assert database.read_bytes() == before
    report = evaluation.read_json(first / "report.json")
    assert report["status"] == "COMPLETE"
    assert report["summary"]["model_calls"] == 0
    assert report["summary"]["pipeline_insufficient"] is None
    assert report["summary"]["any_evidence_hit_at_k"]["denominator"] == 7
    assert report["summary"]["required_fact_recall_at_k"]["denominator"] == 20
    assert report["by_split"]["holdout"]["any_evidence_hit_at_k"]["rate"] is None
    compared = evaluation.compare_reports(first / "report.json", second / "report.json")
    assert compared["before"] == compared["after"] and compared["same_retriever_code"]
    with pytest.raises(FileExistsError):
        evaluation.run_evaluation(bundle, output=tmp_path / "first")


def test_retrieval_failure_is_not_a_successful_refusal(bundle, monkeypatch):
    storage, corpus, suite = load(bundle)
    monkeypatch.setattr(evaluation, "retrieve", lambda *_: (_ for _ in ()).throw(ValueError("检索超时")))
    result = evaluation.evaluate_case(storage, corpus, suite.cases[-1], 5, object())
    assert result["outcome"] == "retrieval_error"
    summary = evaluation.summarize([result], True)
    assert summary["pipeline_insufficient"] == {"numerator": 0, "denominator": 1, "rate": 0}
    assert summary["retrieval_failures"] == 1


def test_model_failure_separated_from_evidence_gap_and_answer_validation(bundle):
    storage, corpus, suite = load(bundle)
    class Unavailable:
        def generate(self, *_):
            raise ModelError("本机模型服务不可用")
    failed = evaluation.evaluate_case(storage, corpus, suite.cases[0], 5, Unavailable())
    assert failed["outcome"] == "model_service_error" and failed["model_called"]
    gap = evaluation.evaluate_case(storage, corpus, suite.cases[7], 5, Unavailable())
    assert gap["outcome"] == "evidence_gap" and not gap["model_called"]
    class Invalid:
        def generate(self, *_):
            return {"insufficient": False, "claims": [{"source_id": 1, "text": "进程无需任何资源。"}]}
    invalid = evaluation.evaluate_case(storage, corpus, suite.cases[0], 5, Invalid())
    assert invalid["outcome"] == "answer_validation_error"
    assert invalid["claims"] == [] and not any(invalid["answer_fact_hits"])


@pytest.mark.parametrize("change", ["pdf", "page", "batch"])
def test_changed_corpus_cannot_reuse_old_questions(bundle, change):
    if change == "pdf":
        with (bundle / "data/uploads/foundation.pdf").open("ab") as handle:
            handle.write(b"changed")
    else:
        with sqlite3.connect(bundle / "data/library.sqlite3") as db:
            if change == "page":
                db.execute("UPDATE document_pages SET text='changed' WHERE document_id='foundation'")
            else:
                db.execute("UPDATE documents SET text_run_id='new-run' WHERE id='foundation'")
    with pytest.raises(evaluation.EvaluationError):
        evaluation.load_bundle(bundle)


def test_cross_course_and_duplicate_retrieval_are_integrity_failures(bundle):
    storage, corpus, suite = load(bundle)
    source = evaluation.retrieve(storage, "evaluation", suite.cases[0].question)["sources"][0]
    with pytest.raises(evaluation.EvaluationError):
        evaluation.verify_sources(storage, corpus, suite.cases[0], [source, source])
    other = {**source, "document_id": "foreign"}
    with pytest.raises(evaluation.EvaluationError):
        evaluation.verify_sources(storage, corpus, suite.cases[0], [other])


def test_cannot_run_on_production_or_create_lock_in_arbitrary_directory(tmp_path):
    with pytest.raises(evaluation.EvaluationError):
        evaluation.run_evaluation(DEFAULT_DATA_DIR)
    arbitrary = tmp_path / "not-a-bundle"
    arbitrary.mkdir()
    with pytest.raises(OSError):
        evaluation.run_evaluation(arbitrary)
    assert list(arbitrary.iterdir()) == []


def test_readonly_adapter_rejects_sql_writes(bundle):
    storage, _, _ = load(bundle)
    with storage.connect() as db, pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM courses")


@pytest.mark.parametrize("key,value", [("top_k", 3), ("mode", "local_model"), ("suite_sha256", "changed"),
                                      ("corpus_sha256", "changed"), ("status", "RUNNING"),
                                      ("metric_protocol", "relaxed"), ("embedding", "different-model")])
def test_comparison_rejects_changed_conditions(bundle, tmp_path, key, value):
    result = evaluation.run_evaluation(bundle, output=tmp_path / "run")
    report = evaluation.read_json(result / "report.json")
    report[key] = value
    modified = tmp_path / "modified.json"
    evaluation.write_json(modified, report)
    with pytest.raises(evaluation.EvaluationError):
        evaluation.compare_reports(result / "report.json", modified)


def test_comparison_rejects_modified_scoring_code(bundle, tmp_path):
    result = evaluation.run_evaluation(bundle, output=tmp_path / "run")
    report = evaluation.read_json(result / "report.json")
    report["code_sha256"]["tools/learning_evaluation.py"] = "changed"
    modified = tmp_path / "modified.json"
    evaluation.write_json(modified, report)
    with pytest.raises(evaluation.EvaluationError, match="评分工具"):
        evaluation.compare_reports(result / "report.json", modified)


def test_import_only_explicit_local_pdfs_using_existing_extraction_pipeline(tmp_path):
    source = tmp_path / "lecture.pdf"
    payload = make_pdf(["PROCESS_DEFINITION", "__IMAGE_ONLY__"])
    source.write_bytes(payload)
    manifest = tmp_path / "import.json"
    evaluation.write_json(manifest, {"version": 1, "title": "指定资料", "documents": [
        {"course_name": "测试课程", "path": "lecture.pdf"},
    ]})
    target = evaluation.import_pdfs(manifest, tmp_path / "imported")
    _, storage, corpus = evaluation.load_bundle(target)
    assert source.read_bytes() == payload
    assert corpus["documents"][0]["text_status"] == "PARTIAL"
    assert [p["status"] for p in corpus["pages"]] == ["TEXT", "EMPTY"]
    assert storage.file_path(corpus["documents"][0]["id"]).read_bytes() == payload
    assert evaluation.read_json(target / "questions.draft.json")["cases"] == []
    with pytest.raises(ValidationError):
        evaluation.Suite.model_validate(evaluation.read_json(target / "questions.draft.json"))
