import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.review import source_key
from app.storage import Storage
from tests.test_library import create_course, library
from tests.test_exercises import generate, sample, originals, submit, endpoint


def items(client, course, **params):
    response = client.get(f"/api/courses/{course}/review-items", params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def add(client, course, exercise, question):
    response = client.post(f"/api/courses/{course}/review-items", json={
        "exercise_id": exercise["id"], "question_id": question["id"],
    })
    assert response.status_code == 201, response.text
    return response.json()


def detail(client, course, item):
    response = client.get(f"/api/courses/{course}/review-items/{item['id']}")
    assert response.status_code == 200, response.text
    return response.json()


def status(client, course, item, value):
    response = client.patch(f"/api/courses/{course}/review-items/{item['id']}", json={"status": value})
    assert response.status_code == 200, response.text
    return response.json()


def start(client, course, selected, token=None):
    response = client.post(f"/api/courses/{course}/review-sessions", json={
        "item_ids": [i["id"] for i in selected], "request_id": token or uuid.uuid4().hex,
    })
    assert response.status_code == 201, response.text
    return response.json()


def session_path(course, session):
    return f"/api/courses/{course}/review-sessions/{session['id']}"


def finish(client, course, session, answers):
    response = client.post(session_path(course, session) + "/submit", json={"answers": answers})
    assert response.status_code == 200, response.text
    return response.json()


def setup(client, app, count=4):
    course = create_course(client)
    document = sample(client, course)
    exercise = generate(client, course, document, count)
    return course, document, exercise, originals(app, exercise)


def test_auto_add_reasons_manual_matched_history_and_idempotent_submit(library):
    client, app = library
    course, document, exercise, questions = setup(client, app)
    answers = {questions[0]["id"]: questions[0]["answer"], questions[1]["id"]: "不同文字"}
    submitted = submit(client, course, exercise, answers)
    initial = items(client, course)
    assert len(initial) == 3
    assert {i["reason"] for i in initial} == {"DIFFERENT", "BLANK"}
    assert all(i["last_answered_at"] and i["document_id"] == document for i in initial)
    assert all("answer" not in i and "original" not in i for i in initial)
    manual = add(client, course, exercise, questions[0])
    assert manual["reason"] == "MANUAL" and manual["history"][0]["outcome"] == "MATCH"
    assert len(items(client, course)) == 4
    assert add(client, course, exercise, questions[0]) == manual
    submit(client, course, exercise, answers)
    assert len(detail(client, course, manual)["history"]) == 1
    assert client.get(endpoint(course, exercise)).json() == submitted
    assert client.get(f"/api/courses/{course}/review-items").headers["cache-control"] == "no-store"


def test_repeat_attempts_regenerated_same_source_dedup_but_other_file_separate(library):
    client, app = library
    course, document, exercise, questions = setup(client, app, 1)
    submit(client, course, exercise, {})
    item = items(client, course)[0]
    second = client.post(endpoint(course, exercise) + "/attempts").json()
    submit(client, course, second, {})
    regenerated = generate(client, course, document, 1)
    assert regenerated["questions"][0]["id"] != questions[0]["id"]
    submit(client, course, regenerated, {})
    assert len(items(client, course)) == 1 and len(detail(client, course, item)["history"]) == 3
    from tests.test_search import chinese_pdf
    from tests.test_library import upload
    from tests.test_text_extraction import wait_text
    other_doc = upload(client, course, chinese_pdf("other-file"), "另一本.pdf").json()["id"]
    wait_text(client, course, other_doc)
    other_set = generate(client, course, other_doc, 1)
    submit(client, course, other_set, {})
    assert len(items(client, course)) == 2
    assert len(items(client, course, document_id=document)) == 1
    assert len(items(client, course, document_id=other_doc)) == 1
    assert detail(client, course, item)["question"]["answer"] == originals(app, other_set)[0]["answer"]


def test_manual_states_remove_readd_and_matching_does_not_imply_mastery(library):
    client, app = library
    course, _, exercise, questions = setup(client, app, 1)
    submit(client, course, exercise, {})
    item = items(client, course)[0]
    first = start(client, course, [item])
    finish(client, course, first, {item["id"]: questions[0]["answer"]})
    assert detail(client, course, item)["status"] == "PENDING"
    status(client, course, item, "MASTERED")
    assert len(items(client, course, status="MASTERED")) == 1
    again = client.post(endpoint(course, exercise) + "/attempts").json()
    submit(client, course, again, {})
    assert detail(client, course, item)["status"] == "MASTERED"
    status(client, course, item, "REMOVED")
    assert not items(client, course)
    assert len(items(client, course, status="REMOVED")) == 1
    once_more = client.post(endpoint(course, exercise) + "/attempts").json()
    submit(client, course, once_more, {})
    assert not items(client, course), "Automatic events must not undo an explicit removal"
    before = detail(client, course, item)["history"]
    restored = add(client, course, exercise, questions[0])
    assert restored["id"] == item["id"] and restored["status"] == "PENDING"
    assert restored["history"] == before
    status(client, course, item, "MASTERED")
    status(client, course, item, "PENDING")
    assert len(items(client, course, status="PENDING")) == 1
    assert len(client.get(endpoint(course, exercise)).json()["attempts"]) == 3


def test_review_draft_hides_answers_matches_whitespace_and_keeps_all_attempts(library):
    client, app = library
    course, _, exercise, questions = setup(client, app)
    submit(client, course, exercise, {})
    selected = items(client, course)
    token = uuid.uuid4().hex
    session = start(client, course, selected, token)
    assert session == start(client, course, selected, token)
    assert len(client.get(f"/api/courses/{course}/review-sessions").json()["items"]) == 1
    assert all(set(q) == {"id", "before", "after"} for q in session["questions"])
    assert not session["results"] and session["status"] == "DRAFT"
    standards = {i["id"]: detail(client, course, i)["question"]["answer"] for i in selected}
    ids = [q["id"] for q in session["questions"]]
    answers = {ids[0]: standards[ids[0]], ids[1]: "不同文字", ids[2]: " \t ",
               ids[3]: " ".join(standards[ids[3]])}
    draft = client.put(session_path(course, session), json={"answers": answers}).json()
    assert draft["answers"] == answers and "answer" not in draft["questions"][0]
    finished = finish(client, course, session, answers)
    assert [r["outcome"] for r in finished["results"]] == ["MATCH", "DIFFERENT", "BLANK", "MATCH"]
    assert finish(client, course, session, answers) == finished
    assert client.put(session_path(course, session), json={"answers": {}}).status_code == 409
    assert client.post(session_path(course, session) + "/submit", json={"answers": {}}).status_code == 409
    for q in finished["questions"]:
        source = client.get(f"/api/documents/{q['document_id']}/pages/{q['page_number']}/text").json()
        assert source["page"]["text"][q["offset"]:q["offset"] + len(q["original"])] == q["original"]
        assert q["before"] + q["answer"] + q["after"] == q["original"]
        history = detail(client, course, {"id": q["id"]})["history"]
        assert len(history) == 2 and history[0]["kind"] == "REVIEW"
    new_session = start(client, course, selected)
    assert new_session["id"] != session["id"]
    assert all("answer" not in q for q in new_session["questions"])
    assert client.get(session_path(course, session)).json() == finished


def test_source_changes_block_new_and_inflight_reviews_preserve_history(library):
    client, app = library
    course, document, exercise, _ = setup(client, app, 2)
    submit(client, course, exercise, {})
    selected = items(client, course)
    session = start(client, course, selected)
    saved = client.put(session_path(course, session), json={"answers": {selected[0]["id"]: "草稿"}}).json()
    old_detail = detail(client, course, selected[0])
    app.state.worker.stop()
    client.post(f"/api/documents/{document}/text-extraction")
    assert all(i["stale"] for i in items(client, course))
    response = client.post(f"/api/courses/{course}/review-sessions", json={
        "item_ids": [i["id"] for i in selected], "request_id": uuid.uuid4().hex,
    })
    assert response.status_code == 409 and "来源已变化" in response.json()["detail"]
    response = client.post(session_path(course, session) + "/submit", json={"answers": saved["answers"]})
    assert response.status_code == 409 and "来源已变化" in response.json()["detail"]
    blocked = client.get(session_path(course, session)).json()
    assert blocked["status"] == "DRAFT" and blocked["answers"] == saved["answers"] and blocked["stale"]
    current = detail(client, course, selected[0])
    assert current["question"] == old_detail["question"] and current["history"] == old_detail["history"]


def test_completed_results_remain_readable_after_source_changes(library):
    client, app = library
    course, document, exercise, _ = setup(client, app, 1)
    submit(client, course, exercise, {})
    selected = items(client, course)
    session = start(client, course, selected)
    completed = finish(client, course, session, {})
    app.state.worker.stop()
    app.state.storage.queue_extraction(document)
    historical = client.get(session_path(course, session)).json()
    assert historical["stale"] and historical["questions"] == completed["questions"]
    assert historical["answers"] == completed["answers"] and historical["results"] == completed["results"]
    # A lost submission response can still be acknowledged after sources changed.
    assert finish(client, course, session, {}) == historical


def test_course_ownership_and_foreign_question_session_isolation(library):
    client, app = library
    course, _, exercise, questions = setup(client, app, 1)
    other = create_course(client, "其他课程")
    submit(client, course, exercise, {})
    item = items(client, course)[0]
    session = start(client, course, [item])
    assert items(client, other) == []
    assert client.get(f"/api/courses/{other}/review-sessions").json()["items"] == []
    for method, path, payload in [
        ("GET", f"/review-items/{item['id']}", None),
        ("PATCH", f"/review-items/{item['id']}", {"status": "MASTERED"}),
        ("POST", "/review-items", {"exercise_id": exercise["id"], "question_id": questions[0]["id"]}),
        ("POST", "/review-sessions", {"item_ids": [item["id"]], "request_id": uuid.uuid4().hex}),
        ("GET", f"/review-sessions/{session['id']}", None),
        ("PUT", f"/review-sessions/{session['id']}", {"answers": {}}),
        ("POST", f"/review-sessions/{session['id']}/submit", {"answers": {}}),
    ]:
        assert client.request(method, f"/api/courses/{other}" + path, json=payload).status_code == 404
    with app.state.storage.connect() as db:
        db.execute("UPDATE courses SET owner_id='foreign' WHERE id=?", (course,))
    assert client.get(f"/api/courses/{course}/review-items").status_code == 404
    assert client.get(session_path(course, session)).status_code == 404


def test_validation_removed_questions_and_atomic_rejection(library):
    client, app = library
    course, _, exercise, questions = setup(client, app, 2)
    assert client.post(f"/api/courses/{course}/review-items", json={
        "exercise_id": exercise["id"], "question_id": questions[0]["id"],
    }).status_code == 409
    submit(client, course, exercise, {})
    selected = items(client, course)
    for selection in ([], [selected[0]["id"]] * 2, ["missing"], [i["id"] for i in selected] + ["missing"]):
        response = client.post(f"/api/courses/{course}/review-sessions", json={
            "item_ids": selection, "request_id": uuid.uuid4().hex,
        })
        assert response.status_code in {404, 409, 422}
    assert not client.get(f"/api/courses/{course}/review-sessions").json()["items"]
    status(client, course, selected[0], "REMOVED")
    response = client.post(f"/api/courses/{course}/review-sessions", json={
        "item_ids": [selected[0]["id"]], "request_id": uuid.uuid4().hex,
    })
    assert response.status_code == 409
    session = start(client, course, [selected[1]])
    for answers in ({"foreign-question": "值"}, {selected[1]["id"]: "x" * 201}):
        assert client.put(session_path(course, session), json={"answers": answers}).status_code == 409
    assert client.put(session_path(course, session), json={"answers": {selected[1]["id"]: 5}}).status_code == 422
    assert client.get(f"/api/courses/{course}/review-items", params={"status": "nonsense"}).status_code == 409
    assert client.patch(f"/api/courses/{course}/review-items/{selected[1]['id']}", json={"status": "nonsense"}).status_code == 422


def test_answer_observation_and_submission_roll_back_together(library, monkeypatch):
    client, app = library
    course, _, exercise, _ = setup(client, app, 1)
    from app import review
    real = review.add_item
    def fail(*args):
        real(*args)
        raise RuntimeError("simulated write failure")
    monkeypatch.setattr(review, "add_item", fail)
    with pytest.raises(RuntimeError, match="simulated write failure"):
        client.post(endpoint(course, exercise, True) + "/submit", json={"answers": {}})
    assert not items(client, course)
    assert not app.state.storage.query("SELECT * FROM review_answers")
    assert client.get(endpoint(course, exercise)).json()["attempt"]["status"] == "DRAFT"
    monkeypatch.setattr(review, "add_item", real)
    submit(client, course, exercise, {})
    assert len(items(client, course)) == 1


def test_v5_backfill_once_preserves_existing_records_and_restart(tmp_path):
    root = tmp_path / "data"
    with TestClient(create_app(root)) as client:
        course, document, exercise, questions = setup(client, client.app, 2)
        submitted = submit(client, course, exercise, {questions[0]["id"]: questions[0]["answer"]})
        storage = client.app.state.storage
        with storage.connect() as db:
            db.execute("DELETE FROM review_answers")
            db.execute("DELETE FROM review_items")
            db.execute("DELETE FROM review_meta")
            db.execute("PRAGMA user_version=5")
        old = {t: storage.query(f"SELECT * FROM {t}") for t in
               ("courses", "documents", "document_pages", "qa_jobs", "exercise_sets", "exercise_attempts")}
    with TestClient(create_app(root)) as client:
        selected = items(client, course)
        assert len(selected) == 1 and selected[0]["reason"] == "BLANK"
        manual = add(client, course, exercise, questions[0])
        assert len(manual["history"]) == 1 and manual["history"][0]["outcome"] == "MATCH"
        session = start(client, course, selected)
        completed = finish(client, course, session, {})
        draft = start(client, course, [manual])
        draft = client.put(session_path(course, draft), json={"answers": {manual["id"]: "草稿"}}).json()
        status(client, course, manual, "MASTERED")
        expected = items(client, course, status="ALL")
        history = detail(client, course, selected[0])
        for table, rows in old.items():
            assert client.app.state.storage.query(f"SELECT * FROM {table}") == rows
    with TestClient(create_app(root)) as client:
        assert items(client, course, status="ALL") == expected
        assert detail(client, course, selected[0]) == history
        assert client.get(session_path(course, completed)).json() == completed
        assert client.get(session_path(course, draft)).json() == draft
        assert client.get(endpoint(course, exercise)).json() == submitted
        assert len(client.app.state.storage.query("SELECT * FROM review_answers")) == 3
        assert client.app.state.storage.query("PRAGMA user_version")[0]["user_version"] == 6
