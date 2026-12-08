"""Verify handoff evidence, unchanged runtime, and historical reports without inference."""

import argparse
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import evaluate_round18 as previous


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def files(directory):
    return {p.relative_to(directory).as_posix(): digest(p) for p in directory.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", required=True, type=Path)
    args = parser.parse_args()
    baseline = args.baseline.resolve()
    target = ROOT / "docs/evaluations/round19"
    output = target / "audit.json"
    if output.exists():
        raise FileExistsError("Do not overwrite handoff evidence.")
    runtime = {}
    for folder in ("app", "static", "assets"):
        expected, current = files(baseline / folder), files(ROOT / folder)
        if not expected or current != expected:
            raise RuntimeError(f"{folder} changed after the handoff baseline.")
        runtime[folder] = current
    for name in ("start.cmd", "start.ps1", "stop.cmd", "run.py",
                 "requirements.txt", "requirements-dev.txt"):
        if digest(baseline / name) != digest(ROOT / name):
            raise RuntimeError(f"Runtime entry or dependency changed: {name}")
    historical = files(baseline / "docs/evaluations")
    for name, value in historical.items():
        path = ROOT / "docs/evaluations" / name
        if not path.is_file() or digest(path) != value:
            raise RuntimeError(f"Historical evidence changed: {name}")
    with previous.config("after"):
        seal = previous.runner.verify()
    reports = {name: json.loads((target / f"{name}.json").read_text(encoding="utf-8"))
               for name in ("workflow", "startup", "backup-browser", "formal-browser", "preservation")}
    for name in ("workflow", "startup", "backup-browser", "formal-browser"):
        if reports[name]["status"] != "PASS":
            raise RuntimeError(f"Acceptance did not pass: {name}")
    workflow = reports["workflow"]
    assert workflow["all_ten_tables_exact_after_restart"] and workflow["overview_exact_after_restart"]
    assert workflow["script_errors"] == [] and workflow["external_requests"] == []
    assert workflow["saved_qa_fixtures"] == 0
    assert workflow["installed_model"]["digest"] == seal["digest"]
    assert len(workflow["real_model_calls"]) == 3
    for call in workflow["real_model_calls"]:
        assert call["real_local_inference"] is True and call["model"] == seal["model"]
        chosen = call["raw_result"]["selection"]
        assert chosen
        for claim in call["raw_result"]["claims"]:
            source = next(s for s in call["sources"] if s["source_id"] == claim["source_id"])
            assert source["text"] == claim["text"] and source["page_number"] == 2
    restored = reports["backup-browser"]
    assert all(restored[name] for name in (
        "cancelled_unchanged", "stale_tab_blocked", "repeated_restore_idempotent",
        "all_ten_tables_exact", "pdf_bytes_exact", "overview_exact", "actual_restart",
        "interrupted_restore_rolled_back",
    ))
    assert restored["abrupt_restore_exit"] == 73 and restored["inference_calls"] == 0
    readonly = reports["formal-browser"]
    assert readonly["formal_library"] and readonly["writes"] == []
    assert readonly["errors"] == [] and readonly["external"] == []
    assert reports["preservation"]["no_test_records_in_production"]
    assert reports["preservation"]["production_restore"] is False
    test_result = ROOT.parent.parent / "work/round19-full-tests.xml"
    suites = ET.parse(test_result).getroot()
    totals = {key: sum(int(s.attrib.get(key, "0")) for s in suites.iter("testsuite"))
              for key in ("tests", "errors", "failures", "skipped")}
    assert totals == {"tests": 310, "errors": 0, "failures": 0, "skipped": 0}
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "baseline": str(baseline), "status": "PASS",
        "runtime_static_assets_entrypoints_dependencies_unchanged": True,
        "runtime_sha256": runtime, "round18_after_seal_still_valid": True,
        "historical_evaluation_files_unchanged": len(historical),
        "evidence_sha256": {f"{name}.json": digest(target / f"{name}.json") for name in reports},
        "pytest": {**totals, "xml": str(test_result), "sha256": digest(test_result)},
        "real_model_calls_this_round": 3, "saved_qa_fixtures_in_workflow": 0,
        "backup_qa_records_are_fixtures": True, "backup_model_calls": 0,
        "formal_browser_writes": 0, "formal_restore": False,
        "new_unseen_question_evaluation_this_round": False,
        "limits": "Workflow checks do not repair or regrade Round18 selection failures or establish semantic accuracy.",
    }
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "runtime_sha256"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
