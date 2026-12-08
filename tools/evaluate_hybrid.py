"""Frozen corpus, fixed embedding, pure-vector versus hybrid Top-5 and real QA."""

import argparse
import hashlib
import json
import re
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pypdf import PdfReader
from app.rag.engine import HybridEngine
from app.storage import Storage, utc_now
from app.text_tasks import extract_page_text
from app.qa import QAWorker
from app.maintenance import single_library_process


def compact(value):
    return re.sub(r"\s+", "", value)


def validate_suite(suite):
    documents, cases = suite["documents"], suite["cases"]
    by_name = {document["filename"]: document for document in documents}
    if len(by_name) != len(documents) or not documents or not cases:
        raise ValueError("Empty corpus or duplicate filenames")
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("Duplicate case IDs")
    if len({case["question"] for case in cases}) != len(cases):
        raise ValueError("Duplicate questions")
    for document in documents:
        if (not re.fullmatch(r"[0-9a-f]{64}", document["sha256"])
                or type(document["physical_pages"]) is not int
                or document["physical_pages"] < 1):
            raise ValueError("Invalid document fingerprint")
    for case in cases:
        if (type(case["answerable"]) is not bool
                or bool(case["gold"]) != case["answerable"]
                or not 2 <= len(case["question"]) <= 300):
            raise ValueError("Answerability label must agree with non-empty gold evidence")
        if not case["answerable"] and not case.get("absence_reason"):
            raise ValueError("Unanswerable cases require an absence explanation")
        for fact in case["gold"]:
            for location in [fact, *fact.get("alternatives", [])]:
                document = by_name.get(location["filename"])
                if (not document or type(location["page_number"]) is not int
                        or not 1 <= location["page_number"] <= document["physical_pages"]
                        or not compact(location["quote"])):
                    raise ValueError("Gold evidence requires a valid physical page and quote")


def ingest(storage, suite, suite_path):
    course_id = hashlib.sha256(suite["course_name"].encode()).hexdigest()[:32]
    if storage.get_course(course_id):
        raise ValueError("评测必须使用空目录，不能复用已运行过的资料库。")
    now = utc_now()
    with storage.connect() as db:
        db.execute("INSERT INTO courses(id,name,created_at) VALUES(?,?,?)",
                   (course_id, suite["course_name"], now))
    imported = {}
    for document in suite["documents"]:
        path = (suite_path.parent / document["path"]).resolve()
        payload = path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if digest != document["sha256"]:
            raise ValueError(f"Corpus hash changed: {document['filename']}")
        reader = PdfReader(path)
        if len(reader.pages) != document["physical_pages"]:
            raise ValueError("Corpus physical page count changed")
        document_id = hashlib.sha256((course_id + digest).encode()).hexdigest()[:32]
        run_id = uuid.uuid4().hex
        storage.file_path(document_id).write_bytes(payload)
        pages = [extract_page_text(page) for page in reader.pages]
        if not any(pages):
            raise ValueError("评测资料没有可提取文字。")
        text_pages = sum(bool(text) for text in pages)
        empty_pages = len(pages) - text_pages
        with storage.connect() as db:
            db.execute(
                """INSERT INTO documents(id,course_id,name,size_bytes,sha256,status,page_count,
               created_at,updated_at,text_status,text_run_id,text_pages,text_processed_pages,text_empty_pages)
               VALUES(?,?,?,?,?,'READY',?,?,?,?,?,?,?,?)""",
                (document_id, course_id, document["filename"], len(payload), digest,
                 len(pages), now, now, "PARTIAL" if empty_pages else "COMPLETE",
                 run_id, text_pages, len(pages), empty_pages),
            )
            for number, text in enumerate(pages, 1):
                db.execute(
                    "INSERT INTO document_pages VALUES(?,?,?,?,?,?,NULL,?)",
                    (document_id, number, run_id, "TEXT" if text else "EMPTY", text,
                     hashlib.sha256(text.encode()).hexdigest(), now),
                )
        imported[document["filename"]] = (document_id, pages)
    for case in suite["cases"]:
        for fact in case["gold"]:
            for location in [fact, *fact.get("alternatives", [])]:
                _, pages = imported[location["filename"]]
                if compact(location["quote"]) not in compact(pages[location["page_number"] - 1]):
                    raise ValueError(f"Gold quote not found: {case['id']}")
    return course_id


def fact_matches(source, fact):
    return any(
        source["filename"] == location["filename"]
        and source["page_number"] == location["page_number"]
        and compact(location["quote"]) in compact(source["text"])
        for location in [fact, *fact.get("alternatives", [])]
    )


def hit(sources, gold):
    return all(any(fact_matches(source, fact) for source in sources) for fact in gold)


def evaluate(suite_path, data_dir, output, skip_answers=False):
    if output.exists():
        raise ValueError("输出目录已存在，保留旧报告；请指定新目录。")
    suite_bytes = suite_path.read_bytes()
    suite = json.loads(suite_bytes)
    validate_suite(suite)
    cases = suite["cases"]
    runtime_paths = [*sorted((ROOT / "app").glob("*.py")),
                     *sorted((ROOT / "app/rag").glob("*.py"))]
    runtime_hashes = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                      for path in runtime_paths}
    output.mkdir(parents=True)
    storage = Storage(data_dir)
    with single_library_process(storage.root):
        storage.initialize()
        course_id = ingest(storage, suite, suite_path)
        engine = HybridEngine(storage)
        engine.initialize()
        worker = QAWorker(storage)
        worker.retriever = engine.retrieve_for_qa
        worker.result_recorder = engine.repository.record
        started = time.monotonic()
        details = []
        state, _ = engine.ensure_index(course_id)
        frozen_revision = state["revision"]
        frozen_embedding = state["embedding"]
        for index, case in enumerate(cases, 1):
            row = {"id": case["id"], "question": case["question"],
                   "answerable": case["answerable"], "gold": case["gold"]}
            for mode in ("vector", "hybrid"):
                result = engine.search(course_id, case["question"], mode, 5, record=False)
                if result["revision"] != frozen_revision or result["diagnostics"]["embedding"] != frozen_embedding:
                    raise ValueError("Evaluation corpus or embedding changed during comparison")
                row[mode] = {
                    "hit": hit(result["sources"], case["gold"]) if case["answerable"] else None,
                    "sources": result["sources"],
                }
            if not skip_answers:
                job = worker.submit(course_id, case["question"])
                worker.step()
                answer = worker.get(course_id, job["id"])
                row["answer"] = answer
                selected = {c["source_id"] for c in answer["claims"]}
                row["answer_gold_covered"] = (
                    answer["status"] == "COMPLETE" and hit(
                        [s for s in answer["sources"] if s["source_id"] in selected], case["gold"],
                    ) if case["answerable"] else None
                )
            details.append(row)
            with (output / "progress.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"{index}/{len(cases)} {case['id']}", flush=True)
        positive = [row for row in details if row["answerable"]]
        negative = [row for row in details if not row["answerable"]]
        report = {
            "purpose": suite["purpose"], "created_at": utc_now(),
            "suite_sha256": hashlib.sha256(suite_bytes).hexdigest(),
            "runtime_sha256": runtime_hashes,
            "corpus_revision": frozen_revision, "embedding": frozen_embedding,
            "documents": len(suite["documents"]),
            "physical_pages": sum(d["physical_pages"] for d in suite["documents"]),
            "questions": len(cases), "answerable": len(positive), "unanswerable": len(negative),
            "metrics": {mode + "_top5_hits": sum(row[mode]["hit"] for row in positive)
                        for mode in ("vector", "hybrid")},
            "answers_executed": not skip_answers, "seconds": round(time.monotonic() - started, 3),
        }
        if not skip_answers:
            report["metrics"].update({
                "unanswerable_refusals": sum(row["answer"]["status"] == "INSUFFICIENT" for row in negative),
                "answer_gold_covered": sum(row["answer_gold_covered"] for row in positive),
                "answerable_refusals": sum(row["answer"]["status"] == "INSUFFICIENT" for row in positive),
                "service_or_validation_failures": sum(row["answer"]["status"] == "FAILED" for row in details),
            })
        (output / "details.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = [
            "# 混合检索评测", "", report["purpose"], "",
            f"资料：{report['documents']} 份 / {report['physical_pages']} 页；"
            f"问题：{len(positive)} 道可答 + {len(negative)} 道无依据。", "",
            "|指标|实测|", "|---|---|",
        ]
        for mode in ("vector", "hybrid"):
            numerator = report["metrics"][mode + "_top5_hits"]
            lines.append(f"|{mode} Top-5 完整证据命中|{numerator}/{len(positive)} "
                         f"({numerator / max(1, len(positive)):.1%})|")
        if not skip_answers:
            numerator = report["metrics"]["unanswerable_refusals"]
            lines.append(f"|无依据题正确拒答|{numerator}/{len(negative)}|")
            lines.append(f"|服务或输出校验失败|{report['metrics']['service_or_validation_failures']}|")
        lines.extend(["", "命中要求指定文档、物理页和完整标准引文均被 Top-5 分块覆盖。",
                      "服务故障和输出校验失败不计入正确拒答；Top-5命中不等于回答正确。",
                      "详见 details.json 的全部逐题原始输出。"])
        (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        engine.close()
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", type=Path, default=ROOT / "benchmark/suite.json")
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--skip-answers", action="store_true")
    args = parser.parse_args()
    evaluate(args.suite.resolve(), args.data.resolve(), args.output.resolve(), args.skip_answers)
