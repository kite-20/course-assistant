"""Bind manually authored new questions before any round15 runtime edits."""

import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.freeze_round13 import bind
from tools.learning_evaluation import Suite, canonical, checksum, load_bundle, validate_suite, write_json


def main():
    bundle = ROOT.parent.parent / "work/evaluations/ostep-bundle-20261116"
    _, _, corpus = load_bundle(bundle)
    spec_path = ROOT / "evaluation/ostep-round15-spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    documents = {re.search(r"OSTEP-(\d+)", d["name"]).group(1): d for d in corpus["documents"]}
    pages = {(p["document_id"], p["page_number"]): p["text"] for p in corpus["pages"]}
    course_id = next(iter(documents.values()))["course_id"]
    cases = []
    for row in spec["cases"]:
        facts = [{"document_id": documents[chapter]["id"], "page_number": page,
                  "quote": bind(pages[documents[chapter]["id"], page], quote)}
                 for chapter, page, quote in row["facts"]]
        cases.append({
            **row, "course_id": course_id, "facts": facts, "answerable": bool(facts),
            "split": "holdout", "review_status": "verified",
            "review_note": "第十五轮实现前按教材原页标注；代理自编，非独立人工盲测。",
            "reviewed_document_ids": [] if facts else [d["id"] for d in documents.values()],
        })
    suite = Suite.model_validate({
        "version": 1, "title": spec["title"], "purpose": spec["purpose"],
        "corpus_sha256": hashlib.sha256(canonical(corpus)).hexdigest(), "cases": cases,
    })
    validate_suite(suite, corpus)
    target = ROOT / "docs/evaluations/round15/frozen"
    target.mkdir(parents=True, exist_ok=False)
    write_json(target / "questions.json", suite.model_dump())
    shutil.copy2(spec_path, target / spec_path.name)
    write_json(target / "freeze.json", {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "questions_file_sha256": checksum(target / "questions.json"),
        "suite_sha256": hashlib.sha256(canonical(suite.model_dump())).hexdigest(),
        "spec_sha256": checksum(spec_path), "corpus_sha256": suite.corpus_sha256,
        "runtime_before_sha256": {name: checksum(ROOT / name) for name in (
            "app/retrieval.py", "app/lexical_ranking.py", "app/qa.py",
            "app/local_model.py", "tools/learning_evaluation.py",
        )},
        "independent_retrieval_file_exists": (ROOT / "app/independent_retrieval.py").exists(),
        "retrieval_or_model_run_before_freeze": False,
        "limits": "Known same textbook, agent-authored; not independent human blind evaluation.",
        "protocol": "Seal fixed configuration before evaluation. No runtime or parameter tuning after new results.",
    })
    print(json.dumps({"path": str(target), "questions": len(cases),
                      "answerable": sum(c.answerable for c in suite.cases)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
