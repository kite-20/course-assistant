import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.local_model import LocalModel, MODEL, ModelError
from app.main import create_app
from app.qa import validate_answer
from app.retrieval import retrieve
from app.storage import Storage, utc_now
from tests.pdf_factory import make_pdf
from tests.test_library import create_course, library, upload
from tests.test_search import chinese_pdf
from tests.test_text_extraction import wait_text


def ask(client, course, question="进程和线程有什么区别？"):
    result = client.post(f"/api/courses/{course}/questions", json={"question": question})
    assert result.status_code == 202, result.text
    return result.json()


def wait_answer(client, course, question_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(f"/api/courses/{course}/questions/{question_id}")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        job = response.json()
        if job["status"] not in {"QUEUED", "RETRIEVING", "ANSWERING"}:
            return job
        time.sleep(0.03)
    pytest.fail("Answer worker did not reach terminal state")


def sample(client, course):
    document_id = upload(client, course, chinese_pdf()).json()["id"]
    wait_text(client, course, document_id)
    return document_id


def backed_answer(question, sources):
    chosen = next(source for source in sources if "进程通常是" in source["text"])
    selected = [chosen]
    if "线程" in question:
        selected.append(next(source for source in sources if "线程是进程中的执行单元" in source["text"]))
    return {"insufficient": False, "claims": [
        {"text": source["text"], "source_id": source["source_id"]} for source in selected
    ]}


def test_course_qa_real_retrieval_physical_source_and_isolation(library):
    client, app = library
    course, other = create_course(client), create_course(client, "其他课程")
    document = sample(client, course)
    foreign = sample(client, other)
    seen = []

    def generator(question, sources):
        seen.append(sources)
        return backed_answer(question, sources)

    app.state.qa.generator = generator
    job = wait_answer(client, course, ask(client, course)["id"])
    assert job["status"] == "COMPLETE" and not job["stale"]
    assert all(source["document_id"] == document for source in seen[0])
    assert all(source["document_id"] != foreign for source in seen[0])
    claim = job["claims"][0]
    source = next(s for s in job["sources"] if s["source_id"] == claim["source_id"])
    assert source["page_number"] == 2 and source["filename"] == "课程讲义.pdf"
    page = client.get(f"/api/documents/{document}/pages/2/text").json()
    assert claim["quote"] in page["page"]["text"]
    assert source["run_id"] == page["run_id"] and source["text_hash"] == page["page"]["text_hash"]
    assert client.get(f"/api/courses/{other}/questions/{job['id']}").status_code == 404
    assert client.get(f"/api/courses/{other}/questions").json()["items"] == []
    with app.state.storage.connect() as db:
        db.execute("UPDATE courses SET owner_id='other' WHERE id=?", (course,))
    assert client.get(f"/api/courses/{course}/questions/{job['id']}").status_code == 404


def test_no_evidence_does_not_call_model_and_is_not_success(library):
    client, app = library
    course = create_course(client)
    sample(client, course)
    app.state.qa.generator = lambda *_: pytest.fail("Unrelated question must not invoke model")
    job = wait_answer(client, course, ask(client, course, "量子纠缠的实验原理是什么？")["id"])
    assert job["status"] == "INSUFFICIENT"
    assert "不足" in job["message"] or "没有找到" in job["message"]
    assert not job["claims"] and not job["sources"]


def test_model_can_abstain_despite_keyword_matches(library):
    client, app = library
    course = create_course(client)
    sample(client, course)
    app.state.qa.generator = lambda *_: {"insufficient": True, "claims": []}
    job = wait_answer(client, course, ask(client, course)["id"])
    assert job["sources"] and job["status"] == "INSUFFICIENT" and not job["claims"]


def test_failure_reason_retry_and_visible_answering_state(library):
    client, app = library
    course = create_course(client)
    sample(client, course)
    entered, release = threading.Event(), threading.Event()

    def fail(*_):
        entered.set()
        assert release.wait(5)
        raise ModelError("无法连接本机 Ollama，请打开后重试。")

    app.state.qa.generator = fail
    job = ask(client, course)
    try:
        assert entered.wait(3)
        assert client.get(f"/api/courses/{course}/questions/{job['id']}").json()["status"] == "ANSWERING"
        assert client.post(f"/api/courses/{course}/questions/{job['id']}/retry").status_code == 409
    finally:
        release.set()
    failed = wait_answer(client, course, job["id"])
    assert failed["status"] == "FAILED" and "Ollama" in failed["message"]
    app.state.qa.generator = backed_answer
    retry = client.post(f"/api/courses/{course}/questions/{job['id']}/retry")
    assert retry.status_code == 202
    assert retry.json()["id"] != job["id"]
    assert wait_answer(client, course, retry.json()["id"])["status"] == "COMPLETE"
    assert len(client.get(f"/api/courses/{course}/questions").json()["items"]) == 2


def test_reextract_invalidates_history_new_questions_use_current_text(library):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    app.state.qa.generator = backed_answer
    first = wait_answer(client, course, ask(client, course)["id"])
    assert first["status"] == "COMPLETE"
    app.state.worker.stop()
    assert client.post(f"/api/documents/{document}/text-extraction").status_code == 202
    old = client.get(f"/api/courses/{course}/questions/{first['id']}").json()
    assert old["stale"] and old["claims"] == first["claims"]
    with app.state.storage.connect() as db:
        db.execute(
            """UPDATE documents SET text_status='COMPLETE',text_run_id='current',
               text_pages=1,text_processed_pages=1 WHERE id=?""", (document,),
        )
        db.execute(
            """INSERT INTO document_pages VALUES(?,2,'current','TEXT',?,'new-hash',NULL,?)""",
            (document, "进程是按新版定义记录的资源管理单位。", utc_now()),
        )
    observed = []

    def current(question, sources):
        observed.extend(sources)
        return {"insufficient": False, "claims": [{"text": sources[0]["text"], "source_id": 1}]}

    app.state.qa.generator = current
    fresh = wait_answer(client, course, ask(client, course, "进程是什么？")["id"])
    assert fresh["status"] == "COMPLETE"
    assert observed and all(s["run_id"] == "current" and "新版" in s["text"] for s in observed)
    assert all(s["text_hash"] == "new-hash" for s in fresh["sources"])


def test_changes_while_answering_block_completion(library):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    app.state.worker.stop()

    def mutate(question, sources):
        app.state.storage.queue_extraction(document)
        return backed_answer(question, sources)

    app.state.qa.generator = mutate
    job = wait_answer(client, course, ask(client, course)["id"])
    assert job["status"] == "FAILED" and "回答期间" in job["message"]
    assert not job["claims"] and job["stale"]


def test_unusable_documents_excluded_with_coverage(library):
    client, app = library
    course = create_course(client)
    ids = []
    for variant in range(4):
        document = upload(client, course, chinese_pdf(str(variant))).json()["id"]
        wait_text(client, course, document)
        ids.append(document)
    app.state.worker.stop()
    with app.state.storage.connect() as db:
        for document, status in zip(ids, ("NOT_STARTED", "PROCESSING", "NO_TEXT", "FAILED")):
            db.execute("UPDATE documents SET text_status=? WHERE id=?", (status, document))
    app.state.qa.generator = lambda *_: pytest.fail("Unusable pages were sent to model")
    job = wait_answer(client, course, ask(client, course)["id"])
    assert job["status"] == "INSUFFICIENT"
    assert not job["sources"]
    assert all(job["coverage"][key] == 1 for key in ("not_started", "processing", "no_text", "failed"))


def test_answer_and_sources_survive_restart_and_interruption_is_explicit(tmp_path):
    root = tmp_path / "persistent"
    with TestClient(create_app(root)) as client:
        course = create_course(client)
        sample(client, course)
        client.app.state.qa.generator = backed_answer
        complete = wait_answer(client, course, ask(client, course)["id"])
    storage = Storage(root)
    with storage.connect() as db:
        db.execute(
            """INSERT INTO qa_jobs(id,course_id,question,model,status,created_at,updated_at)
               VALUES('interrupted',?,'进程是什么',?,'ANSWERING',?,?)""",
            (course, MODEL, utc_now(), utc_now()),
        )
    with TestClient(create_app(root)) as client:
        assert client.get(f"/api/courses/{course}/questions/{complete['id']}").json() == complete
        interrupted = client.get(f"/api/courses/{course}/questions/interrupted").json()
        assert interrupted["status"] == "FAILED" and "中断" in interrupted["message"]


def test_invalid_questions_and_bounded_queue(library):
    client, app = library
    course = create_course(client)
    app.state.qa.stop()
    for value in ("", " ", "x", "a" * 301, "进程\n是什么", "进程\u200b定义"):
        assert client.post(f"/api/courses/{course}/questions", json={"question": value}).status_code == 422
    assert client.post("/api/courses/foreign/questions", json={"question": "什么问题"}).status_code == 404
    for _ in range(3):
        ask(client, course)
    assert client.post(f"/api/courses/{course}/questions", json={"question": "另一个问题"}).status_code == 429


def test_citation_validation_realigns_swaps_and_rejects_unsupported_answers():
    sources = [
        {"source_id": 1, "text": "线程是进程中的执行单元。"},
        {"source_id": 2, "text": "进程通常是操作系统分配和管理资源的基本单位。"},
    ]
    result = validate_answer({"insufficient": False, "claims": [
        {"text": sources[1]["text"], "source_id": 1, "quote": "伪造摘录"},
    ]}, sources)
    assert result[0]["source_id"] == 2
    assert result[0]["quote"] == sources[1]["text"]
    for claim in (
        {"text": "线程是进程中的执行单元。", "source_id": 999},
        {"text": "量子纠缠可以实现超光速通信。", "source_id": 1},
        {"text": "线程不是进程中的执行单元。", "source_id": 1},
    ):
        with pytest.raises(ModelError):
            validate_answer({"insufficient": False, "claims": [claim]}, sources)


def test_local_model_uses_only_approved_model_and_current_sources(monkeypatch):
    requests = []

    def request(self, method, path, payload=None, timeout=3):
        requests.append((method, path, payload))
        if path == "/api/tags":
            return {"models": [{"name": MODEL}]}
        return {"done": True, "response": '{"source_ids":[1]}'}

    monkeypatch.setattr(LocalModel, "request", request)
    model = LocalModel()
    result = model.generate("one question", [{"source_id": 1, "text": "current evidence"}])
    assert not result["insufficient"]
    assert result["claims"] == [{"text": "current evidence", "source_id": 1}]
    body = requests[-1][2]
    assert body["model"] == MODEL
    assert "current evidence" in body["prompt"] and "one question" in body["prompt"]
    assert "messages" not in body and body["stream"] is False
    assert [call[1] for call in requests] == ["/api/tags", "/api/generate"]


def test_missing_model_does_not_generate_or_download(monkeypatch):
    calls = []

    def request(self, method, path, payload=None, timeout=3):
        calls.append(path)
        return {"models": [{"name": "unapproved-model"}]}

    monkeypatch.setattr(LocalModel, "request", request)
    with pytest.raises(ModelError, match="不会下载"):
        LocalModel().generate("问题", [{"source_id": 1, "text": "原文"}])
    assert calls == ["/api/tags"]


def test_retrieval_budget_has_explicit_failure(library, monkeypatch):
    client, app = library
    course = create_course(client)
    sample(client, course)
    monkeypatch.setattr("app.retrieval.MAX_SCANNED_CHARACTERS", 10)
    app.state.qa.generator = lambda *_: pytest.fail("Budget error must not invoke model")
    job = wait_answer(client, course, ask(client, course)["id"])
    assert job["status"] == "FAILED" and "预算" in job["message"]
