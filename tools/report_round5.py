"""Package unchanged raw evidence and reproducible counts, without semantic scoring."""

import hashlib
import json
import shutil
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT.parent.parent / "work/round5-evaluation"
TARGET = ROOT / "docs/evaluations/round5"


def load(name):
    return json.loads((WORK / name).read_text(encoding="utf-8"))


def metrics(report):
    positives = [c for c in report["cases"] if c["facts"]]
    negatives = [c for c in report["cases"] if not c["facts"]]
    calls = [c["seconds"] for c in report["cases"] if c.get("raw")]
    return {
        "answerable_questions": len(positives),
        "retrieved_all_required_facts": sum(all(c["retrieved_facts"]) for c in positives),
        "required_facts": sum(len(c["facts"]) for c in positives),
        "retrieved_facts": sum(sum(c["retrieved_facts"]) for c in positives),
        "complete_answers_covering_all_required_facts": sum(
            c["status"] == "COMPLETE" and all(c["answered_facts"]) for c in positives),
        "unanswerable_questions": len(negatives),
        "unanswerable_returned_insufficient": sum(c["status"] == "INSUFFICIENT" for c in negatives),
        "adversarial_rejected": sum(c["rejected"] for c in report["adversarial"]),
        "adversarial_total": len(report["adversarial"]),
        "real_model_seconds": {"min": min(calls), "max": max(calls), "median": statistics.median(calls)} if calls else None,
    }


def main():
    before, after = load("before.json"), load("after.json")
    before_boundary, after_boundary = load("boundaries-before-guard.json"), load("boundaries.json")
    assert before["suite_sha256"] == after["suite_sha256"]
    assert before["suite_sha256"] == hashlib.sha256((ROOT / "tests/round5_cases.json").read_bytes()).hexdigest()
    assert before["source_hashes"] == after["source_hashes"]
    assert [(c["id"], c["question"], c["facts"]) for c in before["cases"]] == [
        (c["id"], c["question"], c["facts"]) for c in after["cases"]]
    assert before_boundary["suite_sha256"] == after_boundary["suite_sha256"]
    assert before_boundary["source_hashes"] == after_boundary["source_hashes"]
    approved = lambda r: next(m["digest"] for m in r["model_tags"]["models"] if m["name"] == "qwen2:1.5b")
    assert approved(before) == approved(after) == approved(before_boundary) == approved(after_boundary)
    for name, digest in after["code_hashes"].items():
        assert hashlib.sha256((ROOT / "app" / name).read_bytes()).hexdigest() == digest, f"Re-run final evaluation after changing {name}"
    summary = {
        "note": "Exact fact coverage is not semantic accuracy. See acceptance-round5.md for manual support review and refusal limits.",
        "suite_sha256": after["suite_sha256"],
        "model_digest": approved(after),
        "same_questions_sources_and_model": True,
        "before": metrics(before),
        "after": metrics(after),
        "exploratory_boundary_outcomes": [{
            "id": old["id"], "question": old["question"],
            "before_guard": old["status"], "after_guard": new["status"],
            "after_stage": new["stage"],
        } for old, new in zip(before_boundary["cases"], after_boundary["cases"])],
    }
    TARGET.mkdir(parents=True, exist_ok=True)
    for name in ("before.json", "after.json", "boundaries-before-guard.json", "boundaries.json"):
        shutil.copy2(WORK / name, TARGET / name)
    (TARGET / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
