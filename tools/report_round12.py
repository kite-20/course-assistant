"""Audit saved revision reports without inference or writes to either library."""

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.learning_evaluation import compare_reports


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    target = ROOT / "docs/evaluations/round12-final"
    model = read(target / "model/report.json")
    bundle = Path(model["bundle"])
    corpus = read(bundle / "corpus.json")
    pages = {(p["document_id"], p["page_number"]): p for p in corpus["pages"]}
    docs = {d["id"]: d for d in corpus["documents"]}
    comparisons = {
        mode: compare_reports(ROOT / before, target / after)
        for mode, before, after in (
            ("retrieval", "docs/evaluations/public-course/retrieval-baseline-a/report.json",
             "retrieval/report.json"),
            ("model", "docs/evaluations/public-course/model-baseline/report.json",
             "model/report.json"),
        )
    }
    audited = []
    for row in model["results"]:
        for source in row["sources"]:
            page = pages[source["document_id"], source["page_number"]]
            assert source["text"] == page["text"][source["offset"]:source["offset"] + len(source["text"])]
            assert source["text_hash"] == page["text_hash"] and source["run_id"] == page["run_id"]
            assert docs[source["document_id"]]["course_id"] == row["course_id"]
            assert source["filename"] == docs[source["document_id"]]["name"]
        assert all(
            any(c["text"] == s["text"].strip() and c["source_id"] == s["source_id"]
                for s in row["sources"])
            for c in row["claims"]
        )
        audited.append({
            "id": row["id"], "sources": len(row["sources"]),
            "all_source_offsets_hashes_run_ids_and_courses_valid": True,
            "all_claims_are_exact_source_quotes": True,
            "status": row["status"], "outcome": row["outcome"],
            "top_k_fact_hits": row["top_k_fact_hits"],
            "answer_fact_hits": row["answer_fact_hits"],
        })
    # Frozen files and metric code must retain the original baseline identity.
    baseline = read(ROOT / "docs/evaluations/public-course/model-baseline/report.json")
    for name in ("corpus_sha256", "suite_sha256"):
        assert baseline[name] == model[name]
    for name, checksum in model["code_sha256"].items():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == checksum
    audit = {
        "status": "PASS", "cases": audited, "same_corpus_and_questions": True,
        "same_scoring_tool_and_model": True,
        "semantic_entailment": "Not proved by offsets, exact quotes or gold coverage; see acceptance-round12.md.",
        "model_calls": model["summary"]["model_calls"],
        "model_seconds": round(sum(r.get("model_seconds", 0) for r in model["results"]), 3),
        "min_model_seconds": min(r["model_seconds"] for r in model["results"] if r["model_called"]),
        "max_model_seconds": max(r["model_seconds"] for r in model["results"] if r["model_called"]),
        "completed_with_missing_gold": [
            r["id"] for r in model["results"] if r["answerable"]
            and r["status"] == "COMPLETE" and not all(r["answer_fact_hits"])
        ],
    }
    for name, value in (("comparison.json", comparisons), ("source-audit.json", audit)):
        path = target / name
        if path.exists():
            raise ValueError(f"Refusing to overwrite {path}")
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in audit.items() if k != "cases"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
