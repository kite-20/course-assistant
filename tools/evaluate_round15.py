"""Sealed independent-recall experiment using the unchanged original scorer."""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.independent_retrieval import (
    MAX_POOL_PASSAGES, RECALL_DEPTH, RETRIEVAL_SECONDS, retrieve_independent,
)
from app.lexical_ranking import BM25_B, BM25_K1, RRF_K
from app.retrieval import retrieve
from tools import evaluate_round14 as engine
from tools import learning_evaluation as evaluation

TARGET = ROOT / "docs/evaluations/round15"
MODES = {
    "baseline": "local-ngrams-context-v2",
    "prefiltered_bm25": "prefiltered-bm25-v1",
    "prefiltered_rrf": "prefiltered-ngrams-bm25-rrf-v1",
    "independent_bm25": "independent-bm25-v1",
    "independent_rrf": "baseline-independent-bm25-rrf-v1",
}
CODE = engine.CODE + (
    "app/independent_retrieval.py", "tools/evaluate_round15.py", "docs/plan-round15.md",
)
PARAMETERS = {
    "bm25_k1": BM25_K1, "bm25_b": BM25_B, "rrf_k": RRF_K, "rrf_weights": [1, 1],
    "tokenizer": "Chinese unigrams+bigrams; lowercase ASCII identifiers; query fillers removed",
    "statistics": "all structurally eligible current-course body passages, including nonmatches",
    "independent": "no query-specific subject/definition/algorithm/numeric candidate filters",
    "shared": "original structural splitter, reference-tail suppression, course and current-run checks",
    "lanes": f"baseline actual final <=6 sources; independent BM25 positive-score top {RECALL_DEPTH}",
    "ties": "descending score, then document/page/run/hash/offset/length identity",
    "snapshot": "one read transaction for both lanes; current reextraction batch only; no saved index",
    "limits": "6 sources, 4 pages, 2400 characters, 600 per passage, 12000000 scanned characters",
    "pool_limit": MAX_POOL_PASSAGES, "seconds_limit": RETRIEVAL_SECONDS,
    "budget_failure": "explicit error, never silently return a partial scan",
    "controls": "baseline, round14 prefiltered BM25 and prefiltered RRF",
    "meaning": "independent lexical recall, no vectors, neural reranking or answer-quality evaluation",
    "privacy": "no model calls, downloads, dependencies or network required",
    "question_use": "old20/regression13 known; new10 frozen before runtime edits, same textbook, agent-authored",
    "decision": "formal QA default stays baseline; no tuning after sealed evaluation",
}
FROZEN = (
    "docs/evaluations/round15/frozen/questions.json",
    "docs/evaluations/round15/frozen/ostep-round15-spec.json",
    "docs/evaluations/round15/frozen/freeze.json",
    "evaluation/ostep-round15-spec.json",
)


def dispatch(storage, course, question, mode="baseline"):
    if mode in {"independent_bm25", "independent_rrf"}:
        return retrieve_independent(
            storage, course, question, "bm25" if mode == "independent_bm25" else "rrf",
        )
    return retrieve(storage, course, question, {
        "baseline": "baseline", "prefiltered_bm25": "bm25", "prefiltered_rrf": "hybrid",
    }[mode])


def fingerprints():
    return {
        "parameters": PARAMETERS,
        "code_sha256": {name: evaluation.checksum(ROOT / name) for name in CODE},
        "frozen_sha256": {name: evaluation.checksum(ROOT / name) for name in FROZEN},
    }


def create_seal(path):
    path = evaluation.outside_production(path)
    if path.exists():
        raise FileExistsError("Refusing to overwrite implementation seal.")
    if (TARGET / "new10").exists():
        raise evaluation.EvaluationError("新题结果已经存在，不能重新封存为未见方案。")
    freeze = evaluation.read_json(ROOT / FROZEN[2])
    if (evaluation.checksum(ROOT / FROZEN[0]) != freeze["questions_file_sha256"]
            or evaluation.checksum(ROOT / FROZEN[1]) != freeze["spec_sha256"]
            or evaluation.checksum(ROOT / FROZEN[3]) != freeze["spec_sha256"]):
        raise evaluation.EvaluationError("冻结问题或标准证据发生变化。")
    seal = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "freeze_time": freeze["created_at"], **fingerprints(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    evaluation.write_json(path, seal)
    return path


def verify_seal(path):
    seal = evaluation.read_json(path)
    if any(seal.get(key) != value for key, value in fingerprints().items()):
        raise evaluation.EvaluationError("代码、参数或冻结题集与封存不一致，停止运行。")
    return seal


def run(bundle, suite, output, seal_path=TARGET / "implementation-seal.json"):
    seal = verify_seal(seal_path)
    with patch.multiple(engine, MODES=MODES, CODE=CODE, PARAMETERS=PARAMETERS,
                        retrieve=dispatch):
        result = engine.run(bundle, suite, output)
    verify_seal(seal_path)
    evaluation.write_json(result / "pre-run-seal.json", seal)
    return result


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    seal = commands.add_parser("seal")
    seal.add_argument("--output", type=Path, default=TARGET / "implementation-seal.json")
    run_parser = commands.add_parser("run")
    run_parser.add_argument("--bundle", type=Path, required=True)
    run_parser.add_argument("--suite", type=Path)
    run_parser.add_argument("--output", type=Path, required=True)
    run_parser.add_argument("--seal", type=Path, default=TARGET / "implementation-seal.json")
    args = parser.parse_args()
    result = (create_seal(args.output) if args.command == "seal" else
              run(args.bundle, args.suite, args.output, args.seal))
    print(json.dumps({"path": str(result)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
