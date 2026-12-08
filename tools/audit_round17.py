"""Audit saved first runs and replay historical selections, without inference."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.local_model import ModelError
from app.qa import validate_answer
from app.retrieval import MAX_CHARACTERS, MAX_PAGES, MAX_PASSAGE, MAX_SOURCES
from tools import learning_evaluation as ev
from tools.evaluate_round17 import BUNDLE, CODE, DIGEST, GROUPS, TARGET, verify


def historical_replay():
    rows = []
    for mode in ("baseline", "independent_bm25", "independent_rrf"):
        report = ev.read_json(ROOT / f"docs/evaluations/round16/{mode}/report.json")
        for row in report["results"]:
            if not row.get("raw_model_result"):
                continue
            replay = {"mode": mode, "id": row["id"], "before": row["outcome"],
                      "real_inference_in_this_replay": False}
            try:
                claims = validate_answer(row["raw_model_result"], row["sources"], row["question"])
                replay["current_validation"] = "accepted" if claims else "abstained"
            except ModelError as error:
                replay.update(current_validation=error.kind, message=str(error))
            rows.append(replay)
    return rows


def audit():
    if (TARGET / "audit.json").exists():
        raise FileExistsError("Do not replace first audit.")
    seal = verify()
    _, storage, corpus = ev.load_bundle(BUNDLE)
    summaries, stages, comparisons = {}, {}, {}
    reading = ["# 第十七轮逐题阅读材料", "",
               "自动指标只计指定原句，不是语义准确率。人工结论另见support-review.md。", ""]
    for group, (suite_name, mode, with_model) in GROUPS.items():
        report = ev.read_json(TARGET / group / "report.json")
        suite = ev.Suite.model_validate(ev.read_json(TARGET / "frozen" / f"{suite_name}.json"))
        assert report["status"] == "COMPLETE"
        assert report["experiment"] == seal
        assert report["retriever"] == mode
        assert report["summary"] == ev.summarize(report["results"], with_model)
        assert [r["id"] for r in report["results"]] == [c.id for c in suite.cases]
        assert report["corpus_sha256"] == ev.validate_suite(suite, corpus)
        if with_model:
            assert report["execution"] == "real_local_model"
            assert report["model"]["digest"] == DIGEST
        for file in CODE:
            assert ev.checksum(TARGET / group / "code" / file) == seal["code_sha256"][file]
        summaries[group] = report["summary"]
        stages[group] = []
        reading.extend([f"## {group}", ""])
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
            chosen = [{**s, "text": c["text"]} for c in row["claims"] for s in sources
                      if c["source_id"] == s["source_id"]]
            assert row["answer_fact_hits"] == ev.fact_hits(case.facts, chosen)
            if row["model_called"]:
                assert row["model_transport"]["exitcode"] is not None
                assert any(e["type"] == "request_started" and e["method"] == "POST"
                           for e in row["model_transport"]["events"])
            else:
                assert row["model_transport"] is None
            stages[group].append({
                "id": row["id"], "status": row["status"], "outcome": row["outcome"],
                "model_called": row["model_called"], "selection": raw.get("selection"),
                "generation": raw.get("generation"), "message": row.get("message"),
                "sources": len(sources), "shown": len(row["claims"]),
                "transport": row["model_transport"],
            })
            reading.extend([
                f"### {row['id']}", "", row["question"], "",
                f"状态：{row['status']}；阶段：{row['outcome']}；"
                f"模型选中{raw.get('selection')}；展示{[c['source_id'] for c in row['claims']]}。",
                f"指定原句候选{row['all_fact_hits']}；展示{row['answer_fact_hits']}。",
                row.get("message", ""), "",
            ])
            for fact in case.facts:
                reading.extend([f"标准：{fact.document_id}，物理{fact.page_number}页", fact.quote, ""])
            for source in sources:
                selected = source["source_id"] in raw.get("selection", [])
                reading.extend([
                    f"{'选中' if selected else '候选'}[{source['source_id']}] "
                    f"{source['filename']} 物理{source['page_number']}页，偏移{source['offset']}",
                    source["text"], "",
                ])
        if group.startswith("known-"):
            before = ROOT / f"docs/evaluations/round16/{mode}/report.json"
            comparisons[group] = ev.compare_reports(before, TARGET / group / "report.json")
            comparisons[group]["historical_not_fresh_repeat"] = True
            comparisons[group]["mean_selected_before"] = sum(
                len(r.get("raw_model_result", {}).get("selection", []))
                for r in ev.read_json(before)["results"] if r["answerable"]) / 9
            comparisons[group]["mean_selected_after"] = sum(
                len(r.get("raw_model_result", {}).get("selection", []))
                for r in report["results"] if r["answerable"]) / 9
    ev.write_json(TARGET / "audit.json", {
        "fixed_code_original_scorer_questions_model": True,
        "exact_current_course_sources_and_budgets": True,
        "summary": summaries, "stages": stages, "historical_comparisons": comparisons,
        "limits": "Exact annotated quote coverage, not semantic accuracy. One run; historical control.",
    })
    ev.write_json(TARGET / "historical-replay.json", historical_replay())
    (TARGET / "review-material.md").write_text("\n".join(reading), encoding="utf-8")
    print(json.dumps({"summary": summaries, "comparisons": comparisons}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    audit()
