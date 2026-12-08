"""Two separately sealed phases; reuse the original scorer and bounded runner."""

import argparse
import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import evaluate_round17 as runner
from tools import learning_evaluation as ev
from tools.freeze_round13 import bind

TARGET = ROOT / "docs/evaluations/round18"
BUNDLE = runner.BUNDLE
BASE_CODE = (
    "app/retrieval.py", "app/qa.py", "app/local_model.py", "app/independent_retrieval.py",
    "app/lexical_ranking.py", "tools/learning_evaluation.py", "tools/evaluate_round15.py",
    "tools/evaluate_round16.py", "tools/evaluate_round17.py", "tools/evaluate_round18.py",
    "docs/plan-round18.md",
)
GROUPS = {
    "before": {"known": ("known", "baseline", True)},
    "after": {
        "known": ("known", "baseline", True), "new": ("new", "baseline", True),
        "old20": ("old20", "baseline", False),
    },
}


def freeze():
    _, _, corpus = ev.load_bundle(BUNDLE)
    spec_path = ROOT / "evaluation/ostep-round18-spec.json"
    spec = ev.read_json(spec_path)
    docs = {re.search(r"OSTEP-(\d+)", d["name"])[1]: d for d in corpus["documents"]}
    pages = {(p["document_id"], p["page_number"]): p["text"] for p in corpus["pages"]}
    course = next(iter(docs.values()))["course_id"]
    cases = []
    for row in spec["cases"]:
        facts = [{"document_id": docs[ch]["id"], "page_number": page,
                  "quote": bind(pages[docs[ch]["id"], page], quote)}
                 for ch, page, quote in row["facts"]]
        cases.append({**row, "facts": facts, "course_id": course, "answerable": bool(facts),
                      "split": "holdout", "review_status": "verified",
                      "review_note": "改动前按原页冻结，代理自编，同教材同主题，非独立人工盲测。",
                      "reviewed_document_ids": [] if facts else [d["id"] for d in docs.values()]})
    suite = ev.Suite.model_validate({
        "version": 1, "title": spec["title"], "purpose": spec["purpose"],
        "corpus_sha256": hashlib.sha256(ev.canonical(corpus)).hexdigest(), "cases": cases,
    })
    ev.validate_suite(suite, corpus)
    known_cases = []
    for name in ("known", "new"):
        previous = ev.read_json(ROOT / f"docs/evaluations/round17/frozen/{name}.json")
        known_cases.extend({**c, "split": "development"} for c in previous["cases"])
    known = ev.Suite.model_validate({
        "version": 1, "title": "第十八轮已知20题：十二道定向题加上轮八题",
        "purpose": "All known development questions; exact original annotations unchanged.",
        "corpus_sha256": suite.corpus_sha256, "cases": known_cases,
    })
    ev.validate_suite(known, corpus)
    target = TARGET / "frozen"
    target.mkdir(parents=True, exist_ok=False)
    ev.write_json(target / "new.json", suite.model_dump())
    ev.write_json(target / "known.json", known.model_dump())
    shutil.copy2(BUNDLE / "questions.json", target / "old20.json")
    shutil.copy2(spec_path, target / spec_path.name)
    ev.write_json(target / "freeze.json", {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "code_before_sha256": {n: ev.checksum(ROOT / n) for n in BASE_CODE},
        "questions_sha256": {n: ev.checksum(target / f"{n}.json") for n in ("new", "known", "old20")},
        "corpus_sha256": suite.corpus_sha256,
        "new_questions_run_before_freeze": False,
        "limits": "Same known textbook, overlapping concepts; not independent human blind evaluation.",
    })
    print(json.dumps({"new": len(cases), "known": len(known_cases)}, ensure_ascii=False))


def config(phase):
    return patch.multiple(
        runner, TARGET=TARGET / phase, GROUPS=GROUPS[phase],
        CODE=BASE_CODE + (("app/answer_requirements.py",) if phase == "after" else ()),
    )


def seal(phase):
    destination = TARGET / phase / "frozen"
    if destination.exists():
        raise FileExistsError("Do not replace a phase.")
    shutil.copytree(TARGET / "frozen", destination)
    with config(phase):
        target = runner.TARGET / "implementation-seal.json"
        frozen = ev.read_json(destination / "freeze.json")
        ev.write_json(target, {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "freeze_sha256": ev.checksum(destination / "freeze.json"),
            "code_sha256": runner.fingerprints(),
            "questions_sha256": frozen["questions_sha256"],
            "model": runner.MODEL, "digest": runner.DIGEST, "top_k": 5,
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 700},
            "groups": GROUPS[phase],
            "rule": "One run per group, no automatic retries; no tuning after new results.",
            "comparison": "Fresh sequential before/after runs on the same known questions; not randomized.",
            "phase": phase,
        })
        runner.verify()
        print(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("freeze", "seal", "run"))
    parser.add_argument("--phase", choices=tuple(GROUPS))
    parser.add_argument("--group", choices=("known", "new", "old20"))
    args = parser.parse_args()
    if args.action == "freeze":
        freeze()
    elif not args.phase:
        parser.error("A phase is required.")
    elif args.action == "seal":
        seal(args.phase)
    else:
        if args.group not in GROUPS[args.phase]:
            parser.error("This group is not allowed in this phase.")
        with config(args.phase):
            runner.run(args.group)


if __name__ == "__main__":
    main()
