"""Frozen real-model comparison. Exact coverage is a lower bound, not semantic grading."""

import argparse
import hashlib
import inspect
import json
import sys
import time
from pathlib import Path

from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.local_model import LocalModel, MODEL, ModelError
from app import qa as qa_module
from app.qa import normalized, validate_answer
from app.retrieval import retrieve
from app.storage import Storage, utc_now

CASES_PATH = ROOT / "tests/round5_cases.json"


def corpus(root):
    storage = Storage(root)
    storage.initialize()
    if storage.get_course("evaluation"):
        return storage
    reader = PdfReader(ROOT / "assets/操作系统导学（示例）.pdf")
    with storage.connect() as db:
        for course, name in (("evaluation", "固定验收课程"), ("other", "隔离课程")):
            db.execute("INSERT INTO courses(id,name,created_at) VALUES(?,?,?)", (course, name, utc_now()))
        for doc, pages, course in (("foundation", [0, 1], "evaluation"),
                                    ("deadlock", [2], "evaluation"), ("foreign", [0, 1, 2], "other")):
            writer = PdfWriter()
            for page in pages:
                writer.add_page(reader.pages[page])
            writer.write(storage.file_path(doc))
            payload = storage.file_path(doc).read_bytes()
            db.execute(
                """INSERT INTO documents(id,course_id,name,size_bytes,sha256,status,page_count,
                   created_at,updated_at,text_status,text_processed_pages,text_pages,text_run_id)
                   VALUES(?,?,?,?,?,'READY',?,?,?,'COMPLETE',?,?,?)""",
                (doc, course, doc + ".pdf", len(payload), hashlib.sha256(payload).hexdigest(),
                 len(pages), utc_now(), utc_now(), len(pages), len(pages), "frozen-" + doc),
            )
            # Use the real PDF text layer; physical pages belong to each split file.
            for index, page in enumerate(PdfReader(storage.file_path(doc)).pages, 1):
                text = page.extract_text()
                db.execute(
                    "INSERT INTO document_pages VALUES(?,?,?,'TEXT',?,?,NULL,?)",
                    (doc, index, "frozen-" + doc, text, hashlib.sha256(text.encode()).hexdigest(), utc_now()),
                )
    return storage


def covered(fact, sources, claims=None):
    doc, page, text = fact
    for source in sources:
        if source["document_id"] != doc or source["page_number"] != page:
            continue
        if claims is None:
            candidate = source["text"]
        else:
            candidate = "".join(c["text"] for c in claims if c["source_id"] == source["source_id"])
        if normalized(text) in normalized(candidate):
            return True
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--suite", type=Path, default=CASES_PATH)
    args = parser.parse_args()
    storage = corpus(args.data)
    frozen = json.loads(args.suite.read_text(encoding="utf-8"))
    model = LocalModel()
    report = {
        "suite_sha256": hashlib.sha256(args.suite.read_bytes()).hexdigest(),
        "model": MODEL, "model_tags": model.request("GET", "/api/tags"),
        "source_hashes": storage.query("SELECT document_id,page_number,text_hash FROM document_pages ORDER BY document_id,page_number"),
        "code_hashes": {name: hashlib.sha256((ROOT / "app" / name).read_bytes()).hexdigest()
                        for name in ("retrieval.py", "qa.py", "local_model.py")},
        "grading": "Exact gold-fact coverage is only a reproducible lower bound; manual relevance/support review is required.",
        "cases": [], "adversarial": [],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    for case in frozen["cases"]:
        started = time.monotonic()
        evidence = retrieve(storage, "evaluation", case["question"])
        result = {**case, "sources": evidence["sources"], "diagnostics": evidence.get("diagnostics", {}),
                  "retrieved_facts": [covered(f, evidence["sources"]) for f in case["facts"]]}
        try:
            if not evidence["sources"]:
                result.update(status="INSUFFICIENT", stage="retrieval", claims=[])
            elif evidence.get("diagnostics", {}).get("missing_concepts"):
                result.update(status="INSUFFICIENT", stage="evidence_gap", claims=[])
            elif getattr(qa_module, "evidence_scope_issue", lambda *_: None)(case["question"], evidence["sources"]):
                result.update(status="INSUFFICIENT", stage="answer_scope_insufficient", claims=[],
                              message=qa_module.evidence_scope_issue(case["question"], evidence["sources"]))
            else:
                answer = model.generate(case["question"], evidence["sources"])
                result["raw"] = answer
                options = {"question": case["question"]} if "question" in inspect.signature(validate_answer).parameters else {}
                claims = validate_answer(answer, evidence["sources"], **options)
                result.update(status="COMPLETE" if claims else "INSUFFICIENT",
                              stage="answer" if claims else "model_abstained", claims=claims)
        except ModelError as error:
            result.update(status="FAILED", stage=getattr(error, "kind", "model_or_validation"),
                          error=str(error), claims=[])
        result["answered_facts"] = [covered(f, result["sources"], result["claims"]) for f in case["facts"]]
        result["seconds"] = round(time.monotonic() - started, 2)
        report["cases"].append(result)
        save()
        print(json.dumps({k: v for k, v in result.items() if k not in {"sources", "raw", "claims", "facts"}},
                         ensure_ascii=False), flush=True)
    for case in frozen.get("adversarial", []):
        try:
            validate_answer({"insufficient": False, "claims": [{"text": case["claim"], "source_id": 1}]},
                            [{"source_id": 1, "text": case["source"]}])
            rejected = False
        except ModelError:
            rejected = True
        report["adversarial"].append({**case, "rejected": rejected})
    save()
    print(json.dumps({"adversarial_rejected": sum(c["rejected"] for c in report["adversarial"]),
                      "total": len(report["adversarial"]), "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
