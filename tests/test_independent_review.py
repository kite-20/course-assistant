import copy
import hashlib
import json

import pytest

from tools.validate_independent_review import REQUIRED_CATEGORIES, export, validate


def review():
    """Synthetic metadata only: no human review is asserted by these fixtures."""
    decision = lambda identity: {
        "reviewer_id": identity, "decision": "accept", "reviewed_at": "2026-12-06T12:00:00+08:00",
    }
    base = {
        "first_review": decision("reader-a"), "second_review": decision("reader-b"),
        "checked_document_scope": ["demo.pdf"], "disagreement": None, "adjudication": None,
    }
    return {
        "status": "READY_FOR_FREEZE", "reviewer_id": "reader-a", "second_reviewer_id": "reader-b",
        "created_at": "2026-12-06T11:00:00+08:00", "frozen_at": None, "course_name": "Synthetic",
        "documents": [{"filename": "demo.pdf", "path": "demo.pdf",
                       "sha256": "a" * 64, "physical_pages": 2}],
        "cases": [
            {**copy.deepcopy(base), "id": "new-1", "question": "甲和乙分别是什么？",
             "answerable": True, "tags": sorted(REQUIRED_CATEGORIES - {"in-domain-hard-negative"}),
             "gold": [{"filename": "demo.pdf", "page_number": n, "quote": str(n)}
                      for n in (1, 2)], "required_facts": ["甲的定义", "乙的定义"]},
            {**copy.deepcopy(base), "id": "new-2", "question": "没有记载的数值是多少？",
             "answerable": False, "tags": ["in-domain-hard-negative"], "gold": [],
             "required_facts": [], "unanswerable_rationale": "The checked scope has no numerical result."},
        ],
    }


def test_valid_review_metadata_exports_multiple_required_facts_without_mutation():
    record = review()
    original = copy.deepcopy(record)
    suite = validate(record)
    assert len(suite["cases"][0]["gold"]) == 2
    assert suite["cases"][0]["split"] == "test"
    assert suite["cases"][1]["absence_reason"]
    assert record == original


@pytest.mark.parametrize("change", [
    lambda r: r.update(status="PENDING_INDEPENDENT_ANNOTATION"),
    lambda r: r.update(second_reviewer_id="reader-a"),
    lambda r: r.update(created_at="2026-12-06"),
    lambda r: r["cases"][0].update(first_review=None),
    lambda r: r["cases"][0].update(required_facts=["only one fact"]),
    lambda r: r["cases"][0]["gold"][1].update(page_number=1),
    lambda r: r["cases"][1].update(unanswerable_rationale=""),
    lambda r: r["cases"][1].update(checked_document_scope=["unknown.pdf"]),
    lambda r: r["cases"][0]["second_review"].update(decision="disagree"),
])
def test_incomplete_or_disputed_records_cannot_be_declared_ready(change):
    record = review()
    change(record)
    with pytest.raises(ValueError):
        validate(record)


def test_resolution_retains_disagreement_and_requires_a_third_reviewer():
    record = review()
    record["cases"][0]["second_review"]["decision"] = "disagree"
    record["cases"][0]["disagreement"] = "Evidence originally missed a condition."
    record["cases"][0]["adjudication"] = {
        "reviewer_id": "reader-c", "decision": "accept", "reason": "Corrected with both facts retained.",
        "reviewed_at": "2026-12-06T13:00:00+08:00",
    }
    assert validate(record)
    record["cases"][0]["adjudication"]["reviewer_id"] = "reader-a"
    with pytest.raises(ValueError):
        validate(record)


def test_freeze_checks_document_hash_preserves_input_and_never_overwrites(tmp_path):
    record = review()
    document = tmp_path / "demo.pdf"
    document.write_bytes(b"Synthetic fingerprint fixture, not a PDF or reviewed corpus")
    record["documents"][0]["sha256"] = hashlib.sha256(document.read_bytes()).hexdigest()
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(record), encoding="utf-8")
    before = review_path.read_bytes()
    output = tmp_path / "frozen/suite.json"
    suite = export(review_path, output)
    assert review_path.read_bytes() == before
    assert suite["review_protocol"]["review_sha256"] == hashlib.sha256(before).hexdigest()
    assert "must still verify" in suite["review_protocol"]["quote_verification"]
    assert (output.parent / suite["documents"][0]["path"]).resolve() == document.resolve()
    with pytest.raises(ValueError, match="fresh"):
        export(review_path, output)
    document.write_bytes(b"changed")
    with pytest.raises(ValueError, match="fingerprint"):
        export(review_path, tmp_path / "other.json")
