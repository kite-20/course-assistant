"""Reproducible four-way retrieval ablation and optional actual-model answers."""

import argparse
import hashlib
import json
import math
import os
import platform
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.maintenance import single_library_process
from app.qa import QAWorker
from app.rag.config import RagConfig
from app.rag.engine import HybridEngine
from app.storage import Storage, utc_now
from app.text_tasks import PARSER_POLICY
from tools.evaluate_hybrid import fact_matches, hit, ingest, validate_suite

MODES = ("vector", "bm25", "rrf", "hybrid")


def relevant(source, fact):
    return fact_matches(source, fact)


def retrieval_metrics(sources, gold):
    remaining = set(range(len(gold)))
    first_rank, dcg = None, 0.0
    for rank, source in enumerate(sources, 1):
        found = {index for index in remaining if relevant(source, gold[index])}
        if found:
            first_rank = first_rank or rank
            dcg += len(found) / math.log2(rank + 1)
            remaining -= found
    # A passage can cover several facts. Normalize against the best possible
    # ranking of unique gold pages, rather than rewarding duplicate chunks.
    gains = {}
    for fact in gold:
        key = (fact["filename"], fact["page_number"])
        gains[key] = gains.get(key, 0) + 1
    ideal = sum(gain / math.log2(rank + 1)
                for rank, gain in enumerate(sorted(gains.values(), reverse=True)[:5], 1))
    return {
        "complete_hit": not remaining,
        "fact_recall": (len(gold) - len(remaining)) / len(gold),
        "reciprocal_rank": 1 / first_rank if first_rank else 0.0,
        "ndcg": min(1.0, dcg / ideal) if ideal else 0.0,
    }


def wilson(successes, total):
    if not total:
        return [0.0, 0.0]
    z = 1.96
    p = successes / total
    center = (p + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return [round(max(0, center - half), 4), round(min(1, center + half), 4)]


def summarize(rows):
    positives = [row for row in rows if row["answerable"]]
    result = {"questions": len(rows), "answerable": len(positives)}
    for mode in MODES:
        values = [row[mode] for row in positives]
        successes = sum(value["complete_hit"] for value in values)
        times = [row[mode]["seconds"] * 1000 for row in rows]
        result[mode] = {
            "complete_hits_at_5": successes, "denominator": len(values),
            "complete_hit_rate_at_5": successes / len(values) if values else None,
            "wilson_95_interval": wilson(successes, len(values)),
            **{key + "_at_5": float(np.mean([v[key] for v in values])) if values else None
               for key in ("fact_recall", "reciprocal_rank", "ndcg")},
            "latency_ms_p50": round(float(np.percentile(times, 50)), 3) if times else None,
            "latency_ms_p95": round(float(np.percentile(times, 95)), 3) if times else None,
        }
    if rows and "answer" in rows[0]:
        negatives = [row for row in rows if not row["answerable"]]
        result["answers"] = {
            "gold_fully_covered": sum(row["answer_gold_covered"] for row in positives),
            "answerable_denominator": len(positives),
            "answerable_refused": sum(row["answer"]["status"] == "INSUFFICIENT" for row in positives),
            "unanswerable_refused": sum(row["answer"]["status"] == "INSUFFICIENT" for row in negatives),
            "unanswerable_denominator": len(negatives),
            "failed": sum(row["answer"]["status"] == "FAILED" for row in rows),
            "unsupported_completions": sum(
                row["answer"]["status"] == "COMPLETE" and not row["answerable"] for row in rows),
        }
    return result


def run(suite_path, data_dir, output, answers=False):
    suite_bytes = suite_path.read_bytes()
    suite = json.loads(suite_bytes)
    validate_suite(suite)
    if output.exists() or (data_dir.exists() and any(data_dir.iterdir())):
        raise ValueError("Use new output and empty isolated data directories; existing runs are preserved.")
    if any(case.get("split") not in {"development", "test"} for case in suite["cases"]):
        raise ValueError("Each real-corpus case requires a pre-frozen development/test split.")
    runtime_files = sorted((ROOT / "app").rglob("*.py")) + [
        Path(__file__).resolve(), ROOT / "tools/evaluate_hybrid.py",
    ]
    runtime_hashes = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in runtime_files}
    output.mkdir(parents=True)
    storage = Storage(data_dir)
    rows = []
    with single_library_process(storage.root):
        storage.initialize()
        course_id = ingest(storage, suite, suite_path)
        # Evaluation must never replace the application's PostgreSQL snapshots.
        config = replace(RagConfig.from_env(data_dir),
                         database_url="sqlite:///" + (data_dir / "knowledge.sqlite3").as_posix())
        engine = HybridEngine(storage, config)
        engine.initialize()
        worker = QAWorker(storage)
        worker.retriever = engine.retrieve_for_qa
        worker.result_recorder = engine.repository.record
        started = time.monotonic()
        try:
            state, coverage = engine.ensure_index(course_id)
            cold_seconds = time.monotonic() - started
            frozen_revision, frozen_embedding = state["revision"], state["embedding"]
            for index, case in enumerate(suite["cases"]):
                row = {key: case.get(key) for key in
                       ("id", "question", "answerable", "gold", "split", "tags")}
                order = MODES[index % len(MODES):] + MODES[:index % len(MODES)]
                for mode in order:
                    tick = time.monotonic()
                    result = engine.search(course_id, case["question"], mode, 5, record=False)
                    elapsed = time.monotonic() - tick
                    if (result["revision"] != frozen_revision
                            or result["diagnostics"]["embedding"] != frozen_embedding):
                        raise ValueError("Corpus or embedding changed during the comparison.")
                    row[mode] = {
                        **(retrieval_metrics(result["sources"], case["gold"])
                           if case["answerable"] else {}),
                        "seconds": elapsed, "sources": result["sources"],
                        "diagnostics": result["diagnostics"],
                    }
                if answers:
                    job = worker.submit(course_id, case["question"])
                    worker.step()
                    answer = worker.get(course_id, job["id"])
                    row["answer"] = answer
                    selected = {claim["source_id"] for claim in answer["claims"]}
                    row["answer_gold_covered"] = bool(
                        case["answerable"] and answer["status"] == "COMPLETE"
                        and hit([s for s in answer["sources"] if s["source_id"] in selected], case["gold"]))
                rows.append(row)
                with (output / "details.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(f"{index + 1}/{len(suite['cases'])} {case['id']}", flush=True)
            if runtime_hashes != {
                path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in runtime_files
            }:
                raise ValueError("Runtime code changed during evaluation; do not publish this run.")
            embedding = {**frozen_embedding, "name": Path(frozen_embedding["name"]).name
                         if Path(frozen_embedding["name"]).is_dir() else frozen_embedding["name"]}
            report = {
                "status": "COMPLETE", "created_at": utc_now(), "purpose": suite["purpose"],
                "suite_sha256": hashlib.sha256(suite_bytes).hexdigest(),
                "runtime_sha256": runtime_hashes, "embedding": embedding, "parser": PARSER_POLICY,
                "documents": len(suite["documents"]),
                "physical_pages": sum(d["physical_pages"] for d in suite["documents"]),
                "searchable_pages": coverage["searchable_pages"], "chunks": len(state["sources"]),
                "cold_index_seconds": round(cold_seconds, 3),
                "total_seconds": round(time.monotonic() - started, 3),
                "platform": {"system": platform.system(), "python": platform.python_version()},
                "inference_cpu_threads": int(os.getenv("RAG_CPU_THREADS", "4")),
                "answers_executed": answers, "storage": "isolated-sqlite",
                "annotation_review": suite.get("annotation_review"),
                "summary": summarize(rows),
                "splits": {split: summarize([row for row in rows if row["split"] == split])
                           for split in ("development", "test")},
                "tags": {tag: summarize([row for row in rows if tag in (row.get("tags") or [])])
                         for tag in sorted({tag for row in rows for tag in (row.get("tags") or [])})},
                "limitations": [
                    "Agent-authored labels require independent human review.",
                    "Small local corpus; not the original resume corpus or its reported results.",
                    "Complete-hit scoring uses specified gold evidence; equivalent unlabelled passages can be missed.",
                    "Latency is single-process warm-query latency on this machine, not a throughput capacity claim.",
                    "No private PDFs, source paths, excerpts or raw answers are included in the public summary.",
                ],
            }
            (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            return report
        finally:
            worker.model.cancel()
            engine.close()


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--answers", action="store_true")
    args = parser.parse_args()
    report = run(args.suite.resolve(), args.data.resolve(), args.output.resolve(), args.answers)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
