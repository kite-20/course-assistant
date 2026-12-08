"""Verify saved local-model experiments without making inference requests."""

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.retrieval import MAX_CHARACTERS, MAX_PAGES, MAX_PASSAGE, MAX_SOURCES
from tools import learning_evaluation as evaluation
from tools.evaluate_round16 import MODES, TARGET, review_flags, verify_protocol


def audit(target=TARGET):
    if (target / "audit.json").exists() or (target / "review-material.md").exists():
        raise FileExistsError("Refusing to overwrite first audit.")
    protocol = verify_protocol(target)
    suite = evaluation.Suite.model_validate(evaluation.read_json(target / "questions.json"))
    assert hashlib.sha256(evaluation.canonical(suite.model_dump())).hexdigest() == protocol["suite_sha256"]
    reports, timing, stages = {}, {}, {}
    text = [
        "# 第十六轮逐题阅读材料", "",
        "真实本机推理。以下保留标准证据、模型原始选择和最终展示；自动原句覆盖不等于语义准确率。",
        "全部12题已知，不是未见验收。语义核对另见support-review.md。", "",
    ]
    for mode in MODES:
        report = evaluation.read_json(target / mode / "report.json")
        reports[mode] = report
        assert report["status"] == "COMPLETE" and report["execution"] == "real_local_model"
        assert report["experiment"] == protocol
        assert report["code_sha256"] == protocol["code_sha256"]
        assert report["model"]["name"] == "qwen2:1.5b"
        assert report["mode"] == "local_model" and report["embedding"] is None
        assert report["suite_sha256"] == protocol["suite_sha256"]
        assert report["corpus_sha256"] == protocol["corpus_sha256"]
        assert report["summary"] == evaluation.summarize(report["results"], True)
        assert [r["id"] for r in report["results"]] == [c.id for c in suite.cases]
        for name, checksum in protocol["code_sha256"].items():
            assert evaluation.checksum(target / mode / "code" / name) == checksum
        _, storage, corpus = evaluation.load_bundle(report["bundle"])
        evaluation.validate_suite(suite, corpus)
        stages[mode] = []
        text.extend([f"## {mode}", ""])
        for row, case in zip(report["results"], suite.cases):
            sources = row["sources"]
            evaluation.verify_sources(storage, corpus, case, sources)
            assert len(sources) <= MAX_SOURCES
            assert len({(s["document_id"], s["page_number"]) for s in sources}) <= MAX_PAGES
            assert sum(len(s["text"]) for s in sources) <= MAX_CHARACTERS
            assert all(len(s["text"]) <= MAX_PASSAGE for s in sources)
            assert row["top_k_fact_hits"] == evaluation.fact_hits(case.facts, sources[:5])
            assert row["all_fact_hits"] == evaluation.fact_hits(case.facts, sources)
            assert row["review"] == review_flags(row)
            for claim in row["claims"] + row.get("raw_model_result", {}).get("claims", []):
                assert any(s["source_id"] == claim["source_id"]
                           and s["text"].strip() == claim["text"].strip() for s in sources)
            selected = [
                {**s, "text": c["text"]} for c in row["claims"] for s in sources
                if c["source_id"] == s["source_id"]
            ]
            assert row["answer_fact_hits"] == evaluation.fact_hits(case.facts, selected)
            if row["model_called"]:
                assert row["model_transport"]["exitcode"] is not None
                assert row["model_transport"]["seconds_limit"] == 150
            else:
                assert row["model_transport"] is None
            origin = protocol["origins"][case.id]
            assert evaluation.checksum(origin["path"]) == origin["file_sha256"]
            group = "new10" if origin["group"] == "round15" else origin["group"]
            prior = evaluation.read_json(
                ROOT / f"docs/evaluations/round15/{group}/{mode}/report.json",
            )
            prior_row = next(r for r in prior["results"] if r["id"] == case.id)
            assert all(prior_row[key] == row[key] for key in
                       ("sources", "diagnostics", "top_k_fact_hits", "all_fact_hits"))
            stages[mode].append({
                "id": case.id, "outcome": row["outcome"], "status": row["status"],
                "model_called": row["model_called"], "review": row["review"],
                "raw_selection": row.get("raw_model_result", {}).get("selection"),
                "displayed_source_ids": [c["source_id"] for c in row["claims"]],
                "message": row.get("message"), "transport": row["model_transport"],
            })
            text.extend([
                f"### {case.id}", "", case.question, "",
                f"状态：{row['status']}；阶段：{row['outcome']}；"
                f"调用模型：{row['model_called']}；原始选择："
                f"{row.get('raw_model_result', {}).get('selection')}；"
                f"最终引用：{[c['source_id'] for c in row['claims']]}。",
                f"指定原句：候选{row['all_fact_hits']}；原始选择"
                f"{row['review']['raw_selected_fact_hits']}；最终{row['answer_fact_hits']}。",
                f"待核对标记：{row['review']['flags']}。", "",
            ])
            if row.get("message"):
                text.extend([row["message"], ""])
            for fact in case.facts:
                text.extend([f"标准证据：{fact.document_id}，物理第{fact.page_number}页", "", fact.quote, ""])
            chosen = {c["source_id"] for c in row.get("raw_model_result", {}).get("claims", [])}
            for source in sources:
                if source["source_id"] in chosen:
                    text.extend([
                        f"原始选中[{source['source_id']}] {source['filename']} "
                        f"物理第{source['page_number']}页（偏移{source['offset']}）", "",
                        source["text"], "",
                    ])
        timing[mode] = {
            "retrieval_seconds": round(sum(r["retrieval_seconds"] for r in report["results"]), 6),
            "model_seconds": round(sum(r.get("model_seconds", 0) for r in report["results"]), 6),
            "watchdog_timeouts": sum((r["model_transport"] or {}).get("status") == "watchdog_timeout"
                                    for r in report["results"]),
            "post_generate_started": sum(
                any(e["type"] == "request_started" and e["method"] == "POST"
                    for e in (r["model_transport"] or {}).get("events", []))
                for r in report["results"]
            ),
            "post_generate_finished": sum(
                any(e["type"] == "request_finished" and e["method"] == "POST"
                    for e in (r["model_transport"] or {}).get("events", []))
                for r in report["results"]
            ),
        }
    baseline = reports["baseline"]
    comparisons = {}
    for mode in MODES[1:]:
        comparisons[mode] = evaluation.compare_reports(
            target / "baseline/report.json", target / mode / "report.json",
        )
        comparisons[mode].update(
            before_retriever="baseline", after_retriever=mode,
            interpretation="Runtime mode injection differs despite identical retriever file hashes; "
                           "known-case single runs, not statistical significance.",
        )
    evaluation.write_json(target / "audit.json", {
        "fixed_code_scorer_questions_and_model": True,
        "all_candidates_match_round15_exactly": True,
        "course_current_version_exact_sources_and_budgets": True,
        "summary": {mode: r["summary"] for mode, r in reports.items()},
        "timing": timing, "stages": stages, "comparisons": comparisons,
        "model_identity": {k: baseline["model"][k] for k in ("name", "digest")},
        "limits": "Known targeted sample, one run per mode. Exact quotation metrics are not semantic accuracy.",
    })
    (target / "review-material.md").write_text("\n".join(text), encoding="utf-8")
    print(json.dumps({
        "summary": {mode: r["summary"] for mode, r in reports.items()}, "timing": timing,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    audit()
