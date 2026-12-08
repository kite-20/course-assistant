"""Fixed known-case comparison with real local inference and bounded workers."""

import argparse
import hashlib
import json
import multiprocessing
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.local_model import LocalModel, MODEL, ModelError
from app.maintenance import single_library_process
from tools import learning_evaluation as evaluation
from tools.evaluate_round15 import dispatch, verify_seal as verify_round15

TARGET = ROOT / "docs/evaluations/round16"
BUNDLE = ROOT.parent.parent / "work/evaluations/ostep-bundle-20261116"
MODES = ("baseline", "independent_bm25", "independent_rrf")
WORKER_SECONDS = 150
SELECTION = {
    "old20": (
        "process-definition", "critical-section-definition", "critical-section-and-lock",
        "lost-counter-update", "test-and-set", "deadlock-conditions",
        "missing-windows-stack", "unrelated-photosynthesis",
    ),
    "regression13": ("r13-order-violation",),
    "round15": ("r15-mechanism-policy", "r15-address-lock-order", "r15-missing-malloc-latency"),
}
CODE = (
    "app/retrieval.py", "app/independent_retrieval.py", "app/lexical_ranking.py",
    "app/qa.py", "app/local_model.py", "tools/learning_evaluation.py",
    "tools/evaluate_round15.py", "tools/evaluate_round16.py", "docs/plan-round16.md",
)
PARAMETERS = {
    "modes": MODES, "model": MODEL, "worker_seconds": WORKER_SECONDS,
    "model_options": {"temperature": 0, "num_ctx": 4096, "num_predict": 700},
    "model_request_timeout": 120, "top_k": 5,
    "order": "baseline, independent_bm25, independent_rrf; all fixed cases once per mode",
    "scope": "all 12 cases are known, selected before inference; 9 answerable, 3 absent; not unseen",
    "rules": "unchanged round15 retrievers, prompt, prechecks, exact answer validation and original scorer",
    "watchdog": "evaluation-only subprocess cap; no automatic retries or result replacement",
    "privacy": "existing qwen2:1.5b, fixed loopback only; no downloads or service upgrade",
    "decision": "formal default remains baseline until evidence and explicit rollout decision",
}


def _generate_worker(question, sources, channel):
    class ObservedModel(LocalModel):
        def request(self, method, path, payload=None, timeout=3):
            channel.send({"type": "request_started", "method": method, "path": path})
            result = super().request(method, path, payload, timeout)
            channel.send({"type": "request_finished", "method": method, "path": path})
            return result

    try:
        answer = ObservedModel().generate(question, sources)
        channel.send({"type": "result", "answer": answer})
    except ModelError as error:
        channel.send({"type": "error", "kind": error.kind, "message": str(error)})
    except Exception as error:
        channel.send({"type": "worker_error", "message": f"{type(error).__name__}: {error}"})
    finally:
        channel.close()


class BoundedLocalModel:
    """Only the evaluation worker is terminated; never alter the model service."""

    def __init__(self, seconds=WORKER_SECONDS, worker=None):
        self.seconds = seconds
        self.worker = worker or _generate_worker
        self.trace = None

    def request(self, method, path, payload=None, timeout=3):
        if method != "GET" or path != "/api/tags" or payload is not None:
            raise ValueError("Parent process may only check existing local model tags.")
        return LocalModel().request(method, path, timeout=timeout)

    def generate(self, question, sources):
        context = multiprocessing.get_context("spawn")
        receive, send = context.Pipe(duplex=False)
        process = context.Process(target=self.worker, args=(question, sources, send), daemon=True)
        started = time.monotonic()
        self.trace = {"seconds_limit": self.seconds, "events": [], "status": "starting"}
        try:
            process.start()
            send.close()
            self.trace.update(pid=process.pid, status="running")
            deadline = started + self.seconds
            while time.monotonic() < deadline:
                if receive.poll(min(0.2, max(0, deadline - time.monotonic()))):
                    try:
                        message = receive.recv()
                    except EOFError:
                        break
                    if message["type"] in {"request_started", "request_finished"}:
                        self.trace["events"].append(message)
                        continue
                    self.trace["status"] = message["type"]
                    if message["type"] == "result":
                        return message["answer"]
                    raise ModelError(message["message"], message.get("kind", "model_service_error"))
                if not process.is_alive():
                    break
            if time.monotonic() >= deadline:
                self.trace["status"] = "watchdog_timeout"
                raise ModelError(
                    f"隔离评测等待超过{self.seconds:g}秒，已结束本次评测子进程；"
                    "记为模型服务故障，不自动重试，不代表资料不足。"
                )
            self.trace["status"] = "worker_exited_without_result"
            raise ModelError("隔离模型评测进程退出但没有返回结果；记为服务故障。")
        finally:
            if process.pid:
                process.join(timeout=1)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=3)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=3)
                self.trace["exitcode"] = process.exitcode
                process.close()
            send.close()
            receive.close()
            self.trace["seconds"] = round(time.monotonic() - started, 6)


def review_flags(row):
    """Exact-gold diagnostic flags, never automatic semantic judgments."""
    facts = [evaluation.Fact.model_validate(fact) for fact in row["facts"]]
    raw = row.get("raw_model_result", {})
    selected = [
        {**source, "text": claim["text"]}
        for claim in raw.get("claims", []) for source in row["sources"]
        if source["source_id"] == claim["source_id"]
    ]
    raw_hits = evaluation.fact_hits(facts, selected)
    flags = []
    if row["answerable"]:
        if not all(row["all_fact_hits"]):
            flags.append("retrieval_gold_missing_in_final_pool")
        elif not all(row["top_k_fact_hits"]):
            flags.append("top5_ranking_gap")
        if all(row["all_fact_hits"]):
            if row["model_called"] and raw and not all(raw_hits):
                flags.append("model_selection_gold_gap")
            if not row["model_called"] and row["status"] == "INSUFFICIENT":
                flags.append("precheck_blocked_despite_gold")
            if raw and all(raw_hits) and row["outcome"] == "answer_validation_error":
                flags.append("validation_failed_despite_gold_selected")
    elif row["status"] == "COMPLETE":
        flags.append("unsupported_completion_needs_review")
    if row["outcome"] in {"model_service_error", "model_format_error"}:
        flags.append(row["outcome"])
    return {"flags": flags, "raw_selected_fact_hits": raw_hits}


def fingerprints():
    return {name: evaluation.checksum(ROOT / name) for name in CODE}


def freeze(output=TARGET, bundle=BUNDLE):
    verify_round15(ROOT / "docs/evaluations/round15/implementation-seal.json")
    target = evaluation.outside_production(output)
    if target.exists():
        raise FileExistsError("Refusing to overwrite round16 protocol.")
    bundle, _, corpus = evaluation.load_bundle(bundle)
    paths = {
        "old20": bundle / "questions.json",
        "regression13": ROOT / "docs/evaluations/round13/frozen/questions.json",
        "round15": ROOT / "docs/evaluations/round15/frozen/questions.json",
    }
    cases, origins = [], {}
    for group, ids in SELECTION.items():
        original = evaluation.Suite.model_validate(evaluation.read_json(paths[group]))
        evaluation.validate_suite(original, corpus)
        by_id = {case.id: case for case in original.cases}
        for identifier in ids:
            row = by_id[identifier].model_dump()
            row["split"] = "development"
            cases.append(row)
            origins[identifier] = {"group": group, "path": str(paths[group].resolve()),
                                   "file_sha256": evaluation.checksum(paths[group])}
    suite = evaluation.Suite.model_validate({
        "version": 1, "title": "第十六轮：已知12题的真实模型选材对比",
        "purpose": "Known targeted subset; no unseen or broad accuracy claim.",
        "corpus_sha256": hashlib.sha256(evaluation.canonical(corpus)).hexdigest(), "cases": cases,
    })
    evaluation.validate_suite(suite, corpus)
    target.mkdir(parents=True)
    evaluation.write_json(target / "questions.json", suite.model_dump())
    evaluation.write_json(target / "protocol.json", {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "parameters": PARAMETERS, "code_sha256": fingerprints(), "origins": origins,
        "suite_sha256": hashlib.sha256(evaluation.canonical(suite.model_dump())).hexdigest(),
        "questions_file_sha256": evaluation.checksum(target / "questions.json"),
        "corpus_sha256": suite.corpus_sha256, "inference_before_freeze": False,
    })
    return target


def verify_protocol(target):
    protocol = evaluation.read_json(target / "protocol.json")
    if (evaluation.canonical(protocol["parameters"]) != evaluation.canonical(PARAMETERS)
            or protocol["code_sha256"] != fingerprints()
            or evaluation.checksum(target / "questions.json") != protocol["questions_file_sha256"]):
        raise evaluation.EvaluationError("实现、参数或固定题集发生变化，停止比较。")
    verify_round15(ROOT / "docs/evaluations/round15/implementation-seal.json")
    return protocol


def run(bundle, target, mode, model=None):
    if mode not in MODES:
        raise evaluation.EvaluationError("未知比较模式。")
    target = evaluation.outside_production(target)
    protocol = verify_protocol(target)
    bundle = evaluation.outside_production(bundle)
    if evaluation.read_json(bundle / "marker.json") != evaluation.MARKER:
        raise evaluation.EvaluationError("不是隔离资料库。")
    with single_library_process(bundle / "data"):
        bundle, storage, corpus = evaluation.load_bundle(bundle)
        suite = evaluation.Suite.model_validate(evaluation.read_json(target / "questions.json"))
        corpus_hash = evaluation.validate_suite(suite, corpus)
        if corpus_hash != protocol["corpus_sha256"]:
            raise evaluation.EvaluationError("资料与固定方案不同。")
        output = evaluation.new_directory(target / mode)
        model = model or BoundedLocalModel()
        tags = model.request("GET", "/api/tags")
        identity = next((m for m in tags.get("models", []) if m.get("name") == MODEL), None)
        if identity is None:
            raise evaluation.EvaluationError("没有已有qwen2:1.5b，不下载或切换模型。")
        report = {
            "version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
            "corpus_sha256": corpus_hash, "suite_sha256": protocol["suite_sha256"],
            "bundle": str(bundle), "suite": str((target / "questions.json").resolve()),
            "top_k": 5, "retriever": mode, "mode": "local_model",
            "metric_protocol": "exact-fact-passages-v1", "embedding": None, "model": identity,
            "provenance": evaluation.read_json(bundle / "provenance.json"),
            "code_sha256": protocol["code_sha256"], "experiment": protocol,
            "grading": "Exact gold quotation coverage; flags require manual semantic review.",
            "execution": "real_local_model" if isinstance(model, BoundedLocalModel) else "test_fixture",
            "status": "RUNNING", "results": [],
        }
        for name in CODE:
            copy = output / "code" / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes((ROOT / name).read_bytes())

        def save():
            report["summary"] = evaluation.summarize(report["results"], True)
            evaluation.write_json(output / "report.json", report)
            (output / "report.md").write_text(evaluation.report_markdown(report), encoding="utf-8")

        save()
        with patch.object(evaluation, "retrieve",
                          lambda s, c, q: dispatch(s, c, q, mode=mode)):
            for case in suite.cases:
                row = evaluation.evaluate_case(storage, corpus, case, 5, model)
                row["model_transport"] = model.trace if row["model_called"] else None
                row["review"] = review_flags(row)
                report["results"].append(row)
                save()
                print(json.dumps({
                    "mode": mode, "id": row["id"], "outcome": row["outcome"],
                    "model_called": row["model_called"], "gold": row["answer_fact_hits"],
                    "review": row["review"]["flags"],
                }, ensure_ascii=False), flush=True)
        after = model.request("GET", "/api/tags")
        after_identity = next((m for m in after.get("models", []) if m.get("name") == MODEL), {})
        if after_identity.get("digest") != identity.get("digest"):
            raise evaluation.EvaluationError("模型身份变化，不能作为固定模型比较。")
        evaluation.load_bundle(bundle)
        verify_protocol(target)
        report["status"] = "COMPLETE"
        save()
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("freeze", "run"))
    parser.add_argument("--bundle", type=Path, default=BUNDLE)
    parser.add_argument("--target", type=Path, default=TARGET)
    parser.add_argument("--mode", choices=MODES)
    args = parser.parse_args()
    if args.command == "run" and not args.mode:
        parser.error("run requires --mode")
    output = freeze(args.target, args.bundle) if args.command == "freeze" else run(
        args.bundle, args.target, args.mode,
    )
    print(json.dumps({"path": str(output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
