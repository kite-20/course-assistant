"""Bind prewritten evidence to exact page slices without running retrieval or a model."""

import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.learning_evaluation import Suite, canonical, checksum, load_bundle, validate_suite, write_json


def bind(text, quote):
    positions = [i for i, char in enumerate(text) if not char.isspace()]
    compact = "".join(text[i] for i in positions)
    sought = re.sub(r"\s+", "", quote)
    start = compact.find(sought)
    if start < 0 or compact.find(sought, start + 1) >= 0:
        raise ValueError("标准引文未找到或不唯一：" + quote)
    return text[positions[start]:positions[start + len(sought) - 1] + 1]


def main():
    bundle = ROOT.parent.parent / "work/evaluations/ostep-bundle-20261116"
    _, _, corpus = load_bundle(bundle)
    spec_path = ROOT / "evaluation/ostep-round13-spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    target = ROOT / "docs/evaluations/round13/frozen"
    target.mkdir(parents=True, exist_ok=False)
    docs = {re.search(r"OSTEP-(\d+)", d["name"]).group(1): d for d in corpus["documents"]}
    pages = {(p["document_id"], p["page_number"]): p["text"] for p in corpus["pages"]}
    course_id = next(iter(docs.values()))["course_id"]
    cases = []
    for row in spec["cases"]:
        facts = [{"document_id": docs[chapter]["id"], "page_number": page,
                  "quote": bind(pages[docs[chapter]["id"], page], quote)}
                 for chapter, page, quote in row["facts"]]
        cases.append({
            **row, "course_id": course_id, "facts": facts, "answerable": bool(facts),
            "split": "holdout", "review_status": "verified",
            "review_note": "第十三轮实现前按已保存教材页核对；开发代理标注，非独立人工盲测。",
            "reviewed_document_ids": [] if facts else [d["id"] for d in docs.values()],
        })
    suite = Suite.model_validate({
        "version": 1, "title": spec["title"], "purpose": spec["purpose"],
        "corpus_sha256": hashlib.sha256(canonical(corpus)).hexdigest(), "cases": cases,
    })
    validate_suite(suite, corpus)
    write_json(target / "questions.json", suite.model_dump())
    shutil.copy2(spec_path, target / spec_path.name)
    write_json(target / "freeze.json", {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "suite_sha256": hashlib.sha256(canonical(suite.model_dump())).hexdigest(),
        "questions_file_sha256": checksum(target / "questions.json"),
        "spec_sha256": checksum(spec_path),
        "corpus_sha256": suite.corpus_sha256,
        "code_before_sha256": {p: checksum(ROOT / p) for p in
                              ("app/retrieval.py", "app/qa.py", "app/local_model.py",
                               "tools/learning_evaluation.py")},
        "retrieval_or_model_run_before_freeze": False,
        "author": "development-agent",
        "limits": "Same known textbook, overlapping subjects, agent authored; not independent human blind evaluation.",
        "protocol": "Fix implementation using old development questions only. Seal code before first new-suite run. Preserve all new-suite failures and do not tune on them in this acceptance.",
    })
    print(json.dumps({"directory": str(target), "questions": len(cases),
                      "answerable": sum(c.answerable for c in suite.cases)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
