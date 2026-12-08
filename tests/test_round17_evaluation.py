"""Protocol protection with synthetic temporary files; no model calls."""

import pytest

from tools import evaluate_round17 as experiment
from tools import learning_evaluation as ev


@pytest.fixture
def sealed(tmp_path, monkeypatch):
    monkeypatch.setattr(experiment, "TARGET", tmp_path)
    monkeypatch.setattr(experiment, "fingerprints", lambda: {"code": "fixed"})
    frozen = tmp_path / "frozen"
    frozen.mkdir()
    for name in ("new", "known", "old20"):
        ev.write_json(frozen / f"{name}.json", {"synthetic": name})
    ev.write_json(frozen / "freeze.json", {
        "questions_sha256": {name: ev.checksum(frozen / f"{name}.json")
                             for name in ("new", "known", "old20")},
    })
    experiment.seal()
    return tmp_path


def test_seal_refuses_replacement_and_new_question_mutation(sealed):
    assert experiment.verify()["model"] == "qwen2:1.5b"
    before = (sealed / "implementation-seal.json").read_bytes()
    with pytest.raises(FileExistsError):
        experiment.seal()
    assert before == (sealed / "implementation-seal.json").read_bytes()
    ev.write_json(sealed / "frozen/new.json", {"changed": True})
    with pytest.raises(ev.EvaluationError, match="questions"):
        experiment.verify()


def test_changed_runtime_or_freeze_is_not_accepted(sealed, monkeypatch):
    monkeypatch.setattr(experiment, "fingerprints", lambda: {"code": "changed"})
    with pytest.raises(ev.EvaluationError, match="changed"):
        experiment.verify()
    monkeypatch.setattr(experiment, "fingerprints", lambda: {"code": "fixed"})
    ev.write_json(sealed / "frozen/freeze.json", {"changed": True})
    with pytest.raises(ev.EvaluationError, match="changed"):
        experiment.verify()
