"""Audit saved first-run reports without rerunning retrieval or tuning code."""

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.independent_retrieval import identity
from app.retrieval import MAX_CHARACTERS, MAX_PAGES, MAX_PASSAGE, MAX_SOURCES
from tools import learning_evaluation as evaluation
from tools.evaluate_round15 import CODE, MODES, PARAMETERS, TARGET, verify_seal


def audit():
    destination = TARGET / "audit.json"
    if destination.exists():
        raise FileExistsError("Refusing to overwrite saved audit.")
    seal = verify_seal(TARGET / "implementation-seal.json")
    freeze = evaluation.read_json(TARGET / "frozen/freeze.json")
    assert datetime.fromisoformat(freeze["created_at"]) < datetime.fromisoformat(seal["created_at"])
    assert seal["code_sha256"]["tools/learning_evaluation.py"] == (
        "e15a0edaf2674124bfaa518e3c80ac4ab10959af5e22e79c814fd6a2f0ef9c44"
    )
    results = {}
    for group in ("old20", "regression13", "new10"):
        directory = TARGET / group
        implementation = evaluation.read_json(directory / "implementation.json")
        assert implementation["code_sha256"] == seal["code_sha256"]
        assert implementation["parameters"] == PARAMETERS
        assert evaluation.read_json(directory / "pre-run-seal.json") == seal
        for name in CODE:
            assert evaluation.checksum(directory / "code" / name) == seal["code_sha256"][name]
        reports = {}
        failures = []
        for mode in MODES:
            report = evaluation.read_json(directory / mode / "report.json")
            reports[mode] = report
            assert report["status"] == "COMPLETE"
            assert report["code_sha256"] == seal["code_sha256"]
            assert report["experiment"] == PARAMETERS
            assert report["suite_sha256"] == implementation["suite_sha256"]
            assert report["corpus_sha256"] == freeze["corpus_sha256"]
            assert datetime.fromisoformat(report["created_at"]) > datetime.fromisoformat(seal["created_at"])
            assert report["model"] is None and report["embedding"] is None
            assert report["mode"] == "retrieval_only" and report["top_k"] == 5
            assert report["summary"] == evaluation.summarize(report["results"], False)
            assert report["summary"]["model_calls"] == 0
            assert report["summary"]["pipeline_insufficient"] is None
            _, storage, corpus = evaluation.load_bundle(report["bundle"])
            suite = evaluation.Suite.model_validate(evaluation.read_json(report["suite"]))
            assert evaluation.validate_suite(suite, corpus) == report["corpus_sha256"]
            assert hashlib.sha256(evaluation.canonical(suite.model_dump())).hexdigest() == report["suite_sha256"]
            if group == "new10":
                assert report["suite_sha256"] == freeze["suite_sha256"]
            assert [r["id"] for r in report["results"]] == [c.id for c in suite.cases]
            for row, case in zip(report["results"], suite.cases):
                sources = row["sources"]
                evaluation.verify_sources(storage, corpus, case, sources)
                assert len(sources) <= MAX_SOURCES
                assert len({identity(s) for s in sources}) == len(sources)
                assert [s["source_id"] for s in sources] == list(range(1, len(sources) + 1))
                assert len({(s["document_id"], s["page_number"]) for s in sources}) <= MAX_PAGES
                assert sum(len(s["text"]) for s in sources) <= MAX_CHARACTERS
                assert all(len(s["text"]) <= MAX_PASSAGE for s in sources)
                assert row["top_k_fact_hits"] == evaluation.fact_hits(case.facts, sources[:5])
                assert row["all_fact_hits"] == evaluation.fact_hits(case.facts, sources)
                assert not row["claims"] and not row["model_called"]
                if row.get("retrieval_error") or (case.answerable and not all(row["top_k_fact_hits"])):
                    failures.append({
                        "mode": mode, "id": case.id, "question": case.question,
                        "facts": row["facts"], "top5_hits": row["top_k_fact_hits"],
                        "returned6_hits": row["all_fact_hits"],
                        "stage": "retrieval_error" if row.get("retrieval_error") else
                        "top5_ranking_miss" if all(row["all_fact_hits"]) else "final_returned_pool_miss",
                        "error": row.get("retrieval_error"),
                        "gold_ranks": [
                            [i for i, source in enumerate(sources, 1)
                             if evaluation.fact_hits([fact], [source])[0]]
                            for fact in case.facts
                        ],
                    })
        if group != "new10":
            for current, previous in (
                ("baseline", "baseline"), ("prefiltered_bm25", "bm25"),
                ("prefiltered_rrf", "hybrid"),
            ):
                prior = evaluation.read_json(
                    ROOT / f"docs/evaluations/round14/{group}/{previous}/report.json",
                )
                now = reports[current]
                assert prior["suite_sha256"] == now["suite_sha256"]
                assert prior["corpus_sha256"] == now["corpus_sha256"]
                assert len(prior["results"]) == len(now["results"])
                assert all(
                    all(a[key] == b[key] for key in (
                        "id", "sources", "diagnostics", "top_k_fact_hits", "all_fact_hits",
                        "reciprocal_rank_at_k",
                    )) for a, b in zip(prior["results"], now["results"])
                )
        results[group] = {
            "controls_match_round14": group != "new10",
            "source_integrity_course_current_run_budgets": True,
            "fixed_code_scorer_parameters_and_questions": True,
            "summaries": {mode: report["summary"] for mode, report in reports.items()},
            "timings_seconds": {
                mode: round(sum(r["retrieval_seconds"] for r in report["results"]), 6)
                for mode, report in reports.items()
            },
            "failures": failures,
        }
    evaluation.write_json(destination, {
        "seal_verified": True, "no_model_calls": True, "groups": results,
        "limits": "Returned6 is the final budgeted pool, not the full BM25 top20 or all corpus passages. "
                  "Exact quote coverage is not semantic accuracy. No refusal or answer evaluation.",
    })
    print(json.dumps({
        group: {"failures": len(value["failures"]), "summaries": value["summaries"]}
        for group, value in results.items()
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    audit()
