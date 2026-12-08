"""Validate review metadata and export an evaluation suite without inventing review."""

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.evaluate_hybrid import validate_suite

REQUIRED_CATEGORIES = {
    "cross-page-multiple-facts", "nearby-but-wrong-condition", "same-name-api",
    "negation", "numeric-units", "unsupported-premise", "in-domain-hard-negative",
}


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def timestamp(value):
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except (TypeError, ValueError):
        return False


def validate(review):
    if not isinstance(review, dict) or review.get("status") != "READY_FOR_FREEZE":
        raise ValueError("Review must explicitly be READY_FOR_FREEZE; the blank template is pending.")
    reviewers = [review.get("reviewer_id"), review.get("second_reviewer_id")]
    if not all(nonempty(value) for value in reviewers) or reviewers[0] == reviewers[1]:
        raise ValueError("Two distinct reviewer IDs are required.")
    if not timestamp(review.get("created_at")) or not nonempty(review.get("course_name")):
        raise ValueError("Course name and timezone-aware creation time are required.")
    if review.get("frozen_at") is not None:
        raise ValueError("Already frozen records must not be edited and frozen again.")
    documents, cases = review.get("documents"), review.get("cases")
    if not isinstance(documents, list) or not isinstance(cases, list):
        raise ValueError("Documents and cases must be lists.")
    names = {document["filename"] for document in documents}
    converted, tags = [], set()
    for case in cases:
        if not isinstance(case.get("tags"), list) or not all(nonempty(t) for t in case["tags"]):
            raise ValueError("Case tags must be a list of category names.")
        tags.update(case["tags"])
        for field, expected in zip(("first_review", "second_review"), reviewers):
            record = case.get(field)
            if (not isinstance(record, dict) or record.get("reviewer_id") != expected
                    or record.get("decision") not in {"accept", "disagree"}
                    or not timestamp(record.get("reviewed_at"))):
                raise ValueError(f"{case.get('id')}: missing or invalid {field}.")
        disagreement = (case["first_review"]["decision"] != "accept"
                        or case["second_review"]["decision"] != "accept"
                        or case.get("disagreement") is not None)
        if disagreement:
            resolution = case.get("adjudication")
            if (not nonempty(case.get("disagreement")) or not isinstance(resolution, dict)
                    or not nonempty(resolution.get("reviewer_id"))
                    or resolution["reviewer_id"] in reviewers
                    or resolution.get("decision") != "accept"
                    or not nonempty(resolution.get("reason"))
                    or not timestamp(resolution.get("reviewed_at"))):
                raise ValueError(f"{case.get('id')}: disagreement needs a third reviewer's resolution.")
        facts = case.get("required_facts")
        gold = case.get("gold")
        if (not isinstance(facts, list) or not isinstance(gold, list)
                or len(facts) != len(gold) or not all(nonempty(fact) for fact in facts)):
            raise ValueError("Required fact descriptions must correspond one-to-one to gold entries.")
        scope = case.get("checked_document_scope")
        if (not isinstance(scope, list) or not scope
                or any(name not in names for name in scope)):
            raise ValueError("Every case must record its checked document scope.")
        if any(fact["filename"] not in scope for fact in gold):
            raise ValueError("Gold documents must be included in the checked scope.")
        if not case.get("answerable") and not nonempty(case.get("unanswerable_rationale")):
            raise ValueError("Unanswerable cases require a rationale, not just empty gold.")
        if "cross-page-multiple-facts" in case["tags"]:
            locations = {(fact["filename"], fact["page_number"]) for fact in gold}
            if len(gold) < 2 or len(locations) < 2:
                raise ValueError("Cross-page cases require multiple facts on distinct physical pages.")
        if "in-domain-hard-negative" in case["tags"] and case.get("answerable") is not False:
            raise ValueError("Hard negative cases must be marked unanswerable.")
        converted.append({
            "id": case["id"], "question": case["question"], "answerable": case["answerable"],
            "gold": gold, "tags": case["tags"], "split": "test",
            "absence_reason": case.get("unanswerable_rationale", ""),
        })
    if not REQUIRED_CATEGORIES <= tags:
        raise ValueError("Missing required categories: " + ", ".join(sorted(REQUIRED_CATEGORIES - tags)))
    suite = {"course_name": review["course_name"], "documents": documents, "cases": converted}
    validate_suite(suite)
    if not any(case["answerable"] for case in cases) or not any(
        not case["answerable"] for case in cases
    ):
        raise ValueError("Independent suites require both answerable and unanswerable cases.")
    return suite


def export(review_path, output):
    if output.exists() or output.resolve() == review_path.resolve():
        raise ValueError("Choose a fresh suite output; existing annotations are preserved.")
    payload = review_path.read_bytes()
    suite = validate(json.loads(payload))
    for document in suite["documents"]:
        path = document.get("path")
        if not nonempty(path):
            raise ValueError("Document paths are required for a runnable evaluation suite.")
        resolved = (review_path.parent / path).resolve()
        if not resolved.is_file() or hashlib.sha256(resolved.read_bytes()).hexdigest() != document["sha256"]:
            raise ValueError("Document missing or fingerprint differs: " + document["filename"])
        document["path"] = os.path.relpath(resolved, output.parent.resolve())
    suite["review_protocol"] = {
        "review_sha256": hashlib.sha256(payload).hexdigest(),
        "frozen_at": datetime.now().astimezone().isoformat(),
        "partition": "New held-out suite; all cases use the evaluator's test partition.",
        "scope": "Recorded review metadata checked; human identity and independence are not verified.",
        "quote_verification": "Evaluator ingestion must still verify physical pages and exact quotations.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(suite, ensure_ascii=False, indent=2))
    return suite


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("review", type=Path)
    parser.add_argument("--suite-output", type=Path)
    args = parser.parse_args()
    try:
        if args.suite_output:
            suite = export(args.review.resolve(), args.suite_output.resolve())
        else:
            suite = validate(json.loads(args.review.read_text(encoding="utf-8")))
        print(json.dumps({
            "status": "METADATA_VALID", "cases": len(suite["cases"]),
            "scope": "Metadata completeness only; not proof of independent human review or answer accuracy.",
        }))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(json.dumps({"status": "NOT_READY", "reason": str(error)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
