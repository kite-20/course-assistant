import json
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.storage import utc_now
from tests.test_library import create_course, library
from tests.test_exercises import generate, sample, submit, originals, endpoint
from tests.test_review import items, start, finish, status


def overview(client, course):
    response = client.get(f"/api/courses/{course}/overview")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def populated(client, app):
    course = create_course(client)
    document = sample(client, course)
    exercise = generate(client, course, document, 3)
    submit(client, course, exercise, {})
    selected = items(client, course)
    session = start(client, course, selected)
    finish(client, course, session, {})
    return course, document, exercise, selected, session


def test_empty_course_zero_counts_and_no_private_data(library):
    client, _ = library
    course = create_course(client)
    result = overview(client, course)
    assert result["course_id"] == course and result["documents"]["total"] == 0
    assert set(result["practice"].values()) == {0}
    assert set(result["review"].values()) == {0}
    assert not result["drafts"] and not any(result["recent"].values())
    assert sum(result["documents"]["extraction_states"].values()) == 0
    assert client.get("/api/courses/missing/overview").status_code == 404


def test_attempt_counts_idempotent_submits_drafts_and_removal_do_not_erase_history(library):
    client, app = library
    course, document, exercise, selected, session = populated(client, app)
    submit(client, course, exercise, {})
    finish(client, course, session, {})
    second = client.post(endpoint(course, exercise) + "/attempts").json()
    submit(client, course, second, {})
    client.post(endpoint(course, exercise) + "/attempts")
    again = start(client, course, selected)
    finish(client, course, again, {})
    draft = start(client, course, selected)
    before = overview(client, course)
    assert before["practice"] == {
        "exercise_submitted": 2, "review_submitted": 2, "exercise_drafts": 1, "review_drafts": 1,
    }
    assert {r["kind"] for r in before["drafts"]} == {"exercise", "review"}
    status(client, course, selected[0], "REMOVED")
    after = overview(client, course)
    assert after["practice"] == before["practice"] and after["review"]["active"] == 2
    assert after["review"]["removed"] == 1
    assert after["documents"]["total"] == after["documents"]["cloze_eligible"] == 1
    assert draft["id"] in {r["id"] for r in after["drafts"]}


def test_source_changes_overlap_manual_states_and_exclude_removed(library):
    client, app = library
    course, document, exercise, selected, _ = populated(client, app)
    status(client, course, selected[0], "MASTERED")
    status(client, course, selected[1], "REMOVED")
    result = overview(client, course)
    assert result["review"] == {"pending": 1, "mastered": 1, "removed": 1, "stale": 0, "active": 2, "available": 2}
    app.state.worker.stop()
    app.state.storage.queue_extraction(document)
    result = overview(client, course)
    assert result["review"] == {"pending": 1, "mastered": 1, "removed": 1, "stale": 2, "active": 2, "available": 0}
    assert result["practice"]["exercise_submitted"] == result["practice"]["review_submitted"] == 1
    assert result["documents"]["unavailable"] == 1


def test_document_availability_current_pages_partial_failures_and_missing_original(library):
    client, app = library
    course = create_course(client)
    app.state.worker.stop()
    storage = app.state.storage
    cases = [
        ("good", "READY", "COMPLETE", "current", True, 0, 0, True, True),
        ("mixed", "READY", "PARTIAL", "current", True, 1, 0, True, True),
        ("part-fail", "READY", "PARTIAL", "current", True, 0, 1, True, False),
        ("scan", "READY", "NO_TEXT", None, True, 1, 0, False, False),
        ("old", "READY", "NOT_STARTED", None, True, 0, 0, False, False),
        ("working", "READY", "PROCESSING", "current", True, 0, 0, False, False),
        ("bad-text", "READY", "FAILED", "current", True, 0, 1, False, False),
        ("bad-pdf", "FAILED", "NOT_STARTED", None, True, 0, 0, False, False),
        ("checking", "QUEUED", "NOT_STARTED", None, True, 0, 0, False, False),
        ("missing", "READY", "COMPLETE", "current", False, 0, 0, False, False),
        ("old-pages", "READY", "COMPLETE", "obsolete", True, 0, 0, False, False),
    ]
    now = utc_now()
    with storage.connect() as db:
        for name, state, text, page_run, present, empty, failed, qa, cloze in cases:
            db.execute(
                """INSERT INTO documents(id,course_id,name,size_bytes,sha256,status,page_count,
                   created_at,updated_at,text_status,text_run_id,text_pages,text_empty_pages,text_failed_pages)
                   VALUES(?,?,?,1,?,?,1,?,?,?,'current',1,?,?)""",
                (name, course, name + ".pdf", name, state, now, now, text, empty, failed),
            )
            if page_run:
                db.execute("INSERT INTO document_pages VALUES(?,1,?,'TEXT','原文定义句。','hash',NULL,?)",
                           (name, page_run, now))
            if present:
                storage.file_path(name).write_bytes(b"isolated-test-file")
    result = overview(client, course)["documents"]
    assert result["total"] == len(cases)
    assert sum(result["extraction_states"].values()) == len(cases)
    assert result["qa_searchable"] == 3 and result["cloze_eligible"] == 2
    assert result["unavailable"] == 8 and result["limited"] == 2
    for case in cases:
        doc = next(d for d in result["items"] if d["id"] == case[0])
        assert (doc["qa_searchable"], doc["cloze_eligible"]) == case[-2:]
        if not doc["cloze_eligible"]:
            assert doc["reason"]


def test_recent_records_are_bounded_and_older_draft_is_available_separately(library):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    first = generate(client, course, document, 1)
    for _ in range(7):
        generated = generate(client, course, document, 1)
        submit(client, course, generated, {})
    with app.state.storage.connect() as db:
        for n in range(9):
            db.execute(
                """INSERT INTO qa_jobs(id,course_id,question,model,status,created_at,updated_at)
                   VALUES(?,?,?,'qwen2:1.5b','INSUFFICIENT',?,?)""",
                (f"qa-{n}", course, f"问题{n}", f"2026-01-{n+1:02}T00:00:00+00:00", utc_now()),
            )
    result = overview(client, course)
    assert result["practice"]["exercise_submitted"] == 7 and result["practice"]["exercise_drafts"] == 1
    assert len(result["recent"]["exercises"]) == len(result["recent"]["questions"]) == 5
    assert result["recent"]["questions"][0]["id"] == "qa-8"
    assert result["drafts"][0]["id"] == first["attempt"]["id"]
    assert first["attempt"]["id"] not in {r["id"] for r in result["recent"]["exercises"]}
    with app.state.storage.connect() as db:
        db.execute("UPDATE qa_jobs SET created_at=? WHERE course_id=?", (utc_now(), course))
    tied = overview(client, course)["recent"]["questions"]
    assert [r["id"] for r in tied] == [r["id"] for r in app.state.qa.list(course)[:5]]
    encoded = json.dumps(result, ensure_ascii=False)
    assert "标准答案" not in encoded and "answers" not in encoded and "questions_json" not in encoded


def test_course_and_owner_isolation(library):
    client, app = library
    course, *_ = populated(client, app)
    other = create_course(client, "隔离课程")
    result = overview(client, other)
    assert not result["documents"]["total"] and not result["drafts"]
    assert not any(result["practice"].values()) and not any(result["recent"].values())
    with app.state.storage.connect() as db:
        db.execute("UPDATE courses SET owner_id='other' WHERE id=?", (course,))
    assert client.get(f"/api/courses/{course}/overview").status_code == 404


def test_read_only_overview_never_calls_model_and_reports_database_failure(library, monkeypatch):
    client, app = library
    course, *_ = populated(client, app)
    def forbidden(*args):
        raise AssertionError("Overview must not call inference")
    monkeypatch.setattr(app.state.qa, "generator", forbidden)
    tables = ("courses", "documents", "document_pages", "qa_jobs", "exercise_sets", "exercise_attempts",
              "review_items", "review_sessions", "review_answers", "review_meta")
    previous = {t: app.state.storage.query(f"SELECT * FROM {t}") for t in tables}
    overview(client, course)
    overview(client, course)
    assert {t: app.state.storage.query(f"SELECT * FROM {t}") for t in tables} == previous
    from app import main
    def busy(*args):
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(main, "course_overview", busy)
    response = client.get(f"/api/courses/{course}/overview")
    assert response.status_code == 503 and "已有记录仍保留" in response.json()["detail"]


def test_restart_preserves_overview_and_all_rows(tmp_path):
    root = tmp_path / "data"
    with TestClient(create_app(root)) as client:
        course, _, exercise, selected, _ = populated(client, client.app)
        status(client, course, selected[0], "MASTERED")
        draft = client.post(endpoint(course, exercise) + "/attempts").json()
        client.put(endpoint(course, draft, True), json={"answers": {draft["questions"][0]["id"]: "草稿"}})
        expected = overview(client, course)
    with TestClient(create_app(root)) as client:
        assert overview(client, course) == expected
        assert client.app.state.storage.query("PRAGMA user_version")[0]["user_version"] == 6
