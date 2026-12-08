import pytest

from app.local_model import LocalModel
from app.storage import DEFAULT_DATA_DIR
from tools import learning_evaluation as evaluation
from tools.evaluate_round14 import MODES, run


def test_experiment_reuses_scorer_without_network_writes_or_overwrites(tmp_path, monkeypatch):
    bundle = evaluation.sample_bundle(tmp_path / "bundle")
    database = bundle / "data/library.sqlite3"
    original = database.read_bytes()
    original_retriever = evaluation.retrieve
    monkeypatch.setattr(LocalModel, "request",
                        lambda *_: pytest.fail("Ranking experiment must not call any model endpoint."))
    output = run(bundle, None, tmp_path / "results")
    assert evaluation.retrieve is original_retriever
    assert database.read_bytes() == original
    seal = evaluation.read_json(output / "implementation.json")
    assert seal["code_sha256"]["tools/learning_evaluation.py"] == evaluation.checksum(
        evaluation.ROOT / "tools/learning_evaluation.py",
    )
    for mode in MODES:
        report = evaluation.read_json(output / mode / "report.json")
        assert report["status"] == "COMPLETE"
        assert len(report["results"]) == 12
        assert report["summary"]["model_calls"] == 0
        assert report["summary"]["pipeline_insufficient"] is None
        assert report["summary"]["retrieval_failures"] == 0
    with pytest.raises(FileExistsError):
        run(bundle, None, output)


def test_experiment_refuses_production_and_unmarked_paths_before_creating_lock(tmp_path):
    with pytest.raises(evaluation.EvaluationError):
        run(DEFAULT_DATA_DIR, None, tmp_path / "never-created")
    arbitrary = tmp_path / "not-bundle"
    arbitrary.mkdir()
    with pytest.raises(OSError):
        run(arbitrary, None, tmp_path / "never-created")
    assert not (tmp_path / "never-created").exists()
    assert list(arbitrary.iterdir()) == []
