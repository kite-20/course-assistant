import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from app.main import create_app
from app.storage import utc_now
from app.worker import DocumentWorker
from tests.pdf_factory import make_pdf
from tests.test_library import create_course, library, upload
from tests.test_text_extraction import wait_text
from app.text_tasks import extract_document


def chinese_pdf(variant="original"):
    sample = next((Path(__file__).parent.parent / "assets").glob("*.pdf")).read_bytes()
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(sample)))
    writer.add_metadata({"/Subject": variant})
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def search(client, course_id, query, offset=0):
    response = client.get(f"/api/courses/{course_id}/search", params={"q": query, "offset": offset})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_chinese_cross_file_mapping_snippets_and_course_isolation(library):
    client, app = library
    first = create_course(client, "操作系统")
    second = create_course(client, "其他课程")
    ids = []
    for variant in ["讲义甲", "讲义乙"]:
        document_id = upload(client, first, chinese_pdf(variant), variant + ".pdf").json()["id"]
        wait_text(client, first, document_id)
        ids.append(document_id)
    foreign = upload(client, second, chinese_pdf(), "其他课讲义.pdf").json()["id"]
    wait_text(client, second, foreign)
    filename_only = upload(client, first, make_pdf(["unrelated"]), "进程.pdf").json()["id"]
    wait_text(client, first, filename_only)
    result = search(client, first, "进程")
    assert {item["document_id"] for item in result["items"]} == set(ids)
    assert result["total"] == 4
    for item in result["items"]:
        assert item["page_number"] in {1, 2}
        assert item["page_count"] == 3
        assert "进程" in item["snippet"]
        source = client.get(f"/api/documents/{item['document_id']}/pages/{item['page_number']}/text")
        assert source.headers["cache-control"] == "no-store"
        body = source.json()
        assert item["run_id"] == body["run_id"]
        assert item["text_hash"] == body["page"]["text_hash"]
        assert item["filename"] == body["filename"]
    deadlocks = search(client, first, "死锁")
    assert {item["page_number"] for item in deadlocks["items"]} == {1, 3}
    with app.state.storage.connect() as db:
        db.execute("UPDATE courses SET owner_id='other' WHERE id=?", (second,))
    assert client.get(f"/api/courses/{second}/search", params={"q": "进程"}).status_code == 404
    assert client.get("/api/courses/missing/search", params={"q": "进程"}).status_code == 404
    assert all(item["document_id"] != foreign for item in search(client, first, "进程")["items"])


def test_literal_symbols_english_case_and_untrusted_text(library):
    client, _ = library
    course = create_course(client)
    text = "Process PROCESS literal 100% a_b <img src=x onerror=alert(1)>"
    document_id = upload(client, course, make_pdf([text])).json()["id"]
    wait_text(client, course, document_id)
    for keyword in ["process", "PROCESS", "%", "_", "<img", "100%"]:
        assert search(client, course, keyword)["total"] == 1
    for keyword in ["unknown", "' OR 1=1--", "a.b", ".*"]:
        assert search(client, course, keyword)["total"] == 0
    assert search(client, course, " process ")["query"] == "process"
    assert "<img" in search(client, course, "<img")["items"][0]["snippet"]


def test_bounded_snippet_is_centered_on_match(library):
    client, _ = library
    course = create_course(client)
    value = "A" * 500 + "needle" + "Z" * 500
    document_id = upload(client, course, make_pdf([value])).json()["id"]
    wait_text(client, course, document_id)
    item = search(client, course, "needle")["items"][0]
    assert len(item["snippet"]) <= 166
    assert item["snippet"].index("needle") == 65
    assert item["leading_ellipsis"] and item["trailing_ellipsis"]


def test_page_pagination_has_no_duplicates_and_empty_query_validation(library):
    client, _ = library
    course = create_course(client)
    document_id = upload(client, course, make_pdf([f"needle page {i}" for i in range(25)])).json()["id"]
    wait_text(client, course, document_id)
    first, second = search(client, course, "needle"), search(client, course, "needle", 20)
    assert first["total"] == second["total"] == 25
    assert len(first["items"]) == 20 and first["has_more"]
    assert len(second["items"]) == 5 and not second["has_more"]
    assert [item["page_number"] for item in first["items"] + second["items"]] == list(range(1, 26))
    assert search(client, course, "needle", 100)["items"] == []
    for keyword in ["", "   ", "a" * 81, "word\x00", "word\u200b"]:
        response = client.get(f"/api/courses/{course}/search", params={"q": keyword})
        assert response.status_code == 422
        assert "关键词" in response.json()["detail"]
    for offset in ["oops", -1, 1_000_001]:
        response = client.get(f"/api/courses/{course}/search", params={"q": "word", "offset": offset})
        assert response.status_code == 422
        assert "搜索" in response.json()["detail"]


def test_coverage_of_unextracted_processing_failed_and_scanned_files(library):
    client, app = library
    course = create_course(client)
    assert search(client, course, "needle")["coverage"]["documents"] == 0
    ids = []
    for i in range(5):
        document_id = upload(client, course, make_pdf([f"needle {i}", None]), f"{i}.pdf").json()["id"]
        wait_text(client, course, document_id)
        ids.append(document_id)
    app.state.worker.stop()
    with app.state.storage.connect() as db:
        for document_id, status in zip(ids, ["NOT_STARTED", "QUEUED", "PROCESSING", "FAILED", "NO_TEXT"]):
            db.execute("DELETE FROM document_pages WHERE document_id=?", (document_id,))
            db.execute(
                """UPDATE documents SET text_status=?,text_processed_pages=0,text_pages=0,
                   text_empty_pages=0,text_failed_pages=0 WHERE id=?""", (status, document_id),
            )
    result = search(client, course, "needle")
    assert result["total"] == 0
    assert result["coverage"] == {
        "documents": 5, "not_started": 1, "processing": 2, "failed": 1,
        "no_text": 1, "empty_pages": 0, "searchable_pages": 0,
    }


def test_new_extraction_and_retry_never_search_old_run(library, monkeypatch):
    client, app = library
    course = create_course(client)
    payload = make_pdf(["oldneedle", "other"])
    document_id = upload(client, course, payload).json()["id"]
    wait_text(client, course, document_id)
    first = search(client, course, "oldneedle")
    assert first["total"] == 1
    app.state.worker.stop()
    assert client.post(f"/api/documents/{document_id}/text-extraction").status_code == 202
    assert search(client, course, "oldneedle")["total"] == 0
    assert search(client, course, "oldneedle")["revision"] != first["revision"]
    # Even a stray old record must not be searchable in a new run.
    old = first["items"][0]
    with app.state.storage.connect() as db:
        db.execute(
            """INSERT INTO document_pages VALUES(?,1,?,'TEXT','oldneedle',?,NULL,?)""",
            (document_id, old["run_id"], old["text_hash"], utc_now()),
        )
        db.execute("UPDATE documents SET text_status='PROCESSING' WHERE id=?", (document_id,))
    assert search(client, course, "oldneedle")["total"] == 0
    with app.state.storage.connect() as db:
        db.execute("UPDATE documents SET text_status='QUEUED' WHERE id=?", (document_id,))

    class Page:
        def extract_text(self):
            return "newneedle"

    class Reader:
        is_encrypted = False
        pages = [Page(), Page()]

    monkeypatch.setattr("app.text_tasks.PdfReader", lambda *args, **kwargs: Reader())
    worker = DocumentWorker(app.state.storage)
    monkeypatch.setattr(worker, "execute", lambda args, *_: extract_document(app.state.storage, args[-2], args[-1]))
    worker.extract(app.state.storage.get_document(document_id))
    assert search(client, course, "oldneedle")["total"] == 0
    assert search(client, course, "newneedle")["total"] == 2
    assert client.get(f"/api/documents/{document_id}/file").content == payload


def test_search_survives_app_restart_without_modifying_existing_text(tmp_path):
    data = tmp_path / "persistent"
    with TestClient(create_app(data)) as client:
        course = create_course(client)
        document_id = upload(client, course, chinese_pdf()).json()["id"]
        wait_text(client, course, document_id)
        saved = search(client, course, "进程")
        original_text = client.get(f"/api/documents/{document_id}/pages/2/text").json()
    with TestClient(create_app(data)) as client:
        assert search(client, course, "进程") == saved
        assert client.get(f"/api/documents/{document_id}/pages/2/text").json() == original_text
