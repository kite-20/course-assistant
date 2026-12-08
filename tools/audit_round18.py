"""Read-only verification of both first runs, including immutable before snapshots."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.retrieval import MAX_CHARACTERS, MAX_PAGES, MAX_PASSAGE, MAX_SOURCES
from tools import learning_evaluation as ev
from tools import evaluate_round18 as experiment


def audit():
    target = experiment.TARGET
    if (target / "audit.json").exists():
        raise FileExistsError("Do not overwrite the first audit.")
    _, storage, corpus = ev.load_bundle(experiment.BUNDLE)
    freeze = ev.read_json(target / "frozen/freeze.json")
    summaries, stages = {}, {}
    reading = ["# 第十八轮逐题核对材料", "",
               "指定原句覆盖不是语义准确率；保留全部候选、模型选择和失败。", ""]
    for phase, groups in experiment.GROUPS.items():
        phase_dir = target / phase
        seal = ev.read_json(phase_dir / "implementation-seal.json")
        assert ev.checksum(phase_dir / "frozen/freeze.json") == seal["freeze_sha256"]
        assert ev.read_json(phase_dir / "frozen/freeze.json") == freeze
        assert seal["code_sha256"]["tools/learning_evaluation.py"] == experiment.runner.SCORER
        for name, value in seal["questions_sha256"].items():
            assert ev.checksum(phase_dir / "frozen" / f"{name}.json") == value
        for group, (suite_name, mode, with_model) in groups.items():
            key = f"{phase}/{group}"
            folder = phase_dir / group
            report = ev.read_json(folder / "report.json")
            suite = ev.Suite.model_validate(ev.read_json(phase_dir / "frozen" / f"{suite_name}.json"))
            assert report["status"] == "COMPLETE"
            assert report["experiment"] == seal
            assert report["retriever"] == mode
            assert report["summary"] == ev.summarize(report["results"], with_model)
            assert [r["id"] for r in report["results"]] == [c.id for c in suite.cases]
            assert report["corpus_sha256"] == ev.validate_suite(suite, corpus)
            for file, value in seal["code_sha256"].items():
                assert ev.checksum(folder / "code" / file) == value
            if with_model:
                assert report["execution"] == "real_local_model"
                assert report["model"]["digest"] == experiment.runner.DIGEST
            summaries[key], stages[key] = report["summary"], []
            reading.extend([f"## {key}", ""])
            for row, case in zip(report["results"], suite.cases):
                sources = row["sources"]
                ev.verify_sources(storage, corpus, case, sources)
                assert len(sources) <= MAX_SOURCES
                assert len({(s["document_id"], s["page_number"]) for s in sources}) <= MAX_PAGES
                assert sum(len(s["text"]) for s in sources) <= MAX_CHARACTERS
                assert all(len(s["text"]) <= MAX_PASSAGE for s in sources)
                assert row["top_k_fact_hits"] == ev.fact_hits(case.facts, sources[:5])
                assert row["all_fact_hits"] == ev.fact_hits(case.facts, sources)
                raw = row.get("raw_model_result", {})
                for claim in row["claims"] + raw.get("claims", []):
                    assert any(s["source_id"] == claim["source_id"]
                               and s["text"].strip() == claim["text"].strip() for s in sources)
                chosen = [s for c in row["claims"] for s in sources if c["source_id"] == s["source_id"]]
                assert row["answer_fact_hits"] == ev.fact_hits(case.facts, chosen)
                if row["model_called"]:
                    assert row["model_transport"]["exitcode"] is not None
                    assert any(e["type"] == "request_started" and e["method"] == "POST"
                               for e in row["model_transport"]["events"])
                elif with_model:
                    assert row["model_transport"] is None
                stages[key].append({
                    "id": row["id"], "status": row["status"], "outcome": row["outcome"],
                    "model_called": row["model_called"], "selection": raw.get("selection"),
                    "shown": [c["source_id"] for c in row["claims"]],
                    "message": row.get("message"), "all_fact_hits": row["all_fact_hits"],
                    "answer_fact_hits": row["answer_fact_hits"],
                })
                reading.extend([
                    f"### {row['id']}", "", row["question"], "",
                    f"状态 {row['status']} / {row['outcome']}；选中 {raw.get('selection')}；"
                    f"展示 {[c['source_id'] for c in row['claims']]}。",
                    f"指定原句候选 {row['all_fact_hits']}；展示 {row['answer_fact_hits']}。",
                    row.get("message") or "", "",
                ])
                for fact in case.facts:
                    reading.extend([f"标准 {fact.document_id} 物理{fact.page_number}页", fact.quote, ""])
                for source in sources:
                    reading.extend([
                        f"{'选中' if source['source_id'] in raw.get('selection', []) else '候选'}"
                        f"[{source['source_id']}] {source['filename']} "
                        f"物理{source['page_number']}页 / 偏移{source['offset']}",
                        source["text"], "",
                    ])
    with experiment.config("after"):
        experiment.runner.verify()
    comparison = ev.compare_reports(target / "before/known/report.json",
                                    target / "after/known/report.json")
    ev.write_json(target / "audit.json", {
        "before_snapshot_after_current_code_verified": True,
        "original_scorer_questions_corpus_and_model_fixed": True,
        "exact_course_pages_quotes_and_budgets_verified": True,
        "summary": summaries, "stages": stages, "comparison": comparison,
        "limits": "Sequential single runs. Agent-authored same-textbook questions. Quote coverage is not semantic accuracy.",
    })
    (target / "review-material.md").write_text("\n".join(reading), encoding="utf-8")
    print(json.dumps({"summary": summaries, "comparison": comparison}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    audit()
