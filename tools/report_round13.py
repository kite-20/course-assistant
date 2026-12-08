"""Seal implementation before acceptance and audit saved results without inference."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.learning_evaluation import canonical, checksum, compare_reports, read_json, write_json

TARGET = ROOT / "docs/evaluations/round13"
CODE = ("app/retrieval.py", "app/qa.py", "app/local_model.py", "tools/learning_evaluation.py")


def fresh_json(path, value):
    if path.exists():
        raise ValueError(f"Refusing to overwrite {path}")
    write_json(path, value)


def verify_freeze():
    frozen = read_json(TARGET / "frozen/freeze.json")
    questions = TARGET / "frozen/questions.json"
    if (checksum(questions) != frozen["questions_file_sha256"]
            or hashlib.sha256(canonical(read_json(questions))).hexdigest() != frozen["suite_sha256"]
            or checksum(ROOT / "evaluation/ostep-round13-spec.json") != frozen["spec_sha256"]):
        raise ValueError("Frozen questions or evidence changed.")
    return frozen


def seal():
    frozen = verify_freeze()
    for mode in ("new-retrieval", "new-model"):
        if (TARGET / mode).exists():
            raise ValueError("New acceptance has already started; cannot replace its code seal.")
    value = {
        "sealed_at": datetime.now(timezone.utc).isoformat(),
        "code_sha256": {name: checksum(ROOT / name) for name in CODE},
        "suite_sha256": frozen["suite_sha256"],
        "protocol": "No retrieval/model tuning after this seal or after opening new acceptance results.",
    }
    fresh_json(TARGET / "implementation-seal.json", value)
    print(json.dumps(value, ensure_ascii=False, indent=2))


def stage(row):
    if row["outcome"] in {"model_service_error", "model_format_error"}:
        return row["outcome"]
    if not row["answerable"]:
        return "unsupported_completion" if row["status"] == "COMPLETE" else (
            "pipeline_refusal" if row["status"] == "INSUFFICIENT" else row["outcome"])
    if not all(row["all_fact_hits"]):
        return "retrieval_missing_annotated_evidence"
    if not row["model_called"]:
        return "rule_refusal_with_annotated_evidence_requires_review"
    if row["status"] == "COMPLETE" and all(row["answer_fact_hits"]):
        return "complete_with_all_annotated_quotes"
    if row["status"] == "COMPLETE":
        return "complete_missing_annotated_quotes_requires_review"
    if row["outcome"] == "model_abstained":
        return "model_abstained_with_evidence"
    return "selection_or_answer_validation_failure"


def audit_report(path, seal_value):
    report = read_json(path)
    if report["status"] != "COMPLETE" or report["code_sha256"] != seal_value["code_sha256"]:
        raise ValueError("Report must be complete and use the sealed implementation.")
    corpus = read_json(Path(report["bundle"]) / "corpus.json")
    pages = {(p["document_id"], p["page_number"]): p for p in corpus["pages"]}
    documents = {d["id"]: d for d in corpus["documents"]}
    rows = []
    for row in report["results"]:
        for source in row["sources"]:
            page = pages[source["document_id"], source["page_number"]]
            assert page["text"][source["offset"]:source["offset"] + len(source["text"])] == source["text"]
            assert page["text_hash"] == source["text_hash"] and page["run_id"] == source["run_id"]
            assert documents[source["document_id"]]["course_id"] == row["course_id"]
        assert all(any(c["source_id"] == s["source_id"] and c["text"] == s["text"].strip()
                       for s in row["sources"]) for c in row["claims"])
        rows.append({
            "id": row["id"], "classification": stage(row), "status": row["status"],
            "outcome": row["outcome"], "candidate_passages": len(row["sources"]),
            "selected_passages": len(row["claims"]),
            "raw_selection": row.get("raw_model_result", {}).get("selection"),
            "all_gold_retrieved": all(row["all_fact_hits"]) if row["answerable"] else None,
            "all_gold_selected": all(row["answer_fact_hits"]) if row["answerable"] else None,
            "message": row.get("message"),
            "source_offsets_hashes_versions_courses_and_exact_quotes_valid": True,
        })
    return {
        "report": str(path.relative_to(ROOT)), "summary": report["summary"], "cases": rows,
        "model_seconds": round(sum(r.get("model_seconds", 0) for r in report["results"]), 3),
        "meaning": "Quote coverage and source audit, not semantic accuracy. Stage classifications use frozen annotations after the run; app never reads gold evidence.",
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["seal", "audit"])
    args = parser.parse_args()
    if args.command == "seal":
        return seal()
    verify_freeze()
    sealed = read_json(TARGET / "implementation-seal.json")
    if sealed["code_sha256"] != {name: checksum(ROOT / name) for name in CODE}:
        raise ValueError("Runtime or scorer changed after seal.")
    audited = {
        name: audit_report(TARGET / name / "report.json", sealed)
        for name in ("retrieval", "model", "new-retrieval", "new-model")
    }
    for name in ("new-retrieval", "new-model"):
        assert read_json(TARGET / name / "report.json")["suite_sha256"] == sealed["suite_sha256"]
        assert read_json(TARGET / name / "report.json")["created_at"] >= sealed["sealed_at"]
    comparison = {
        mode: compare_reports(ROOT / f"docs/evaluations/round12-final/{mode}/report.json",
                              TARGET / mode / "report.json")
        for mode in ("retrieval", "model")
    }
    old = read_json(ROOT / "docs/evaluations/round12-final/model/report.json")
    current = read_json(TARGET / "model/report.json")
    comparison["citation_counts"] = {
        "before": {r["id"]: len(r["claims"]) for r in old["results"]},
        "after": {r["id"]: len(r["claims"]) for r in current["results"]},
        "note": "Fewer citations do not by themselves prove relevance or answer correctness.",
    }
    fresh_json(TARGET / "comparison.json", comparison)
    fresh_json(TARGET / "source-and-stage-audit.json", audited)
    print(json.dumps({name: item["summary"] for name, item in audited.items()},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
