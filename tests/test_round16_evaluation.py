import multiprocessing
import time

import pytest

from app.local_model import ModelError
from app.storage import DEFAULT_DATA_DIR
from tools import evaluate_round16 as experiment
from tools import evaluate_round15 as previous
from tools import learning_evaluation as evaluation


def success_worker(question, sources, channel):
    channel.send({"type": "request_started", "method": "POST", "path": "/api/generate"})
    channel.send({"type": "result", "answer": {"insufficient": True, "claims": []}})
    channel.close()


def error_worker(question, sources, channel):
    channel.send({"type": "error", "kind": "model_format_error", "message": "fixture bad format"})
    channel.close()


def silent_worker(question, sources, channel):
    channel.close()


def slow_worker(question, sources, channel):
    channel.send({"type": "request_started", "method": "POST", "path": "/api/generate"})
    time.sleep(30)


@pytest.mark.parametrize("worker,status,kind", [
    (success_worker, "result", None),
    (error_worker, "error", "model_format_error"),
    (silent_worker, "worker_exited_without_result", "model_service_error"),
    (slow_worker, "watchdog_timeout", "model_service_error"),
])
def test_worker_results_faults_and_timeout_leave_no_process(worker, status, kind):
    model = experiment.BoundedLocalModel(seconds=4 if worker == slow_worker else 15, worker=worker)
    started = time.monotonic()
    if kind:
        with pytest.raises(ModelError) as caught:
            model.generate("fixture", [])
        assert caught.value.kind == kind
    else:
        assert model.generate("fixture", []) == {"insufficient": True, "claims": []}
    assert model.trace["status"] == status
    assert model.trace["exitcode"] is not None
    assert all(p.pid != model.trace["pid"] for p in multiprocessing.active_children())
    assert time.monotonic() - started < 22


class FixtureModel:
    trace = {"status": "test_fixture"}

    def request(self, *args, **kwargs):
        return {"models": [{"name": experiment.MODEL, "digest": "test-only"}]}

    def generate(self, question, sources):
        return {"insufficient": True, "claims": []}


@pytest.fixture
def fixed_sample(tmp_path, monkeypatch):
    bundle = evaluation.sample_bundle(tmp_path / "bundle")
    # Synthetic runs need their own current-code seal, not a historical
    # acceptance seal that correctly rejects subsequent runtime changes.
    fixture_seal = tmp_path / "fixture-round15-seal.json"
    evaluation.write_json(fixture_seal, previous.fingerprints())
    monkeypatch.setattr(experiment, "verify_round15", lambda _: previous.verify_seal(fixture_seal))
    monkeypatch.setattr(experiment, "SELECTION", {
        "old20": ("direct-process", "missing-stack", "unrelated-cooking"),
    })
    target = experiment.freeze(tmp_path / "protocol", bundle)
    return bundle, target


def test_known_suite_and_fake_runs_are_marked_read_only_and_do_not_patch_formal(tmp_path, fixed_sample):
    bundle, target = fixed_sample
    database = bundle / "data/library.sqlite3"
    before = database.read_bytes()
    original = evaluation.retrieve
    for mode in experiment.MODES:
        output = experiment.run(bundle, target, mode, FixtureModel())
        report = evaluation.read_json(output / "report.json")
        assert report["execution"] == "test_fixture"
        assert report["status"] == "COMPLETE"
        assert len(report["results"]) == 3
        assert all(r["split"] == "development" for r in report["results"])
        assert report["summary"]["model_service_failures"] == 0
    assert evaluation.retrieve is original
    assert database.read_bytes() == before
    protocol = evaluation.read_json(target / "protocol.json")
    assert len(protocol["origins"]) == 3
    with pytest.raises(FileExistsError):
        experiment.run(bundle, target, "baseline", FixtureModel())
    with pytest.raises(FileExistsError):
        experiment.freeze(target, bundle)


def test_refuse_production_unmarked_and_changed_protocol(tmp_path, fixed_sample, monkeypatch):
    bundle, target = fixed_sample
    with pytest.raises(evaluation.EvaluationError):
        experiment.run(DEFAULT_DATA_DIR, target, "baseline", FixtureModel())
    unmarked = tmp_path / "arbitrary"
    unmarked.mkdir()
    with pytest.raises(OSError):
        experiment.run(unmarked, target, "baseline", FixtureModel())
    assert not list(unmarked.iterdir())
    monkeypatch.setitem(experiment.PARAMETERS, "top_k", 4)
    with pytest.raises(evaluation.EvaluationError, match="变化"):
        experiment.run(bundle, target, "baseline", FixtureModel())
    assert not (target / "baseline").exists()


def diagnostic_row():
    return {
        "answerable": True, "facts": [{"document_id": "a", "page_number": 1, "quote": "原句。"}],
        "sources": [{"source_id": 1, "document_id": "a", "page_number": 1, "text": "原句。"},
                    {"source_id": 2, "document_id": "a", "page_number": 1, "text": "干扰。"}],
        "all_fact_hits": [True], "top_k_fact_hits": [True],
        "model_called": True, "status": "FAILED", "outcome": "answer_validation_error",
    }


def test_diagnostics_separate_selection_rule_and_service_and_do_not_claim_semantics():
    row = diagnostic_row()
    row["raw_model_result"] = {"claims": [{"source_id": 2, "text": "干扰。"}]}
    assert experiment.review_flags(row)["flags"] == ["model_selection_gold_gap"]
    row["raw_model_result"]["claims"] = [{"source_id": 1, "text": "原句。"}]
    assert experiment.review_flags(row)["flags"] == ["validation_failed_despite_gold_selected"]
    row.update(model_called=False, status="INSUFFICIENT")
    row.pop("raw_model_result")
    assert experiment.review_flags(row)["flags"] == ["precheck_blocked_despite_gold"]
    row.update(model_called=True, status="FAILED", outcome="model_service_error")
    assert experiment.review_flags(row)["flags"] == ["model_service_error"]
    row.update(all_fact_hits=[False], top_k_fact_hits=[False])
    assert experiment.review_flags(row)["flags"] == [
        "retrieval_gold_missing_in_final_pool", "model_service_error",
    ]
    row.update(answerable=False, facts=[], status="COMPLETE", outcome="extractive_answer")
    assert experiment.review_flags(row)["flags"] == ["unsupported_completion_needs_review"]


def test_parent_model_adapter_cannot_generate_or_download():
    model = experiment.BoundedLocalModel()
    with pytest.raises(ValueError):
        model.request("POST", "/api/pull", {"model": "anything"})
