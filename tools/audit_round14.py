"""Read-only audit of completed ranking experiments; never rerun or tune them."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.retrieval import MAX_CHARACTERS, MAX_PAGES, MAX_PASSAGE, MAX_SOURCES
from tools import learning_evaluation as evaluation
from tools.evaluate_round14 import CODE, MODES, PARAMETERS

TARGET = ROOT / "docs/evaluations/round14"


def audit():
    target = TARGET / "audit.json"
    if target.exists():
        raise ValueError("Refusing to overwrite prior audit.")
    result = {}
    for name, prior in (("old20", "retrieval"), ("regression13", "new-retrieval")):
        directory = TARGET / name
        seal = evaluation.read_json(directory / "implementation.json")
        assert seal["code_sha256"] == {p: evaluation.checksum(ROOT / p) for p in CODE}
        assert seal["parameters"] == PARAMETERS
        reports = {mode: evaluation.read_json(directory / mode / "report.json") for mode in MODES}
        for mode, report in reports.items():
            assert report["status"] == "COMPLETE"
            assert report["code_sha256"] == seal["code_sha256"]
            assert report["suite_sha256"] == seal["suite_sha256"]
            assert report["corpus_sha256"] == seal["corpus_sha256"]
            assert report["model"] is None and report["mode"] == "retrieval_only"
            assert report["summary"]["model_calls"] == 0
            assert report["summary"]["retrieval_failures"] == 0
            _, storage, corpus = evaluation.load_bundle(Path(report["bundle"]))
            suite = evaluation.Suite.model_validate(evaluation.read_json(report["suite"]))
            assert evaluation.validate_suite(suite, corpus) == report["corpus_sha256"]
            assert report["summary"] == evaluation.summarize(report["results"], False)
            assert [r["id"] for r in report["results"]] == [c.id for c in suite.cases]
            for row, case in zip(report["results"], suite.cases):
                evaluation.verify_sources(storage, corpus, case, row["sources"])
                assert len(row["sources"]) <= MAX_SOURCES
                assert len({(s["document_id"], s["page_number"]) for s in row["sources"]}) <= MAX_PAGES
                assert sum(len(s["text"]) for s in row["sources"]) <= MAX_CHARACTERS
                assert all(len(s["text"]) <= MAX_PASSAGE for s in row["sources"])
                assert row["top_k_fact_hits"] == evaluation.fact_hits(case.facts, row["sources"][:5])
                assert not row["claims"] and not row["model_called"]
        baseline = reports["baseline"]
        previous = evaluation.read_json(ROOT / f"docs/evaluations/round13/{prior}/report.json")
        assert evaluation.compare_reports(
            ROOT / f"docs/evaluations/round13/{prior}/report.json",
            directory / "baseline/report.json",
        )["same_corpus_suite_k_mode_and_model"]
        assert len(previous["results"]) == len(baseline["results"])
        assert all(a["id"] == b["id"] and a["sources"] == b["sources"]
                   and a["diagnostics"] == b["diagnostics"] and a["top_k_fact_hits"] == b["top_k_fact_hits"]
                   for a, b in zip(previous["results"], baseline["results"]))
        result[name] = {
            "baseline_matches_round13_every_source_diagnostic_and_fact_hit": True,
            "code_parameters_and_scorer_fixed": True,
            "no_model_calls": True, "source_integrity_course_current_version_and_budgets": True,
            "summaries": {mode: report["summary"] for mode, report in reports.items()},
            "timings_seconds": {
                mode: round(sum(r["retrieval_seconds"] for r in report["results"]), 6)
                for mode, report in reports.items()
            },
        }
    evaluation.write_json(target, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    audit()
