import pytest

from app.local_model import LocalModel
from app.storage import DEFAULT_DATA_DIR
from tools import evaluate_round14 as engine
from tools import evaluate_round15 as experiment
from tools import learning_evaluation as evaluation


@pytest.fixture(autouse=True)
def isolated_sealing_target(tmp_path, monkeypatch):
    monkeypatch.setattr(experiment, "TARGET", tmp_path / "experiment")


def test_sealed_experiment_reuses_scorer_without_model_or_writes(tmp_path, monkeypatch):
    bundle = evaluation.sample_bundle(tmp_path / "bundle")
    database = bundle / "data/library.sqlite3"
    original = database.read_bytes()
    original_retriever, original_modes = evaluation.retrieve, engine.MODES
    seal = experiment.create_seal(tmp_path / "seal.json")
    monkeypatch.setattr(LocalModel, "request",
                        lambda *_: pytest.fail("Retrieval experiment must not call model."))
    output = experiment.run(bundle, None, tmp_path / "results", seal)
    assert evaluation.retrieve is original_retriever
    assert engine.MODES is original_modes
    assert database.read_bytes() == original
    assert evaluation.read_json(output / "pre-run-seal.json") == evaluation.read_json(seal)
    for mode in experiment.MODES:
        report = evaluation.read_json(output / mode / "report.json")
        assert report["status"] == "COMPLETE"
        assert report["summary"]["model_calls"] == 0
        assert report["summary"]["retrieval_failures"] == 0
        assert report["summary"]["pipeline_insufficient"] is None
        assert len(report["results"]) == 12
    with pytest.raises(FileExistsError):
        experiment.run(bundle, None, output, seal)
    with pytest.raises(FileExistsError):
        experiment.create_seal(seal)


def test_sealed_experiment_rejects_changed_parameters_and_production(tmp_path, monkeypatch):
    seal = experiment.create_seal(tmp_path / "seal.json")
    with pytest.raises(evaluation.EvaluationError):
        experiment.run(DEFAULT_DATA_DIR, None, tmp_path / "never", seal)
    unmarked = tmp_path / "unmarked"
    unmarked.mkdir()
    with pytest.raises(OSError):
        experiment.run(unmarked, None, tmp_path / "never", seal)
    assert not list(unmarked.iterdir())
    monkeypatch.setitem(experiment.PARAMETERS, "rrf_k", 59)
    with pytest.raises(evaluation.EvaluationError, match="不一致"):
        experiment.run(unmarked, None, tmp_path / "never", seal)
    assert not (tmp_path / "never").exists()


def test_refuses_sealing_after_new_results_exist(tmp_path):
    (experiment.TARGET / "new10").mkdir(parents=True)
    with pytest.raises(evaluation.EvaluationError, match="已经存在"):
        experiment.create_seal(tmp_path / "late-seal.json")
    assert not (tmp_path / "late-seal.json").exists()
