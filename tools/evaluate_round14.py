"""Compare fixed local ranking modes with the unchanged original gold scorer."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.lexical_ranking import BM25_B, BM25_K1, RRF_K
from app.maintenance import single_library_process
from app.retrieval import retrieve
from tools import learning_evaluation as evaluation

MODES = {
    "baseline": "local-ngrams-context-v2",
    "score": "prefiltered-ngrams-score-v1",
    "bm25": "prefiltered-bm25-v1",
    "hybrid": "prefiltered-ngrams-bm25-rrf-v1",
}
CODE = (
    "app/retrieval.py", "app/lexical_ranking.py", "app/qa.py", "app/local_model.py",
    "tools/learning_evaluation.py", "tools/evaluate_round14.py",
)
PARAMETERS = {
    "bm25_k1": BM25_K1, "bm25_b": BM25_B, "rrf_k": RRF_K, "rrf_weights": [1, 1],
    "tokenizer": "Chinese unigrams+bigrams; lowercase ASCII identifiers; query fillers removed",
    "statistics": "all eligible body passages within current course snapshot, including nonmatches",
    "shared": "same original passage splitter, query candidate matching and semantic-looking heuristics",
    "limits": "6 sources, 4 pages, 2400 characters, 600 characters per passage; original scan/time budget",
    "control": "score removes baseline relative score floor and diversity bonuses; BM25/RRF do likewise",
    "meaning": "prefiltered lexical reranking experiment; no independent full-corpus BM25 recall or vectors",
    "privacy": "no model calls, downloads, dependencies or network required",
    "question_use": "both suites are known development/regression questions in round14; no unseen claim",
}


def run(bundle_path, suite_path, output):
    bundle = evaluation.outside_production(bundle_path)
    if evaluation.read_json(bundle / "marker.json") != evaluation.MARKER:
        raise evaluation.EvaluationError("不是隔离评测资料库。")
    with single_library_process(bundle / "data"):
        bundle, storage, corpus = evaluation.load_bundle(bundle)
        suite_path = Path(suite_path or bundle / "questions.json")
        suite = evaluation.Suite.model_validate(evaluation.read_json(suite_path))
        corpus_hash = evaluation.validate_suite(suite, corpus)
        target = evaluation.new_directory(output, prefix="round14")
        seal = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "parameters": PARAMETERS, "corpus_sha256": corpus_hash,
            "suite_sha256": hashlib.sha256(evaluation.canonical(suite.model_dump())).hexdigest(),
            "code_sha256": {name: evaluation.checksum(ROOT / name) for name in CODE},
        }
        evaluation.write_json(target / "implementation.json", seal)
        for name in CODE:
            copy = target / "code" / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes((ROOT / name).read_bytes())
        reports = {}
        for mode, label in MODES.items():
            destination = target / mode
            destination.mkdir()
            report = {
                "version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
                "corpus_sha256": corpus_hash, "suite_sha256": seal["suite_sha256"],
                "bundle": str(bundle), "suite": str(suite_path.resolve()), "top_k": 5,
                "retriever": label, "mode": "retrieval_only",
                "metric_protocol": "exact-fact-passages-v1", "embedding": None, "model": None,
                "provenance": evaluation.read_json(bundle / "provenance.json"),
                "code_sha256": seal["code_sha256"], "experiment": PARAMETERS,
                "status": "RUNNING", "results": [],
            }

            def save():
                report["summary"] = evaluation.summarize(report["results"], False)
                evaluation.write_json(destination / "report.json", report)
                (destination / "report.md").write_text(
                    evaluation.report_markdown(report), encoding="utf-8",
                )

            save()
            # Injection is confined to this separate evaluation process. The
            # scorer, gold and formal application's default mode stay intact.
            with patch.object(evaluation, "retrieve",
                              lambda s, c, q: retrieve(s, c, q, mode=mode)):
                for case in suite.cases:
                    row = evaluation.evaluate_case(storage, corpus, case, 5)
                    report["results"].append(row)
                    save()
            evaluation.load_bundle(bundle)
            report["status"] = "COMPLETE"
            save()
            reports[mode] = report
            print(json.dumps({"mode": mode, "summary": report["summary"]},
                             ensure_ascii=False), flush=True)
        if seal["code_sha256"] != {name: evaluation.checksum(ROOT / name) for name in CODE}:
            raise evaluation.EvaluationError("运行期间代码发生变化，本次比较无效。")
        comparisons = {}
        baseline = reports["baseline"]
        for mode in MODES.keys() - {"baseline"}:
            comparisons[mode] = {
                "same_corpus_questions_k_scorer": True,
                "baseline_summary": baseline["summary"], "summary": reports[mode]["summary"],
                "questions": [{
                    "id": a["id"], "question": a["question"], "answerable": a["answerable"],
                    "before": a["top_k_fact_hits"], "after": b["top_k_fact_hits"],
                    "before_mrr": a["reciprocal_rank_at_k"], "after_mrr": b["reciprocal_rank_at_k"],
                    "before_seconds": a["retrieval_seconds"], "after_seconds": b["retrieval_seconds"],
                    "before_error": a.get("retrieval_error"), "after_error": b.get("retrieval_error"),
                } for a, b in zip(baseline["results"], reports[mode]["results"])],
            }
        evaluation.write_json(target / "comparison.json", comparisons)
        return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--suite", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({"directory": str(run(args.bundle, args.suite, args.output))},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
