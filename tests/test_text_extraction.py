import hashlib
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.storage import Storage
from app.text_tasks import extract_document
from app.worker import DocumentWorker
from tests.pdf_factory import make_pdf
from tests.test_library import create_course, library, upload, wait_document


TERMINAL = {"COMPLETE", "PARTIAL", "NO_TEXT", "FAILED"}


def wait_text(client, course_id, document_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        documents = client.get(f"/api/courses/{course_id}/documents").json()["items"]
        document = next(item for item in documents if item["id"] == document_id)
        if document["text_status"] in TERMINAL:
            return document
        time.sleep(0.05)
    pytest.fail("Text extraction did not reach a terminal state")


def page_text(client, document_id, page=1):
    response = client.get(f"/api/documents/{document_id}/pages/{page}/text")
    assert response.status_code == 200, response.text
    return response.json()


def test_new_upload_extracts_exact_page_mapping_and_chinese_sample(library):
    client, app = library
    course_id = create_course(client)
    payload = make_pdf(["PAGE_ONE: processes", "PAGE_TWO: deadlocks"])
    document_id = upload(client, course_id, payload).json()["id"]
    result = wait_text(client, course_id, document_id)
    assert result["text_status"] == "COMPLETE"
    assert result["text_processed_pages"] == result["text_pages"] == 2
    for page, expected in [(1, "PAGE_ONE: processes"), (2, "PAGE_TWO: deadlocks")]:
        body = page_text(client, document_id, page)
        assert body["page"]["text"] == expected
        assert body["page_number"] == body["page"]["page_number"] == page
        assert body["document_id"] == document_id
        assert body["filename"] == "课程讲义.pdf"
        assert body["parser_version"].startswith("pypdf/")
        assert body["page"]["text_hash"] == hashlib.sha256(expected.encode()).hexdigest()
    assert client.get(f"/api/documents/{document_id}/pages/3/text").status_code == 404
    assert client.get(f"/api/documents/{document_id}/pages/0/text").status_code == 404
    sample = next((Path(__file__).parent.parent / "assets").glob("*.pdf")).read_bytes()
    sample_id = upload(client, course_id, sample, "中文讲义.pdf").json()["id"]
    assert wait_text(client, course_id, sample_id)["text_status"] == "COMPLETE"
    assert "进程与线程" in page_text(client, sample_id, 2)["page"]["text"]
    assert "循环等待" in page_text(client, sample_id, 3)["page"]["text"]


@pytest.mark.parametrize(
    "pages,status,text_count,empty_count",
    [
        ([None, None], "NO_TEXT", 0, 2),
        (["__IMAGE_ONLY__"], "NO_TEXT", 0, 1),
        (["First page text", None, "__IMAGE_ONLY__"], "PARTIAL", 1, 2),
    ],
)
def test_blank_and_scanned_pages_not_reported_as_success(library, pages, status, text_count, empty_count):
    client, _ = library
    course_id = create_course(client)
    payload = make_pdf(pages)
    document_id = upload(client, course_id, payload).json()["id"]
    result = wait_text(client, course_id, document_id)
    assert result["text_status"] == status
    assert result["text_pages"] == text_count
    assert result["text_empty_pages"] == empty_count
    assert result["text_processed_pages"] == len(pages)
    assert result["text_error"]
    blank_page = 1 if not text_count else 2
    body = page_text(client, document_id, blank_page)
    assert body["page"]["status"] == "EMPTY"
    assert body["page"]["text"] == ""
    assert client.get(f"/api/documents/{document_id}/file").content == payload
    assert client.get(f"/api/documents/{document_id}/pages/{blank_page}").status_code == 200


def test_duplicate_extraction_is_rejected_and_retry_replaces_rows(library):
    client, app = library
    course_id = create_course(client)
    document_id = upload(client, course_id, make_pdf(["ONE", "TWO"])).json()["id"]
    first = wait_text(client, course_id, document_id)
    app.state.worker.stop()
    try:
        queued = client.post(f"/api/documents/{document_id}/text-extraction")
        assert queued.status_code == 202
        assert queued.json()["text_run_id"] != first["text_run_id"]
        assert client.post(f"/api/documents/{document_id}/text-extraction").status_code == 409
        assert page_text(client, document_id)["page"] is None
        assert app.state.storage.query("SELECT * FROM document_pages") == []
    finally:
        app.state.worker = DocumentWorker(app.state.storage)
        app.state.worker.start()
    try:
        second = wait_text(client, course_id, document_id)
        assert second["text_status"] == "COMPLETE"
        assert second["text_run_id"] != first["text_run_id"]
        assert len(app.state.storage.query("SELECT * FROM document_pages")) == 2
    finally:
        app.state.worker.stop()


def test_extraction_failure_does_not_break_preview_and_can_retry(library, monkeypatch):
    client, app = library
    original_execute = app.state.worker.execute

    def fault(arguments, timeout, message):
        if "app.text_tasks" in arguments:
            return {"ok": False, "error": "模拟文字提取超时，请重试。"}
        return original_execute(arguments, timeout, message)

    monkeypatch.setattr(app.state.worker, "execute", fault)
    course_id = create_course(client)
    payload = make_pdf(["RETRY"])
    document_id = upload(client, course_id, payload).json()["id"]
    result = wait_text(client, course_id, document_id)
    assert result["text_status"] == "FAILED"
    assert "超时" in result["text_error"]
    assert result["status"] == "READY"
    assert client.get(f"/api/documents/{document_id}/file").content == payload
    assert client.get(f"/api/documents/{document_id}/pages/1").status_code == 200
    monkeypatch.setattr(app.state.worker, "execute", original_execute)
    assert client.post(f"/api/documents/{document_id}/text-extraction").status_code == 202
    assert wait_text(client, course_id, document_id)["text_status"] == "COMPLETE"


def test_page_failure_is_distinct_from_no_text_and_progress_is_persisted(library, monkeypatch):
    client, app = library
    course_id = create_course(client)
    document_id = upload(client, course_id, make_pdf(["ONE", "TWO"])).json()["id"]
    wait_text(client, course_id, document_id)
    app.state.worker.stop()
    storage = app.state.storage
    storage.queue_extraction(document_id)
    run_id = storage.get_document(document_id)["text_run_id"]
    with storage.connect() as db:
        db.execute("UPDATE documents SET text_status='PROCESSING' WHERE id=?", (document_id,))

    class GoodPage:
        def extract_text(self):
            return "persisted first page"

    class BadPage:
        def extract_text(self):
            # First page must already be committed and visible before second starts.
            assert storage.get_document(document_id)["text_processed_pages"] == 1
            assert storage.query("SELECT text FROM document_pages")[0]["text"] == "persisted first page"
            raise ValueError("unsupported page")

    class Reader:
        is_encrypted = False
        pages = [GoodPage(), BadPage()]

    monkeypatch.setattr("app.text_tasks.PdfReader", lambda *args, **kwargs: Reader())
    assert extract_document(storage, document_id, run_id)["ok"]
    rows = storage.query("SELECT * FROM document_pages ORDER BY page_number")
    assert [row["status"] for row in rows] == ["TEXT", "FAILED"]
    assert rows[1]["error"]
    document = storage.get_document(document_id)
    assert document["text_processed_pages"] == 2
    assert document["text_failed_pages"] == 1
    assert document["text_empty_pages"] == 0
    assert document["text_pages"] == 1
    assert not extract_document(storage, document_id, "stale-run")["ok"]


def test_text_process_timeout_is_bounded(tmp_path):
    storage = Storage(tmp_path)
    storage.initialize()
    worker = DocumentWorker(storage)
    result = worker.execute(["-c", "import time; time.sleep(5)"], 0.05, "测试超时")
    assert result == {"ok": False, "error": "测试超时"}
    assert worker.process.poll() is not None


@pytest.mark.parametrize(
    "page_values,expected_status",
    [([None, None], "FAILED"), (["TEXT", None], "PARTIAL")],
)
def test_worker_classifies_page_parsing_failures(library, monkeypatch, page_values, expected_status):
    client, app = library
    course_id = create_course(client)
    document_id = upload(client, course_id, make_pdf(["ONE", "TWO"])).json()["id"]
    wait_text(client, course_id, document_id)
    app.state.worker.stop()
    storage = app.state.storage
    storage.queue_extraction(document_id)

    class Page:
        def __init__(self, value):
            self.value = value

        def extract_text(self):
            if self.value is None:
                raise ValueError("unsupported encoding")
            return self.value

    class Reader:
        is_encrypted = False
        pages = [Page(value) for value in page_values]

    monkeypatch.setattr("app.text_tasks.PdfReader", lambda *args, **kwargs: Reader())
    worker = DocumentWorker(storage)
    monkeypatch.setattr(
        worker, "execute",
        lambda arguments, *_: extract_document(storage, arguments[-2], arguments[-1]),
    )
    worker.extract(storage.get_document(document_id))
    result = storage.get_document(document_id)
    assert result["text_status"] == expected_status
    assert result["text_failed_pages"] == page_values.count(None)
    assert result["text_empty_pages"] == 0
    assert result["text_error"]
    assert result["status"] == "READY"
    assert page_text(client, document_id, 2)["page"]["status"] == "FAILED"


def test_restored_original_rebuilds_text_without_stale_rows(library):
    client, app = library
    course_id = create_course(client)
    payload = make_pdf(["RESTORED_ONE", "RESTORED_TWO"])
    document_id = upload(client, course_id, payload).json()["id"]
    first = wait_text(client, course_id, document_id)
    app.state.storage.file_path(document_id).unlink()
    assert client.get(f"/api/documents/{document_id}/pages/1/text").status_code == 410
    assert app.state.storage.get_document(document_id)["text_run_id"] is None
    restored = upload(client, course_id, payload)
    assert restored.status_code == 202
    assert restored.json()["id"] == document_id
    result = wait_text(client, course_id, document_id)
    assert result["text_status"] == "COMPLETE"
    assert result["text_run_id"] != first["text_run_id"]
    assert page_text(client, document_id, 2)["page"]["text"] == "RESTORED_TWO"
    assert len(app.state.storage.query("SELECT * FROM document_pages")) == 2


def test_text_api_permissions_and_preinspection_state(library):
    client, app = library
    course_id = create_course(client)
    document_id = upload(client, course_id, make_pdf(["PRIVATE"])).json()["id"]
    wait_text(client, course_id, document_id)
    app.state.worker.stop()
    with app.state.storage.connect() as db:
        db.execute("UPDATE documents SET status='QUEUED' WHERE id=?", (document_id,))
    assert client.post(f"/api/documents/{document_id}/text-extraction").status_code == 409
    assert client.get(f"/api/documents/{document_id}/pages/1/text").status_code == 409
    with app.state.storage.connect() as db:
        db.execute("UPDATE courses SET owner_id='other' WHERE id=?", (course_id,))
    assert client.post(f"/api/documents/{document_id}/text-extraction").status_code == 404
    assert client.get(f"/api/documents/{document_id}/pages/1/text").status_code == 404
    assert client.post("/api/documents/missing/text-extraction").status_code == 404


def test_v1_migration_existing_file_can_extract_and_restart_retains_results(tmp_path):
    data = tmp_path / "v1"
    (data / "uploads").mkdir(parents=True)
    payload = make_pdf(["PERSIST_PAGE_ONE", "PERSIST_PAGE_TWO"])
    (data / "uploads/old-doc.pdf").write_bytes(payload)
    with sqlite3.connect(data / "library.sqlite3") as db:
        db.executescript("""
            CREATE TABLE courses(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL DEFAULT 'local',
                name TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(owner_id,name));
            CREATE TABLE documents(id TEXT PRIMARY KEY,course_id TEXT NOT NULL REFERENCES courses(id),
                name TEXT NOT NULL,size_bytes INTEGER NOT NULL,sha256 TEXT NOT NULL,status TEXT NOT NULL,
                page_count INTEGER,error TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
                UNIQUE(course_id,sha256));
            INSERT INTO courses VALUES('old-course','local','旧课程','2026-11-03');
            PRAGMA user_version=1;
        """)
        db.execute(
            "INSERT INTO documents VALUES(?,?,?,?,?,'READY',2,NULL,'2026-11-03','2026-11-03')",
            ("old-doc", "old-course", "旧讲义.pdf", len(payload), hashlib.sha256(payload).hexdigest()),
        )
    app = create_app(data)
    with TestClient(app) as client:
        existing = client.get("/api/courses/old-course/documents").json()["items"][0]
        assert existing["text_status"] == "NOT_STARTED"
        assert existing["id"] == "old-doc"
        assert page_text(client, "old-doc")["page"] is None
        assert client.post("/api/documents/old-doc/text-extraction").status_code == 202
        assert wait_text(client, "old-course", "old-doc")["text_status"] == "COMPLETE"
        saved = page_text(client, "old-doc", 2)
    with TestClient(create_app(data)) as client:
        assert page_text(client, "old-doc", 2) == saved
        assert client.get("/api/documents/old-doc/file").content == payload
    with sqlite3.connect(data / "library.sqlite3") as db:
        db.execute("UPDATE documents SET text_status='PROCESSING',text_processed_pages=1")
        db.execute("DELETE FROM document_pages WHERE page_number=2")
    with TestClient(create_app(data)) as client:
        recovered = wait_text(client, "old-course", "old-doc")
        assert recovered["text_status"] == "COMPLETE"
        assert recovered["text_processed_pages"] == 2
        assert recovered["text_run_id"] != saved["run_id"]
        assert page_text(client, "old-doc", 2)["page"]["text"] == "PERSIST_PAGE_TWO"
        assert app.state.storage.query("PRAGMA user_version")[0]["user_version"] == 6
