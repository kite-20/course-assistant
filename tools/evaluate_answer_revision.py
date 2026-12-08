"""Paired development-only QA evaluation using a copy of a frozen corpus cache."""

import argparse
import hashlib
import json
import shutil
import sys
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.maintenance import single_library_process
from app.qa import QAWorker
from app.rag.config import RagConfig
from app.rag.engine import HybridEngine
from app.storage import Storage, utc_now
from tools.evaluate_hybrid import hit, validate_suite


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def counts(rows):
    positives = [r for r in rows if r["answerable"]]
    negatives = [r for r in rows if not r["answerable"]]
    return {
        "questions": len(rows), "positive_questions": len(positives),
        "gold_covered": sum(r["answer_gold_covered"] for r in positives),
        "positive_refused": sum(r["answer"]["status"] == "INSUFFICIENT" for r in positives),
        "negative_questions": len(negatives),
        "negative_refused": sum(r["answer"]["status"] == "INSUFFICIENT" for r in negatives),
        "negative_completed": sum(r["answer"]["status"] == "COMPLETE" for r in negatives),
        "status_counts": dict(Counter(r["answer"]["status"] for r in rows)),
        "outcomes": dict(Counter(r["answer"]["diagnostics"].get("outcome") for r in rows)),
    }


def run(suite_path, baseline_path, baseline_data, data, output):
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    validate_suite(suite)
    baseline = [json.loads(line) for line in baseline_path.read_text(encoding="utf-8").splitlines()]
    cases = [case for case in suite["cases"] if case["split"] == "development"]
    previous = {row["id"]: row for row in baseline if row["split"] == "development"}
    if not cases or set(previous) != {case["id"] for case in cases}:
        raise ValueError("Baseline development IDs must match the unchanged frozen suite.")
    if output.exists() or data.exists() or data.is_relative_to(baseline_data):
        raise ValueError("Choose fresh output and data paths outside the baseline.")
    # Copying the already extracted corpus reuses its frozen vectors. No source
    # PDF or baseline database is opened for writing.
    originals = {p: digest(p) for p in baseline_data.rglob("*")
                 if p.is_file() and p.suffix in {".sqlite3", ".pdf"}}
    runtime = {p.relative_to(ROOT).as_posix(): digest(p) for p in (ROOT / "app").rglob("*.py")}
    runtime["tools/evaluate_answer_revision.py"] = digest(Path(__file__))
    shutil.copytree(baseline_data, data)
    output.mkdir(parents=True)
    rows = []
    started = time.monotonic()
    storage = Storage(data)
    with single_library_process(data):
        storage.initialize()
        course_ids = {r["answer"]["course_id"] for r in previous.values()}
        if len(course_ids) != 1:
            raise ValueError("Expected one frozen evaluation course.")
        course_id = course_ids.pop()
        config = replace(RagConfig.from_env(data),
                         database_url="sqlite:///" + (data / "knowledge.sqlite3").as_posix())
        engine = HybridEngine(storage, config)
        engine.initialize()
        worker = QAWorker(storage)
        worker.retriever = engine.retrieve_for_qa
        try:
            state, _ = engine.ensure_index(course_id)
            if state["loaded_from"] != "database":
                raise ValueError("Frozen cached vectors were not reused.")
            first = next(iter(previous.values()))
            baseline_embedding = first.get("hybrid", first["answer"])["diagnostics"]["embedding"]
            if state["embedding"] != baseline_embedding:
                raise ValueError("Embedding differs from the frozen baseline.")
            for i, case in enumerate(cases, 1):
                old = previous[case["id"]]
                if any(case[k] != old[k] for k in ("question", "answerable", "gold")):
                    raise ValueError("Question or annotation differs from baseline.")
                job = worker.submit(course_id, case["question"])
                worker.step()
                answer = worker.get(course_id, job["id"])
                selected = {c["source_id"] for c in answer["claims"]}
                row = {**case, "answer": answer, "answer_gold_covered": bool(
                    case["answerable"] and answer["status"] == "COMPLETE"
                    and hit([s for s in answer["sources"] if s["source_id"] in selected], case["gold"]))}
                rows.append(row)
                with (output / "details.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(f"{i}/{len(cases)} {case['id']} {answer['status']} "
                      f"covered={row['answer_gold_covered']}", flush=True)
            if any(digest(ROOT / name) != value for name, value in runtime.items()):
                raise ValueError("Runtime changed during evaluation.")
            if any(digest(path) != value for path, value in originals.items()):
                raise ValueError("Baseline corpus changed during evaluation.")
            report = {
                "status": "COMPLETE", "created_at": utc_now(), "split": "development",
                "suite_sha256": digest(suite_path), "baseline_details_sha256": digest(baseline_path),
                "runtime_sha256": runtime, "model": "qwen2:1.5b",
                "embedding": {k: v for k, v in state["embedding"].items() if k != "name"},
                "cached_vectors_reused": True, "baseline_unchanged": True,
                "baseline": counts(list(previous.values())), "candidate": counts(rows),
                "improved_ids": [r["id"] for r in rows if r["answer_gold_covered"]
                                 and not previous[r["id"]]["answer_gold_covered"]],
                "regressed_ids": [r["id"] for r in rows if not r["answer_gold_covered"]
                                  and previous[r["id"]]["answer_gold_covered"]],
                "seconds": round(time.monotonic() - started, 3),
                "per_case": [{
                    "id": r["id"], "answerable": r["answerable"],
                    "baseline_status": previous[r["id"]]["answer"]["status"],
                    "baseline_covered": previous[r["id"]]["answer_gold_covered"],
                    "status": r["answer"]["status"], "covered": r["answer_gold_covered"],
                    "outcome": r["answer"]["diagnostics"].get("outcome"),
                    "lexical_rescued": r["answer"]["diagnostics"].get("qa_lexical_rescued_ids", []),
                } for r in rows],
                "limitations": [
                    "Development comparison after failure inspection, not independent validation.",
                    "Gold coverage is exact labelled-source coverage, not human semantic correctness.",
                    "No new test split was run; independent human annotation remains pending.",
                    "Search ranking unchanged; QA scans 20 ranked candidates and retains at most six.",
                ],
            }
            (output / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            return report
        finally:
            worker.model.cancel()
            engine.close()


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    for name in ("suite", "baseline", "baseline-data", "data", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    report = run(args.suite.resolve(), args.baseline.resolve(), args.baseline_data.resolve(),
                 args.data.resolve(), args.output.resolve())
    print(json.dumps({key: report[key] for key in ("baseline", "candidate", "regressed_ids")}, indent=2))
