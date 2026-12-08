import hashlib
import io
import json
import os
import sqlite3
import stat
import threading
import time
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.backups import BackupError, Backups, recover_interrupted_restore, write_json
from app.main import create_app
from app.storage import Storage, utc_now
from tests.test_library import create_course, library
from tests.test_overview import populated, overview
from tests.test_exercises import endpoint, submit
from tests.test_review import start, finish, status
from app.retrieval import retrieve


def rows(storage):
    return {table: storage.query(f'SELECT * FROM "{table}" ORDER BY rowid') for table in (
        "courses", "documents", "document_pages", "qa_jobs", "exercise_sets",
        "exercise_attempts", "review_items", "review_sessions", "review_answers", "review_meta",
    )}


def exported(client):
    # An idle worker may be finishing its tiny read iteration; retry only a busy gate.
    for _ in range(50):
        response = client.post("/api/backups")
        if response.status_code != 409:
            break
        time.sleep(0.02)
    assert response.status_code == 201, response.text
    meta = response.json()
    response = client.get(meta["download_url"])
    assert response.status_code == 200
    payload = response.content
    assert hashlib.sha256(payload).hexdigest() == meta["sha256"]
    return meta, payload


def check(client, payload):
    response = client.post("/api/backups/check", files={"file": ("backup.zip", payload, "application/zip")})
    assert response.status_code == 200, response.text
    return response.json()


def restore(client, checked, expected=200):
    for _ in range(50):
        response = client.post(f"/api/backups/checks/{checked['token']}/restore", json={
            "confirmed": True, "generation": checked["generation"],
        })
        if response.status_code != 409:
            break
        time.sleep(0.02)
    assert response.status_code == expected, response.text
    return response.json()


def rich(client, app):
    course, document, exercise, selected, _ = populated(client, app)
    second = start(client, course, selected)
    finish(client, course, second, {})
    start(client, course, selected)
    client.post(endpoint(course, exercise) + "/attempts")
    status(client, course, selected[0], "MASTERED")
    status(client, course, selected[1], "REMOVED")
    sources = retrieve(app.state.storage, course, "进程是什么？")["sources"]
    source = next(s for s in sources if "进程通常是" in s["text"])
    with app.state.storage.connect() as db:
        db.execute(
            """INSERT INTO qa_jobs(id,course_id,question,model,status,sources_json,claims_json,created_at,updated_at)
               VALUES('saved-answer',?,'进程是什么？','qwen2:1.5b','COMPLETE',?,?,?,?)""",
            (course, json.dumps([source], ensure_ascii=False),
             json.dumps([{"source_id": source["source_id"], "text": source["text"], "quote": source["text"]}]),
             utc_now(), utc_now()),
        )
    create_course(client, "第二门空课程")
    return course, document, exercise, selected


@pytest.fixture
def archive(library):
    client, app = library
    ids = rich(client, app)
    meta, payload = exported(client)
    return client, app, ids, meta, payload


def repack(payload, mutate):
    with zipfile.ZipFile(io.BytesIO(payload)) as source:
        content = {name: source.read(name) for name in source.namelist()}
    manifest = json.loads(content["manifest.json"])
    mutate(content, manifest)
    content["manifest.json"] = json.dumps(manifest).encode()
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as target:
        for name, value in content.items():
            target.writestr(name, value)
    return result.getvalue()


def test_full_round_trip_exact_rows_pdfs_sources_overview_and_protection(archive, tmp_path):
    source, app, (course, document, exercise, _), meta, payload = archive
    expected = rows(app.state.storage)
    expected_overview = overview(source, course)
    target_app = create_app(tmp_path / "target")
    target_app.state.qa.generator = lambda *args: pytest.fail("restore must not call a model")
    with TestClient(target_app) as target:
        original_course = create_course(target, "将被替换的课程")
        before = rows(target_app.state.storage)
        checked = check(target, payload)
        assert checked["counts"] == meta["counts"] and rows(target_app.state.storage) == before
        result = restore(target, checked)
        assert rows(target_app.state.storage) == expected
        assert overview(target, course) == expected_overview
        assert target.get(f"/api/courses/{original_course}/overview").status_code == 404
        assert target.get(f"/api/documents/{document}/file?download=true").content == app.state.storage.file_path(document).read_bytes()
        assert target.get(f"/api/documents/{document}/pages/2").content.startswith(b"\x89PNG")
        assert target.get(f"/api/courses/{course}/search?q=进程通常").json()["total"]
        answer = target.get(f"/api/courses/{course}/questions/saved-answer").json()
        assert not answer["stale"] and answer["sources"][0]["page_number"] == 2
        assert target.get(endpoint(course, exercise)).status_code == 200
        protection = target.get(result["protection"]["download_url"]).content
        with zipfile.ZipFile(io.BytesIO(protection)) as packed:
            assert json.loads(packed.read("manifest.json"))["counts"]["courses"] == 1
        # Retry after a lost response confirms the same commit, no second replacement.
        assert restore(target, checked) == result
        assert len(list(target_app.state.backups.folder.glob("*protection*.zip"))) == 1
        assert target.post("/api/courses", json={"name": "旧页面写入"}).status_code == 409
        assert target.post("/api/courses", headers={"X-Library-Generation": "initial"}, json={"name": "旧页面写入"}).status_code == 409
        target.headers["X-Library-Generation"] = result["generation"]
        assert target.post("/api/courses", json={"name": "恢复后正常写入"}).status_code == 201
        final_rows = rows(target_app.state.storage)
    with TestClient(create_app(tmp_path / "target")) as restarted:
        assert rows(restarted.app.state.storage) == final_rows
        assert overview(restarted, course) == expected_overview


def test_export_whitelist_manifest_and_missing_original_fails(archive):
    client, app, (_, document, _, _), meta, payload = archive
    with zipfile.ZipFile(io.BytesIO(payload)) as packed:
        assert set(packed.namelist()) == {"manifest.json", "library.sqlite3", f"uploads/{document}.pdf"}
        manifest = json.loads(packed.read("manifest.json"))
        assert manifest["format_version"] == 1 and manifest["schema_version"] == 6
        assert manifest["counts"] == meta["counts"]
        for name, info in manifest["files"].items():
            assert hashlib.sha256(packed.read(name)).hexdigest() == info["sha256"]
    app.state.storage.file_path(document).unlink()
    response = client.post("/api/backups")
    assert response.status_code in {409, 422}
    assert not list(app.state.backups.folder.glob("*.part"))


def test_cancel_false_confirm_and_check_do_not_change_current_rows(archive):
    client, app, _, _, payload = archive
    before = rows(app.state.storage)
    checked = check(client, payload)
    response = client.post(f"/api/backups/checks/{checked['token']}/restore", json={
        "confirmed": False, "generation": checked["generation"],
    })
    assert response.status_code == 422
    assert client.delete(f"/api/backups/checks/{checked['token']}").status_code == 200
    assert rows(app.state.storage) == before
    assert not list(app.state.backups.folder.glob("*protection*.zip"))
    restore(client, checked, 422)


@pytest.mark.parametrize("kind", [
    "broken", "missing_pdf", "unlisted_pdf", "hash", "database", "counts", "new_format",
    "new_schema", "traversal", "absolute", "drive", "backslash", "extra", "invalid_json",
])
def test_reject_bad_archives_without_changing_library(library, kind):
    client, app = library
    create_course(client)
    _, base = exported(client)
    def mutate(files, manifest):
        if kind == "missing_pdf":
            # A declared member which is absent.
            manifest["files"]["uploads/missing.pdf"] = {"size": 1, "sha256": "0" * 64}
        elif kind == "unlisted_pdf":
            files["uploads/extra.pdf"] = b"%PDF-extra"
        elif kind == "hash":
            manifest["files"]["library.sqlite3"]["sha256"] = "0" * 64
        elif kind == "database":
            files["library.sqlite3"] = b"not a sqlite database"
            manifest["files"]["library.sqlite3"] = {"size": len(files["library.sqlite3"]),
                                                   "sha256": hashlib.sha256(files["library.sqlite3"]).hexdigest()}
        elif kind == "counts":
            manifest["counts"]["courses"] = 999
        elif kind == "new_format":
            manifest["format_version"] = 999
        elif kind == "new_schema":
            manifest["schema_version"] = 999
        elif kind == "invalid_json":
            manifest["files"] = []
        elif kind in {"traversal", "absolute", "drive", "backslash", "extra"}:
            name = {"traversal": "../escaped.pdf", "absolute": "/escaped.pdf", "drive": "C:/escaped.pdf",
                    "backslash": "uploads\\escaped.pdf", "extra": "model.bin"}[kind]
            files[name] = b"unexpected"
    payload = b"broken archive" if kind == "broken" else repack(base, mutate)
    before = rows(app.state.storage)
    response = client.post("/api/backups/check", files={"file": ("test.zip", payload)})
    assert response.status_code == 422, response.text
    assert rows(app.state.storage) == before
    assert not list(app.state.backups.staging.glob("*/validated"))


@pytest.mark.parametrize("kind", ["symlink", "duplicate", "bomb"])
def test_unsafe_zip_entries_rejected(library, kind):
    client, app = library
    _, payload = exported(client)
    buffer = io.BytesIO(payload)
    with zipfile.ZipFile(buffer, "a", zipfile.ZIP_DEFLATED) as packed:
        if kind == "symlink":
            entry = zipfile.ZipInfo("uploads/link.pdf")
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            packed.writestr(entry, "../../outside")
        elif kind == "duplicate":
            with pytest.warns(UserWarning):
                packed.writestr("manifest.json", "{}")
        else:
            packed.writestr("uploads/bomb.pdf", b"x" * 4_000_000)
    assert client.post("/api/backups/check", files={"file": ("bad.zip", buffer.getvalue())}).status_code == 422


@pytest.mark.parametrize("stage", [
    "saved:library.sqlite3", "installed:library.sqlite3", "saved:uploads",
    "installed:uploads", "saved:previews", "installed:previews",
    "saved:generation.txt", "installed:generation.txt", "before_commit",
])
def test_every_replace_failure_rolls_back_original_rows_files_and_generation(library, monkeypatch, stage):
    client, app = library
    create_course(client, "备份中的课程")
    _, payload = exported(client)
    checked = check(client, payload)
    create_course(client, "备份后新增的课程")
    before = rows(app.state.storage)
    generation = app.state.storage.gate.generation
    (app.state.storage.previews / "cache.txt").write_text("old cache")
    def fail(current):
        if current == stage:
            raise OSError("isolated simulated disk failure")
    monkeypatch.setattr(app.state.backups, "checkpoint", fail)
    result = restore(client, checked, 422)
    assert "已回到原资料库" in result["detail"]
    assert rows(app.state.storage) == before
    assert app.state.storage.gate.generation == generation
    assert (app.state.storage.previews / "cache.txt").read_text() == "old cache"
    assert not (app.state.storage.root / ".restore-transaction").exists()
    assert list(app.state.backups.folder.glob("*protection*.zip"))


def test_protection_failure_stops_before_replacement(library, monkeypatch):
    client, app = library
    create_course(client)
    _, payload = exported(client)
    checked = check(client, payload)
    create_course(client, "必须保留")
    before = rows(app.state.storage)
    def fail(*args):
        raise BackupError("保护备份失败（隔离测试）")
    monkeypatch.setattr(app.state.backups, "_export", fail)
    assert "保护备份失败" in restore(client, checked, 422)["detail"]
    assert rows(app.state.storage) == before
    assert not (app.state.storage.root / ".restore-transaction").exists()


def test_gate_blocks_reads_writes_and_restore_waits_for_active_operations(library):
    client, app = library
    create_course(client)
    with app.state.storage.gate.exclusive():
        assert client.get("/api/courses").status_code == 503
        assert client.post("/api/courses", json={"name": "不能写"}).status_code == 503
        assert client.get("/api/backups/status").status_code == 200
    assert app.state.storage.gate.enter()
    try:
        assert client.post("/api/backups").status_code == 409
    finally:
        app.state.storage.gate.leave()
    assert client.get("/api/courses").status_code == 200


def test_pending_jobs_are_not_exported_or_automatically_generated(library):
    client, app = library
    app.state.qa.stop()
    course = create_course(client)
    with app.state.storage.connect() as db:
        db.execute("""INSERT INTO qa_jobs(id,course_id,question,model,status,created_at,updated_at)
                      VALUES('waiting',?,'未完成问题','qwen2:1.5b','QUEUED',?,?)""",
                   (course, utc_now(), utc_now()))
    response = client.post("/api/backups")
    assert response.status_code in {409, 422}
    assert app.state.storage.query("SELECT status FROM qa_jobs")[0]["status"] == "QUEUED"


def test_boot_recovers_partial_uncommitted_replacement(tmp_path):
    storage = Storage(tmp_path / "interrupted")
    storage.initialize()
    before = rows(storage)
    transaction = storage.root / ".restore-transaction"
    old = transaction / "old"
    old.mkdir(parents=True)
    # Simulate process death after moving the original database and installing junk.
    os.replace(storage.database, old / "library.sqlite3")
    storage.database.write_bytes(b"half-restored-new-database")
    recovered = Storage(storage.root)
    recovered.initialize()
    assert rows(recovered) == before
    assert not transaction.exists()


def test_expired_tampered_and_stale_generation_checks_fail(library):
    client, app = library
    create_course(client)
    _, payload = exported(client)
    checked = check(client, payload)
    folder = app.state.backups.staging / checked["token"]
    os.utime(folder / "check.json", (time.time() - 4000,) * 2)
    assert "一小时" in restore(client, checked, 422)["detail"]
    checked = check(client, payload)
    path = app.state.backups.staging / checked["token"] / "validated/library.sqlite3"
    path.write_bytes(b"tampered")
    assert "发生变化" in restore(client, checked, 422)["detail"]
    checked = check(client, payload)
    checked["generation"] = "obsolete"
    assert "资料库已变化" in restore(client, checked, 422)["detail"]


def test_upload_limits_and_invalid_tokens(library):
    client, _ = library
    assert client.post("/api/backups/check", content=b"large", headers={
        "content-length": str(600 * 1024 * 1024),
    }).status_code == 413
    assert client.get("/api/backups/download/evil.zip").status_code == 422
    assert client.post("/api/backups/checks/invalid/restore", json={
        "confirmed": True, "generation": "initial",
    }).status_code == 422


@pytest.mark.parametrize("change", ["trigger", "new_database_version", "unsafe_id", "bad_snapshot", "missing_initialization"])
def test_reject_unsupported_database_content_even_with_updated_hash(library, tmp_path, change):
    client, app = library
    course = create_course(client)
    _, payload = exported(client)
    def mutate(content, manifest):
        path = tmp_path / "modified.sqlite3"
        path.write_bytes(content["library.sqlite3"])
        db = sqlite3.connect(path)
        try:
            if change == "trigger":
                db.execute("CREATE TRIGGER unsafe AFTER INSERT ON courses BEGIN DELETE FROM qa_jobs; END")
            elif change == "new_database_version":
                db.execute("PRAGMA user_version=7")
            elif change == "unsafe_id":
                db.execute("UPDATE courses SET id=?", ('"><script>',))
            elif change == "missing_initialization":
                db.execute("DELETE FROM review_meta")
                manifest["counts"]["review_meta"] = 0
            else:
                db.execute("""INSERT INTO qa_jobs(id,course_id,question,model,status,sources_json,created_at,updated_at)
                              VALUES('bad-snapshot',?,'问题','qwen2:1.5b','COMPLETE',?,?,?)""",
                           (course, json.dumps([{"source_id": '"><script>'}]), utc_now(), utc_now()))
            db.commit()
        finally:
            db.close()
        content["library.sqlite3"] = path.read_bytes()
        manifest["files"]["library.sqlite3"] = {
            "size": len(content["library.sqlite3"]), "sha256": hashlib.sha256(content["library.sqlite3"]).hexdigest(),
        }
    before = rows(app.state.storage)
    response = client.post("/api/backups/check", files={"file": ("altered.zip", repack(payload, mutate))})
    assert response.status_code == 422
    assert rows(app.state.storage) == before


def test_duplicate_service_cannot_use_same_library(library):
    _, app = library
    with pytest.raises(RuntimeError, match="已有服务"):
        with TestClient(create_app(app.state.storage.root)):
            pytest.fail("second service should not start")


def test_worker_cannot_start_task_during_exclusive_window(library):
    _, app = library
    with app.state.storage.gate.exclusive():
        assert not app.state.storage.gate.enter()
        time.sleep(0.6)
        assert app.state.storage.gate.readers == 0
    assert app.state.storage.gate.enter()
    app.state.storage.gate.leave()
