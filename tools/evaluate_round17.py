"""Freeze questions before changes, seal once, then run local-only acceptance."""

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
from app.local_model import MODEL
from app.maintenance import single_library_process
from tools import learning_evaluation as ev
from tools.evaluate_round15 import dispatch
from tools.evaluate_round16 import BoundedLocalModel, review_flags
from tools.freeze_round13 import bind

TARGET = ROOT / "docs/evaluations/round17"
BUNDLE = ROOT.parent.parent / "work/evaluations/ostep-bundle-20261116"
SCORER = "e15a0edaf2674124bfaa518e3c80ac4ab10959af5e22e79c814fd6a2f0ef9c44"
DIGEST = "f6daf2b25194025ae2d5288f2afd041997ce48116807a3b612c1a96b09bec03a"
CODE = (
    "app/retrieval.py", "app/qa.py", "app/local_model.py", "app/independent_retrieval.py",
    "app/lexical_ranking.py", "tools/learning_evaluation.py", "tools/evaluate_round15.py",
    "tools/evaluate_round16.py", "tools/evaluate_round17.py", "docs/plan-round17.md",
)
GROUPS = {
    "known-baseline": ("known", "baseline", True),
    "known-rrf": ("known", "independent_rrf", True),
    "new-baseline": ("new", "baseline", True),
    "old20-retrieval": ("old20", "baseline", False),
}


def fingerprints():
    return {name: ev.checksum(ROOT / name) for name in CODE}


def freeze():
    _, _, corpus = ev.load_bundle(BUNDLE)
    spec_path = ROOT / "evaluation/ostep-round17-spec.json"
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
                      "review_note": "实现前按原页核对，代理自编，同教材同主题，非独立人工盲测。",
                      "reviewed_document_ids": [] if facts else [d["id"] for d in docs.values()]})
    suite = ev.Suite.model_validate({
        "version": 1, "title": spec["title"], "purpose": spec["purpose"],
        "corpus_sha256": hashlib.sha256(ev.canonical(corpus)).hexdigest(), "cases": cases,
    })
    ev.validate_suite(suite, corpus)
    target = TARGET / "frozen"
    target.mkdir(parents=True, exist_ok=False)
    ev.write_json(target / "new.json", suite.model_dump())
    shutil.copy2(spec_path, target / spec_path.name)
    shutil.copy2(ROOT / "docs/evaluations/round16/questions.json", target / "known.json")
    shutil.copy2(BUNDLE / "questions.json", target / "old20.json")
    ev.write_json(target / "freeze.json", {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "code_before_sha256": {n: ev.checksum(ROOT / n) for n in CODE if (ROOT / n).exists()},
        "questions_sha256": {n: ev.checksum(target / f"{n}.json") for n in ("new", "known", "old20")},
        "corpus_sha256": suite.corpus_sha256,
        "retrieval_or_model_before_freeze": False,
        "limits": "Agent authored; same known textbook and concepts, not independent human blind evaluation.",
    })
    print(json.dumps({"frozen": str(target), "new": len(cases)}, ensure_ascii=False))


def seal():
    target = TARGET / "implementation-seal.json"
    if target.exists():
        raise FileExistsError("Do not replace an acceptance seal.")
    frozen = ev.read_json(TARGET / "frozen/freeze.json")
    ev.write_json(target, {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "freeze_sha256": ev.checksum(TARGET / "frozen/freeze.json"),
        "code_sha256": fingerprints(), "questions_sha256": frozen["questions_sha256"],
        "model": MODEL, "digest": DIGEST, "top_k": 5,
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 700},
        "groups": GROUPS,
        "rule": "One run per group, no automatic retries, retain failures, no tuning after new results.",
        "comparison": "Round16 historical real-model baseline, not a fresh randomized repeat.",
    })
    verify()
    print(str(target))


def verify():
    sealed = ev.read_json(TARGET / "implementation-seal.json")
    if (sealed["code_sha256"] != fingerprints()
            or sealed["freeze_sha256"] != ev.checksum(TARGET / "frozen/freeze.json")
            or ev.checksum(ROOT / "tools/learning_evaluation.py") != SCORER):
        raise ev.EvaluationError("Fixed code, freeze or original scorer changed.")
    for name, value in sealed["questions_sha256"].items():
        if ev.checksum(TARGET / "frozen" / f"{name}.json") != value:
            raise ev.EvaluationError("Frozen questions changed.")
    return sealed


def run(group):
    sealed = verify()
    name, mode, with_model = GROUPS[group]
    if ev.read_json(BUNDLE / "marker.json") != ev.MARKER:
        raise ev.EvaluationError("Unmarked library.")
    with single_library_process(BUNDLE / "data"):
        bundle, storage, corpus = ev.load_bundle(BUNDLE)
        suite_path = TARGET / "frozen" / f"{name}.json"
        suite = ev.Suite.model_validate(ev.read_json(suite_path))
        corpus_hash = ev.validate_suite(suite, corpus)
        if corpus_hash != ev.read_json(TARGET / "frozen/freeze.json")["corpus_sha256"]:
            raise ev.EvaluationError("Frozen corpus changed.")
        output = ev.new_directory(TARGET / group)
        model = BoundedLocalModel() if with_model else None
        identity = None
        if model:
            tags = model.request("GET", "/api/tags")
            identity = next((m for m in tags.get("models", []) if m.get("name") == MODEL), None)
            if not identity or identity.get("digest") != DIGEST:
                raise ev.EvaluationError("Existing approved model identity mismatch.")
        report = {
            "version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
            "corpus_sha256": corpus_hash,
            "suite_sha256": hashlib.sha256(ev.canonical(suite.model_dump())).hexdigest(),
            "suite": str(suite_path), "bundle": str(bundle), "top_k": 5,
            "retriever": mode, "mode": "local_model" if model else "retrieval_only",
            "metric_protocol": "exact-fact-passages-v1", "embedding": None, "model": identity,
            "provenance": ev.read_json(bundle / "provenance.json"),
            "code_sha256": sealed["code_sha256"], "experiment": sealed,
            "execution": "real_local_model" if model else "retrieval_only",
            "grading": "Exact annotated quote coverage; not semantic accuracy.",
            "status": "RUNNING", "results": [],
        }
        for file in CODE:
            copy = output / "code" / file
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / file, copy)

        def save():
            report["summary"] = ev.summarize(report["results"], bool(model))
            ev.write_json(output / "report.json", report)
            (output / "report.md").write_text(ev.report_markdown(report), encoding="utf-8")

        save()
        with patch.object(ev, "retrieve", lambda s, c, q: dispatch(s, c, q, mode=mode)):
            for case in suite.cases:
                row = ev.evaluate_case(storage, corpus, case, 5, model)
                row["model_transport"] = model.trace if row["model_called"] else None
                row["review"] = review_flags(row) if model else None
                report["results"].append(row)
                save()
                print(json.dumps({"group": group, "id": row["id"], "outcome": row["outcome"],
                                  "selected": row.get("raw_model_result", {}).get("selection"),
                                  "gold": row["answer_fact_hits"]}, ensure_ascii=False), flush=True)
        if model:
            tags = model.request("GET", "/api/tags")
            if not any(m.get("name") == MODEL and m.get("digest") == DIGEST
                       for m in tags.get("models", [])):
                raise ev.EvaluationError("Model changed during acceptance.")
        ev.load_bundle(BUNDLE)
        verify()
        report["status"] = "COMPLETE"
        save()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("freeze", "seal", *GROUPS))
    args = parser.parse_args()
    if args.action == "freeze":
        freeze()
    elif args.action == "seal":
        seal()
    else:
        run(args.action)


if __name__ == "__main__":
    main()
