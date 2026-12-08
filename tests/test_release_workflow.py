import hashlib
import json
import zipfile

import httpx
import pytest

from tools import import_documents as importer
from tools import package_github as release
from app.rag.embedding import configure_cpu_threads


def test_import_preflight_rejects_changed_pdf_before_network(tmp_path, monkeypatch):
    (tmp_path / "lesson.pdf").write_bytes(b"%PDF-source")
    manifest = tmp_path / "import.json"
    manifest.write_text(json.dumps({
        "course_name": "lesson",
        "documents": [{"path": "lesson.pdf", "sha256": "0" * 64}],
    }))
    monkeypatch.setattr(importer.httpx, "Client", lambda **kw: pytest.fail("Unexpected network"))
    with pytest.raises(ValueError, match="hash changed"):
        importer.import_documents(manifest, "http://localhost")


@pytest.mark.parametrize("generation,matching,accepted", [
    ("g1", True, True), ("g2", True, False), ("g1", False, False),
])
def test_import_conflict_requires_same_generation_and_hash(
    tmp_path, monkeypatch, generation, matching, accepted,
):
    payload = b"%PDF-source"
    digest = hashlib.sha256(payload).hexdigest()
    (tmp_path / "lesson.pdf").write_bytes(payload)
    manifest = tmp_path / "import.json"
    manifest.write_text(json.dumps({
        "course_name": "lesson", "documents": [{"path": "lesson.pdf"}],
    }))
    document = {
        "sha256": digest if matching else "other", "status": "READY",
        "text_status": "COMPLETE", "text_failed_pages": 0, "name": "lesson.pdf",
    }

    def handle(request):
        if request.url.path == "/api/backups/status":
            return httpx.Response(200, json={"generation": "g1"})
        if request.url.path == "/api/courses":
            return httpx.Response(200, json={"items": [{"id": "c1", "name": "lesson"}]})
        assert request.url.path == "/api/courses/c1/documents"
        if request.method == "POST":
            assert request.headers["X-Library-Generation"] == "g1"
            return httpx.Response(409, headers={"X-Library-Generation": generation}, json={})
        return httpx.Response(200, json={"items": [document]})

    client_type = httpx.Client
    monkeypatch.setattr(importer.httpx, "Client", lambda **kw:
                        client_type(**kw, transport=httpx.MockTransport(handle)))
    if accepted:
        assert importer.import_documents(manifest, "http://localhost", skip_index=True)["documents"] == 1
    else:
        with pytest.raises(httpx.HTTPStatusError):
            importer.import_documents(manifest, "http://localhost", skip_index=True)


def test_public_package_excludes_private_files_and_verifies_archive(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "README.md").write_text("Public project")
    for relative in (".env", "data/private.txt", "course_materials/local/lesson.pdf",
                     "work/debug.txt", ".venv/secret.txt"):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("PRIVATE")
    monkeypatch.setattr(release, "ROOT", source)
    monkeypatch.setattr(release, "ROOT_FILES", {"README.md"})
    monkeypatch.setattr(release, "DOC_FILES", set())
    monkeypatch.setattr(release, "PUBLIC_REPORTS", set())
    (source / "tools").mkdir()
    (source / "tools/browser_check_release.cjs").write_text("// public")
    target = tmp_path / "public"
    release.package(target)
    with zipfile.ZipFile(target.with_suffix(".zip")) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == [
            "course-assistant/README.md", "course-assistant/tools/browser_check_release.cjs",
        ]
    with pytest.raises(ValueError, match="existing releases"):
        release.package(target)


def test_public_package_rejects_private_path_before_creating_output(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    private = source / "README.md"
    private.write_text("C:" + "/Users/" + "private_name/Documents/data")
    monkeypatch.setattr(release, "ROOT", source)
    with pytest.raises(ValueError, match="Private absolute path"):
        release.verify_public_files([private])


@pytest.mark.parametrize("value", ["0", "33", "invalid"])
def test_inference_thread_budget_rejects_invalid_config(monkeypatch, value):
    monkeypatch.setenv("RAG_CPU_THREADS", value)
    with pytest.raises(ValueError):
        configure_cpu_threads()
