"""Local, isolated evaluation of frozen course evidence. No inference by default."""

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.maintenance import single_library_process
from app.local_model import ModelError
from app.qa import evidence_scope_issue, source_changes, validate_answer
from app.retrieval import retrieve
from app.storage import DEFAULT_DATA_DIR, Storage

WORK = ROOT.parent.parent / "work/evaluations"
MARKER = {"kind": "zhiye-isolated-evaluation", "version": 1}


class EvaluationError(ValueError):
    pass


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Fact(StrictModel):
    document_id: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    quote: str = Field(min_length=1)


class Case(StrictModel):
    id: str = Field(min_length=1)
    course_id: str = Field(min_length=1)
    question: str = Field(min_length=2, max_length=300)
    category: str = Field(min_length=1)
    split: Literal["development", "holdout"]
    answerable: bool
    facts: list[Fact]
    review_status: Literal["draft", "verified"]
    review_note: str = Field(min_length=1)
    absence_reason: str = ""
    reviewed_document_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def gold_matches_label(self):
        if self.answerable != bool(self.facts):
            raise ValueError("可回答题必须有证据；无依据题不能附上伪装成答案的相关片段。")
        if not self.answerable and not self.absence_reason.strip():
            raise ValueError("无依据题必须说明核对整个课程后为何没有答案。")
        identities = {(f.document_id, f.page_number, f.quote) for f in self.facts}
        if len(identities) != len(self.facts):
            raise ValueError("同一道题不能重复登记相同标准证据来增加要点数。")
        return self


class Suite(StrictModel):
    version: Literal[1]
    title: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    corpus_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    cases: list[Case] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_questions(self):
        ids, questions = set(), set()
        for case in self.cases:
            key = (case.course_id, re.sub(r"\s+", "", case.question))
            if case.id in ids or key in questions:
                raise ValueError("题号或同课程的问题重复，不能重复计入评测。")
            ids.add(case.id)
            questions.add(key)
        return self


class ImportDocument(StrictModel):
    course_name: str = Field(min_length=1, max_length=60)
    path: str = Field(min_length=1)
    role: Literal["evaluation", "isolation_control"] = "evaluation"


class ImportManifest(StrictModel):
    version: Literal[1]
    title: str = Field(min_length=1)
    documents: list[ImportDocument] = Field(min_length=1, max_length=200)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def checksum(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def outside_production(path):
    path = Path(path).resolve()
    for protected in {DEFAULT_DATA_DIR.resolve(), Storage().root}:
        if path == protected or protected in path.parents:
            raise EvaluationError("评测不能写入正式 data 目录，请使用独立评测文件夹。")
    return path


def new_directory(path=None, prefix="corpus"):
    target = outside_production(path or WORK / f"{prefix}-{uuid.uuid4().hex[:10]}")
    target.mkdir(parents=True, exist_ok=False)
    return target


class ReadOnlyStorage:
    """The retriever needs a connection and file path, never migrations or writes."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.database = self.root / "library.sqlite3"
        self.uploads = self.root / "uploads"

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        try:
            yield db
        finally:
            db.close()

    def file_path(self, document_id):
        if not re.fullmatch(r"[a-zA-Z0-9-]+", document_id):
            raise EvaluationError("资料编号含不安全字符。")
        return self.uploads / f"{document_id}.pdf"


def inventory(storage, roles):
    with storage.connect() as db:
        courses = [dict(r) for r in db.execute("SELECT id,name FROM courses ORDER BY id")]
        docs = [dict(r) for r in db.execute(
            "SELECT id,course_id,name,page_count,sha256,status,text_status,text_run_id FROM documents ORDER BY id"
        )]
        pages = [dict(r) for r in db.execute(
            "SELECT document_id,page_number,run_id,status,text,text_hash,error FROM document_pages ORDER BY document_id,page_number"
        )]
    for doc in docs:
        original = storage.file_path(doc["id"])
        if not original.is_file() or checksum(original) != doc["sha256"]:
            raise EvaluationError(f"原 PDF 缺失或摘要改变：{doc['id']}")
        doc["role"] = roles[doc["id"]]
    for page in pages:
        if hashlib.sha256(page["text"].encode("utf-8")).hexdigest() != page["text_hash"]:
            raise EvaluationError("提取文字与保存摘要不一致。")
    return {"courses": courses, "documents": docs, "pages": pages}


def freeze(bundle, roles, provenance):
    storage = ReadOnlyStorage(bundle / "data")
    value = inventory(storage, roles)
    write_json(bundle / "corpus.json", value)
    write_json(bundle / "marker.json", MARKER)
    primary = [d for d in value["documents"] if d["role"] == "evaluation"]
    write_json(bundle / "provenance.json", {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "corpus_sha256": hashlib.sha256(canonical(value)).hexdigest(),
        "evaluation_documents": len(primary),
        "evaluation_physical_pages": sum(d["page_count"] or 0 for d in primary),
        "evaluation_unique_pdf_bytes": len({d["sha256"] for d in primary}),
        "isolation_control_documents": len(value["documents"]) - len(primary),
        **provenance,
    })
    return value


def load_bundle(path):
    bundle = outside_production(path)
    if read_json(bundle / "marker.json") != MARKER:
        raise EvaluationError("这个目录不是独立评测资料库。")
    frozen = read_json(bundle / "corpus.json")
    current = inventory(ReadOnlyStorage(bundle / "data"), {
        d["id"]: d["role"] for d in frozen["documents"]
    })
    if canonical(current) != canonical(frozen):
        raise EvaluationError("评测资料或提取批次已变化，请建立新快照并重新核对题目。")
    return bundle, ReadOnlyStorage(bundle / "data"), frozen


def validate_suite(suite, corpus):
    fingerprint = hashlib.sha256(canonical(corpus)).hexdigest()
    if suite.corpus_sha256 != fingerprint:
        raise EvaluationError("题集对应的资料版本不一致，不能混用旧证据。")
    docs = {d["id"]: d for d in corpus["documents"]}
    pages = {(p["document_id"], p["page_number"]): p for p in corpus["pages"]}
    courses = {c["id"] for c in corpus["courses"]}
    for case in suite.cases:
        if case.review_status != "verified":
            raise EvaluationError(f"{case.id} 尚未完成证据核对，不能计入成绩。")
        if case.course_id not in courses:
            raise EvaluationError(f"{case.id} 的课程不存在。")
        for fact in case.facts:
            doc, page = docs.get(fact.document_id), pages.get((fact.document_id, fact.page_number))
            if not doc or doc["course_id"] != case.course_id or doc["role"] != "evaluation":
                raise EvaluationError(f"{case.id} 的标准证据不属于本课程的评测资料。")
            if (not page or page["status"] != "TEXT" or page["run_id"] != doc["text_run_id"]
                    or fact.quote not in page["text"] or not fact.quote.strip()):
                raise EvaluationError(f"{case.id} 的原句或物理页码无效。")
        if not case.answerable:
            expected = {d["id"] for d in docs.values() if d["course_id"] == case.course_id}
            if set(case.reviewed_document_ids) != expected:
                raise EvaluationError(f"{case.id} 必须注明核对过当前课程的全部资料，不能以检索不到代替无答案。")
    return fingerprint


def sample_bundle(output=None):
    # Reuse the old corpus and questions without inflating their scale.
    from tools.evaluate_round5 import corpus
    bundle = new_directory(output)
    corpus(bundle / "data")
    frozen = freeze(bundle, {"foundation": "evaluation", "deadlock": "evaluation",
                             "foreign": "isolation_control"}, {
        "kind": "sample-development",
        "original_source_documents": 1, "original_source_physical_pages": 3,
        "original_source_sha256": checksum(ROOT / "assets/操作系统导学（示例）.pdf"),
        "warning": "Two evaluation PDFs are splits of one 3-page example; not independent real course coverage.",
    })
    legacy = read_json(ROOT / "tests/round5_cases.json")
    cases = []
    for old in legacy["cases"]:
        answerable = bool(old["facts"])
        cases.append({
            "id": old["id"], "course_id": "evaluation", "question": old["question"],
            "category": old["kind"], "split": "development", "answerable": answerable,
            "facts": [{"document_id": d, "page_number": p, "quote": q} for d, p, q in old["facts"]],
            "review_status": "verified",
            "review_note": "沿用第五轮已核对的示例原文；由开发代理复核，非独立人工盲测。",
            "absence_reason": "" if answerable else "完整三页示例未讲解这个问题所需的信息；相关概念不能替代具体答案。",
            "reviewed_document_ids": [] if answerable else ["foundation", "deadlock"],
        })
    suite = {"version": 1, "title": "三页示例的十二题开发基线",
             "purpose": "Known development regression, not an unseen holdout or a 100-question course benchmark.",
             "corpus_sha256": hashlib.sha256(canonical(frozen)).hexdigest(), "cases": cases}
    validate_suite(Suite.model_validate(suite), frozen)
    write_json(bundle / "questions.json", suite)
    return bundle


def import_pdfs(manifest_path, output=None):
    """Only files explicitly listed by the user; original PDFs are never edited."""
    from fastapi.testclient import TestClient
    from app.main import create_app

    manifest_path = Path(manifest_path).resolve()
    manifest = ImportManifest.model_validate(read_json(manifest_path))
    files = []
    for entry in manifest.documents:
        path = Path(entry.path)
        path = (manifest_path.parent / path).resolve() if not path.is_absolute() else path.resolve()
        if path.suffix.lower() != ".pdf" or not path.is_file() or path.stat().st_size > 50 * 1024 * 1024:
            raise EvaluationError(f"请指定现有且不超过 50 MB 的 PDF：{path.name}")
        files.append((entry, path))
    bundle = new_directory(output)
    app = create_app(bundle / "data")
    roles, courses, imported = {}, {}, []
    # No QA jobs are submitted. Even accidental submission cannot invoke a model.
    app.state.qa.generator = lambda *_: (_ for _ in ()).throw(EvaluationError("导入资料不允许调用模型。"))
    with TestClient(app) as client:
        for entry, path in files:
            if entry.course_name not in courses:
                response = client.post("/api/courses", json={"name": entry.course_name})
                response.raise_for_status()
                courses[entry.course_name] = response.json()["id"]
            course_id = courses[entry.course_name]
            with path.open("rb") as source:
                response = client.post(f"/api/courses/{course_id}/documents", files={
                    "file": (path.name, source, "application/pdf"),
                })
            if response.status_code != 202:
                raise EvaluationError(f"导入未完成：{path.name}；{response.text}")
            document_id = response.json()["id"]
            roles[document_id] = entry.role
            deadline = time.monotonic() + 240
            while True:
                doc = app.state.storage.get_document(document_id)
                if doc["status"] == "FAILED":
                    raise EvaluationError(f"{path.name}：{doc['error']}")
                if doc["status"] == "READY" and doc["text_status"] in {"COMPLETE", "PARTIAL", "NO_TEXT", "FAILED"}:
                    imported.append({"filename": path.name, "id": document_id, "course_id": course_id,
                                     "text_status": doc["text_status"]})
                    break
                if time.monotonic() > deadline:
                    raise EvaluationError(f"{path.name} 处理超时，未冻结为可用评测库。")
                time.sleep(0.1)
    frozen = freeze(bundle, roles, {"kind": "user-selected-course-material", "title": manifest.title})
    write_json(bundle / "import-result.json", imported)
    write_json(bundle / "questions.draft.json", {
        "version": 1, "title": manifest.title, "purpose": "Annotate evidence before evaluation.",
        "corpus_sha256": hashlib.sha256(canonical(frozen)).hexdigest(), "cases": [],
    })
    return bundle


def compact(text):
    # Keep punctuation, case and numbers; only PDF line wrapping is ignored.
    return re.sub(r"\s+", "", text)


def fact_hits(facts, sources):
    return [
        any(s["document_id"] == f.document_id and s["page_number"] == f.page_number
            and compact(f.quote) in compact(s["text"]) for s in sources)
        for f in facts
    ]


def verify_sources(storage, corpus, case, sources):
    docs = {d["id"]: d for d in corpus["documents"]}
    pages = {(p["document_id"], p["page_number"]): p for p in corpus["pages"]}
    identities, source_ids = set(), set()
    for source in sources:
        doc = docs.get(source["document_id"])
        page = pages.get((source["document_id"], source["page_number"]))
        identity = (source["document_id"], source["page_number"], source["offset"])
        if (not doc or doc["course_id"] != case.course_id or not page or identity in identities
                or source["source_id"] in source_ids or not source["text"]
                or type(source["offset"]) is not int or source["offset"] < 0
                or page["run_id"] != source["run_id"] or page["text_hash"] != source["text_hash"]
                or page["text"][source["offset"]:source["offset"] + len(source["text"])] != source["text"]):
            raise EvaluationError(f"{case.id} 返回跨课程、重复或无法定位的原文，不能作为有效命中。")
        identities.add(identity)
        source_ids.add(source["source_id"])
    if source_changes(storage, case.course_id, sources):
        raise EvaluationError(f"{case.id} 来源已变化，停止评分。")


def metric(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "rate": numerator / denominator if denominator else None}


def summarize(results, with_model):
    answerable = [r for r in results if r["answerable"]]
    absent = [r for r in results if not r["answerable"]]
    facts = sum(len(r["top_k_fact_hits"]) for r in answerable)
    summary = {
        "answerable_questions": len(answerable), "unanswerable_questions": len(absent),
        "any_evidence_hit_at_k": metric(sum(any(r["top_k_fact_hits"]) for r in answerable), len(answerable)),
        "all_required_evidence_at_k": metric(sum(all(r["top_k_fact_hits"]) for r in answerable), len(answerable)),
        "required_fact_recall_at_k": metric(sum(sum(r["top_k_fact_hits"]) for r in answerable), facts),
        "mean_reciprocal_rank_at_k": (
            sum(r["reciprocal_rank_at_k"] for r in answerable) / len(answerable) if answerable else None),
        "retrieval_failures": sum(bool(r.get("retrieval_error")) for r in results),
        "model_calls": sum(r["model_called"] for r in results),
        "unanswerable_refused_before_model": sum(
            r["status"] == "INSUFFICIENT" and not r["model_called"] for r in absent) if with_model else None,
        "unanswerable_model_abstained": sum(r["outcome"] == "model_abstained" for r in absent) if with_model else None,
        "unanswerable_completed_answers": sum(r["status"] == "COMPLETE" for r in absent) if with_model else None,
        "pipeline_insufficient": metric(sum(r["status"] == "INSUFFICIENT" for r in absent), len(absent)) if with_model else None,
        "answers_covering_all_gold_facts": metric(
            sum(r["status"] == "COMPLETE" and all(r["answer_fact_hits"]) for r in answerable),
            len(answerable)) if with_model else None,
        "model_service_failures": sum(r["outcome"] == "model_service_error" for r in results),
        "answer_validation_failures": sum(r["outcome"] == "answer_validation_error" for r in results),
        "manual_semantic_correctness": "NOT_SCORED",
    }
    return summary


def evaluate_case(storage, corpus, case, top_k, model=None):
    from app.local_model import ModelError
    result = {"id": case.id, "question": case.question, "course_id": case.course_id,
              "category": case.category, "split": case.split, "answerable": case.answerable,
              "facts": [f.model_dump() for f in case.facts], "model_called": False,
              "status": "NOT_RUN", "outcome": "retrieval_only", "sources": [], "claims": []}
    started = time.monotonic()
    try:
        retrieved = retrieve(storage, case.course_id, case.question)
    except (ValueError, sqlite3.Error) as error:
        result.update(status="FAILED", outcome="retrieval_error", retrieval_error=str(error),
                      top_k_fact_hits=[False] * len(case.facts), all_fact_hits=[False] * len(case.facts),
                      answer_fact_hits=[False] * len(case.facts), reciprocal_rank_at_k=0,
                      retrieval_seconds=round(time.monotonic() - started, 6))
        return result
    sources = retrieved["sources"]
    verify_sources(storage, corpus, case, sources)
    result.update(sources=sources, diagnostics=retrieved["diagnostics"],
                  top_k_fact_hits=fact_hits(case.facts, sources[:top_k]),
                  all_fact_hits=fact_hits(case.facts, sources),
                  answer_fact_hits=[False] * len(case.facts),
                  reciprocal_rank_at_k=next(
                      (1 / rank for rank, s in enumerate(sources[:top_k], 1)
                       if any(fact_hits(case.facts, [s]))), 0),
                  retrieval_seconds=round(time.monotonic() - started, 6))
    result["retrieval_assessment"] = (
        "unanswerable_no_gold" if not case.answerable else
        "all_gold_found" if all(result["all_fact_hits"]) else
        "partial_gold_found" if any(result["all_fact_hits"]) else "no_gold_found"
    )
    if model is None:
        return result
    if not sources:
        result.update(status="INSUFFICIENT", outcome="retrieval_miss")
    elif retrieved["diagnostics"]["missing_concepts"]:
        result.update(status="INSUFFICIENT", outcome="evidence_gap")
    elif issue := evidence_scope_issue(case.question, sources):
        result.update(status="INSUFFICIENT", outcome="answer_scope_insufficient", message=issue)
    else:
        started = time.monotonic()
        result["model_called"] = True
        try:
            answer = model.generate(case.question, sources)
            result["raw_model_result"] = answer
            claims = validate_answer(answer, sources, case.question)
            if source_changes(storage, case.course_id, sources):
                raise EvaluationError("推理后来源改变，不能继续评分。")
            selected = [{**s, "text": c["text"]} for c in claims for s in sources if s["source_id"] == c["source_id"]]
            result.update(status="COMPLETE" if claims else "INSUFFICIENT",
                          outcome="extractive_answer" if claims else "model_abstained",
                          claims=claims, answer_fact_hits=fact_hits(case.facts, selected))
        except ModelError as error:
            result.update(status="FAILED", outcome=error.kind, message=str(error))
        result["model_seconds"] = round(time.monotonic() - started, 6)
    return result


def report_markdown(report):
    summary = report["summary"]
    def rate(value):
        if value is None:
            return "未运行"
        suffix = f"{100 * value['rate']:.1f}%" if value["rate"] is not None else "无分母"
        return f"{value['numerator']}/{value['denominator']}（{suffix}）"
    lines = [
        "# 课程问答评测基线", "",
        f"资料类型：{report['provenance']['kind']}；题目：{len(report['results'])}；"
        f"其中可回答 {summary['answerable_questions']}，无依据 {summary['unanswerable_questions']}。",
        f"检索方法：{report['retriever']}；模型生成尝试 {summary['model_calls']} 次（故障也计尝试）。",
        "", f"- 前 {report['top_k']} 条至少命中一个标准证据：{rate(summary['any_evidence_hit_at_k'])}",
        f"- 前 {report['top_k']} 条找全所有标准证据：{rate(summary['all_required_evidence_at_k'])}",
        f"- 标准要点召回：{rate(summary['required_fact_recall_at_k'])}",
        f"- 完成回答且覆盖所有标准要点：{rate(summary['answers_covering_all_gold_facts'])}",
        f"- 无依据题返回依据不足：{rate(summary['pipeline_insufficient'])}",
        f"- 模型服务故障：{summary['model_service_failures']}；回答校验失败：{summary['answer_validation_failures']}",
        "", "这些数字衡量固定原句覆盖，不是语义正确率。无依据题的流水线拒答不等于模型亲自拒答。",
        ("本示例曾参与开发调试，不能作为未见测试集或泛化能力证明。真实语料请另行冻结。"
         if report["provenance"]["kind"] == "sample-development"
         else "development 用于调试；holdout 需在优化前独立冻结，程序标签本身不证明无数据泄漏。"),
        "", "| 题号 | 问题 | 检索 | 处理结果 | 真模型调用 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in report["results"]:
        question = row["question"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {row['id']} | {question} | {row.get('retrieval_assessment', 'retrieval_error')} "
                     f"| {row['outcome']} | {'是' if row['model_called'] else '否'} |")
    lines += ["", "逐条原文、物理页码、标准要点、原始选择和校验失败原因见同目录 report.json。",
              "人工仍需核对：原文是否回答了问题、否定和条件是否完整、是否遗漏必要事实。"]
    return "\n".join(lines) + "\n"


def run_evaluation(bundle_path, suite_path=None, output=None, with_model=False, top_k=5):
    if type(top_k) is not int or not 1 <= top_k <= 12:
        raise EvaluationError("top-k 必须在 1 到 12 之间。")
    bundle = outside_production(bundle_path)
    # Reject unmarked directories before even creating a lock or data directory.
    if read_json(bundle / "marker.json") != MARKER:
        raise EvaluationError("这个目录不是独立评测资料库。")
    # Coordinate with other app/evaluation processes without initializing/migrating it.
    with single_library_process(bundle / "data"):
        bundle, storage, corpus = load_bundle(bundle)
        suite_path = Path(suite_path or bundle / "questions.json")
        suite = Suite.model_validate(read_json(suite_path))
        fingerprint = validate_suite(suite, corpus)
        target = new_directory(output, prefix="run")
        model, identity = None, None
        if with_model:
            from app.local_model import LocalModel, MODEL
            model = LocalModel()
            tags = model.request("GET", "/api/tags")
            identity = next((m for m in tags.get("models", []) if m.get("name") == MODEL), None)
            if identity is None:
                raise EvaluationError("本机没有既有 qwen2:1.5b，本工具不会下载模型。")
        report = {
            "version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
            "corpus_sha256": fingerprint, "suite_sha256": hashlib.sha256(canonical(suite.model_dump())).hexdigest(),
            "bundle": str(bundle), "suite": str(suite_path.resolve()), "top_k": top_k,
            "retriever": "local-ngrams-context-v2", "mode": "local_model" if with_model else "retrieval_only",
            "metric_protocol": "exact-fact-passages-v1", "embedding": None,
            "model": identity, "provenance": read_json(bundle / "provenance.json"),
            "code_sha256": {name: checksum(ROOT / name) for name in
                            ("app/retrieval.py", "app/qa.py", "app/local_model.py", "tools/learning_evaluation.py")},
            "grading": "Exact whitespace-normalized gold quotation coverage; no automatic semantic correctness claim.",
            "status": "RUNNING", "results": [],
        }
        for name in report["code_sha256"]:
            copy = target / "code" / name
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes((ROOT / name).read_bytes())
        def save():
            report["summary"] = summarize(report["results"], with_model)
            report["by_split"] = {
                split: summarize([r for r in report["results"] if r["split"] == split], with_model)
                for split in ("development", "holdout")
            }
            write_json(target / "report.json", report)
            (target / "report.md").write_text(report_markdown(report), encoding="utf-8")
        save()
        for case in suite.cases:
            row = evaluate_case(storage, corpus, case, top_k, model)
            report["results"].append(row)
            save()
            print(json.dumps({k: row[k] for k in ("id", "outcome", "top_k_fact_hits", "model_called")}, ensure_ascii=False), flush=True)
        load_bundle(bundle)
        report["status"] = "COMPLETE"
        save()
        return target


def compare_reports(before_path, after_path):
    before, after = read_json(before_path), read_json(after_path)
    for key in ("corpus_sha256", "suite_sha256", "top_k", "mode", "metric_protocol", "embedding"):
        if before[key] != after[key]:
            raise EvaluationError(f"{key} 不同，不能宣称同条件改进。")
    if before["status"] != "COMPLETE" or after["status"] != "COMPLETE":
        raise EvaluationError("只能比较完整运行。")
    if (before["code_sha256"]["tools/learning_evaluation.py"]
            != after["code_sha256"]["tools/learning_evaluation.py"]):
        raise EvaluationError("评分工具已变化，需使用同一评分版本重新运行两种方法，不能混用成绩。")
    if before["model"] != after["model"]:
        # Model size/loaded timestamps are not model identity; name+digest are.
        identities = [{k: (r["model"] or {}).get(k) for k in ("name", "digest")} for r in (before, after)]
        if identities[0] != identities[1]:
            raise EvaluationError("模型或模型摘要不同，不能作为固定模型的检索对比。")
    return {"same_corpus_suite_k_mode_and_model": True,
            "before": before["summary"], "after": after["summary"],
            "same_retriever_code": before["code_sha256"]["app/retrieval.py"] == after["code_sha256"]["app/retrieval.py"],
            "note": "同一检索代码重复运行只验证可重复性，不代表方法改进。"}


def main():
    parser = argparse.ArgumentParser(description="知页：隔离资料与固定证据评测")
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample", help="创建三页示例的独立评测库")
    sample.add_argument("--output", type=Path)
    imported = commands.add_parser("import-pdfs", help="从明确列出的本机 PDF 导入独立资料库")
    imported.add_argument("--manifest", type=Path, required=True)
    imported.add_argument("--output", type=Path)
    run = commands.add_parser("run", help="默认只测检索；显式开关才调用现有本机模型")
    run.add_argument("--bundle", type=Path, required=True)
    run.add_argument("--suite", type=Path)
    run.add_argument("--output", type=Path)
    run.add_argument("--top-k", type=int, default=5)
    run.add_argument("--with-model", action="store_true")
    compare = commands.add_parser("compare", help="仅比较同资料、题目、K、模式及模型的完整结果")
    compare.add_argument("--before", type=Path, required=True)
    compare.add_argument("--after", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "sample":
            result = {"bundle": str(sample_bundle(args.output))}
        elif args.command == "import-pdfs":
            result = {"bundle": str(import_pdfs(args.manifest, args.output))}
        elif args.command == "run":
            result = {"report_directory": str(run_evaluation(
                args.bundle, args.suite, args.output, args.with_model, args.top_k))}
        else:
            result = compare_reports(args.before, args.after)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, sqlite3.Error, ModelError) as error:
        parser.exit(2, f"评测未完成：{error}\n")


if __name__ == "__main__":
    main()
