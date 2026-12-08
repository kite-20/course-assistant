import io
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.main import create_app


def pdf_bytes(pages=2, encrypted=False):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    if encrypted:
        writer.encrypt("test-password")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.fixture
def library(tmp_path):
    app = create_app(tmp_path / "data")
    with TestClient(app) as client:
        yield client, app


def create_course(client, name="操作系统"):
    response = client.post("/api/courses", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def wait_document(client, course_id, document_id):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        documents = client.get(f"/api/courses/{course_id}/documents").json()["items"]
        document = next(item for item in documents if item["id"] == document_id)
        if document["status"] in {"READY", "FAILED"}:
            return document
        time.sleep(0.05)
    pytest.fail("PDF inspection did not finish")


def upload(client, course_id, payload=None, name="课程讲义.pdf", mime="application/pdf"):
    return client.post(
        f"/api/courses/{course_id}/documents",
        files={"file": (name, pdf_bytes() if payload is None else payload, mime)},
    )


def test_course_validation_and_duplicate(library):
    client, _ = library
    create_course(client, " 操作系统 ")
    assert client.get("/api/courses").json()["items"][0]["name"] == "操作系统"
    assert client.post("/api/courses", json={"name": "操作系统"}).status_code == 409
    for name in ["", "   ", "a" * 61, "\x00"]:
        assert client.post("/api/courses", json={"name": name}).status_code == 422


def test_upload_ready_preview_and_download(library):
    client, _ = library
    course_id = create_course(client)
    payload = pdf_bytes()
    response = upload(client, course_id, payload)
    assert response.status_code == 202, response.text
    document_id = response.json()["id"]
    document = wait_document(client, course_id, document_id)
    assert document["status"] == "READY"
    assert document["page_count"] == 2
    original = client.get(f"/api/documents/{document_id}/file?download=true")
    assert original.content == payload
    assert "attachment" in original.headers["content-disposition"]
    preview = client.get(f"/api/documents/{document_id}/pages/1")
    assert preview.status_code == 200
    assert preview.content.startswith(b"\x89PNG")
    assert client.get(f"/api/documents/{document_id}/pages/3").status_code == 404
    assert client.get(f"/api/documents/{document_id}/pages/0").status_code == 404
    course = client.get("/api/courses").json()["items"][0]
    assert (course["document_count"], course["ready_count"], course["page_count"]) == (1, 1, 2)


@pytest.mark.parametrize(
    "name,payload,mime,status",
    [
        ("notes.txt", b"hello", "text/plain", 415),
        ("fake.pdf", b"not a pdf", "application/pdf", 422),
        ("empty.pdf", b"", "application/pdf", 422),
        ("bad.pdf", b"%PDF-1.4", "text/plain", 415),
        ("a" * 181 + ".pdf", b"%PDF-1.4", "application/pdf", 422),
    ],
)
def test_rejected_upload_has_clear_reason_and_no_temporary_file(library, name, payload, mime, status):
    client, app = library
    course_id = create_course(client)
    response = upload(client, course_id, payload, name, mime)
    assert response.status_code == status
    assert response.json()["detail"]
    assert not list(app.state.storage.uploads.iterdir())
    assert client.get(f"/api/courses/{course_id}/documents").json()["items"] == []


def test_size_limit(library, monkeypatch):
    client, app = library
    course_id = create_course(client)
    monkeypatch.setattr("app.main.MAX_UPLOAD_BYTES", 128)
    response = upload(client, course_id, b"%PDF-1.7\n" + b"x" * 150)
    assert response.status_code == 413
    assert not list(app.state.storage.uploads.iterdir())


def test_malformed_and_encrypted_status_survive_retry(library):
    client, _ = library
    course_id = create_course(client)
    for payload in [b"%PDF-1.7\ncorrupted", pdf_bytes(encrypted=True)]:
        response = upload(client, course_id, payload)
        assert response.status_code == 202
        document_id = response.json()["id"]
        document = wait_document(client, course_id, document_id)
        assert document["status"] == "FAILED"
        assert document["error"]
        assert client.get(f"/api/documents/{document_id}/file").status_code == 409
        assert client.post(f"/api/documents/{document_id}/retry").status_code == 202
        assert wait_document(client, course_id, document_id)["status"] == "FAILED"


def test_duplicate_same_course_and_isolation(library):
    client, _ = library
    first = create_course(client, "操作系统")
    second = create_course(client, "数据库")
    payload = pdf_bytes()
    assert upload(client, first, payload).status_code == 202
    assert upload(client, first, payload, "改名.pdf").status_code == 409
    assert client.get(f"/api/courses/{second}/documents").json()["items"] == []
    assert upload(client, second, payload).status_code == 202


def test_stored_filename_uses_id_and_returns_original_name(library):
    client, app = library
    course_id = create_course(client)
    response = upload(client, course_id, name="../../课程.pdf")
    assert response.status_code == 202
    assert response.json()["name"] == "课程.pdf"
    assert (app.state.storage.uploads / f"{response.json()['id']}.pdf").is_file()


def test_restart_persists_files_and_recovers_interrupted_inspection(tmp_path):
    data = tmp_path / "persistent"
    first_app = create_app(data)
    payload = pdf_bytes()
    with TestClient(first_app) as client:
        course_id = create_course(client)
        document_id = upload(client, course_id, payload).json()["id"]
        assert wait_document(client, course_id, document_id)["status"] == "READY"
    with sqlite3.connect(data / "library.sqlite3") as db:
        db.execute("UPDATE documents SET status='PROCESSING',page_count=NULL")
    with TestClient(create_app(data)) as client:
        assert client.get("/api/courses").json()["items"][0]["id"] == course_id
        assert wait_document(client, course_id, document_id)["status"] == "READY"
        assert client.get(f"/api/documents/{document_id}/file").content == payload


def test_missing_file_is_clear_and_foreign_documents_are_hidden(library):
    client, app = library
    course_id = create_course(client)
    document_id = upload(client, course_id).json()["id"]
    wait_document(client, course_id, document_id)
    app.state.storage.file_path(document_id).unlink()
    response = client.get(f"/api/documents/{document_id}/file")
    assert response.status_code == 410
    assert "重新上传" in response.json()["detail"]
    restored = upload(client, course_id)
    assert restored.status_code == 202
    assert restored.json()["id"] == document_id
    assert wait_document(client, course_id, document_id)["status"] == "READY"
    assert client.get(f"/api/documents/{document_id}/file").status_code == 200
    with app.state.storage.connect() as db:
        db.execute("UPDATE courses SET owner_id='someone-else' WHERE id=?", (course_id,))
    assert client.get("/api/courses").json()["items"] == []
    assert client.get(f"/api/courses/{course_id}/documents").status_code == 404
    assert client.get(f"/api/documents/{document_id}/file").status_code == 404


def test_local_origin_boundary_and_unknown_ids(library):
    client, _ = library
    assert client.get("/api/health").json()["local_only"] is True
    assert client.post("/api/courses", json={"name": "x"}, headers={"Origin": "https://other.example"}).status_code == 403
    assert client.get("/api/courses", headers={"Host": "other.example"}).status_code == 403
    assert upload(client, "unknown").status_code == 404
    assert client.get("/api/documents/unknown/file").status_code == 404
    assert "Content-Security-Policy" in client.get("/").headers
