import hashlib
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app.exercises import candidate_questions, normalize_answer
from app.main import create_app
from app.storage import Storage, utc_now
from tests.test_library import create_course, library, upload
from tests.test_search import chinese_pdf
from tests.test_text_extraction import wait_text


def generate(client, course, document, count=20, token=None):
    response = client.post(f"/api/courses/{course}/exercises", json={
        "document_id": document, "count": count, "request_id": token or uuid.uuid4().hex,
    })
    assert response.status_code == 201, response.text
    return response.json()


def sample(client, course):
    document = upload(client, course, chinese_pdf()).json()["id"]
    wait_text(client, course, document)
    return document


def endpoint(course, exercise, attempt=False):
    path = f"/api/courses/{course}/exercises/{exercise['id']}"
    return path + (f"/attempts/{exercise['attempt']['id']}" if attempt else "")


def originals(app, exercise):
    with app.state.storage.connect() as db:
        return json.loads(db.execute(
            "SELECT questions_json FROM exercise_sets WHERE id=?", (exercise["id"],),
        ).fetchone()[0])


def submit(client, course, exercise, answers):
    response = client.post(endpoint(course, exercise, True) + "/submit", json={"answers": answers})
    assert response.status_code == 200, response.text
    return response.json()


def page(text, number=1):
    return {"document_id": "doc", "filename": "讲义.pdf", "page_number": number, "run_id": "r",
            "text": text, "text_hash": hashlib.sha256(text.encode()).hexdigest()}


def test_sample_complete_originals_hidden_before_submission_and_physical_pages(library):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    exercise = generate(client, course, document)
    assert exercise["status"] == "READY" and len(exercise["questions"]) == 9
    assert "申请 20 题" in exercise["message"] and not exercise["stale"]
    private = originals(app, exercise)
    assert {q["answer"] for q in private} == {
        "资源管理", "抽象接口", "运行保护", "进程", "线程", "互斥", "占有并等待", "不可剥夺", "循环等待",
    }
    assert {q["page_number"] for q in private} == {1, 2, 3}
    assert len({normalize_answer(q["original"]) for q in private}) == 9
    assert all(set(q) == {"id", "before", "after"} for q in exercise["questions"])
    assert exercise["attempt"]["results"] == []
    assert all("answer" not in q and "original" not in q for q in
               client.get(endpoint(course, exercise)).json()["questions"])
    response = client.get(endpoint(course, exercise))
    assert response.headers["cache-control"] == "no-store"
    complete = submit(client, course, exercise, {q["id"]: q["answer"] for q in private})
    assert all(r["outcome"] == "MATCH" for r in complete["attempt"]["results"])
    for q in complete["questions"]:
        source = client.get(f"/api/documents/{document}/pages/{q['page_number']}/text").json()
        assert source["page"]["text"][q["offset"]:q["offset"] + len(q["original"])] == q["original"]
        assert q["before"] + q["answer"] + q["after"] == q["original"]
        assert q["text_hash"] == source["page"]["text_hash"] and q["run_id"] == source["run_id"]
        assert q["answer"] in q["original"]
        assert q["filename"] == source["filename"]
        assert q["page_number"] == (2 if q["answer"] in {"进程", "线程"} else
                                    3 if q["answer"] in {"互斥", "占有并等待", "不可剥夺", "循环等待"} else 1)


def test_matching_correct_wrong_empty_whitespace_and_immutable_attempts(library):
    client, app = library
    course = create_course(client)
    exercise = generate(client, course, sample(client, course), 4)
    q = originals(app, exercise)
    answers = {q[0]["id"]: q[0]["answer"], q[1]["id"]: "随便写错",
               q[2]["id"]: " \t\n\u3000", q[3]["id"]: " \t" + " ".join(q[3]["answer"]) + "\u3000"}
    draft = client.put(endpoint(course, exercise, True), json={"answers": answers})
    assert draft.status_code == 200
    assert draft.json()["attempt"]["answers"] == answers
    assert all("answer" not in question for question in draft.json()["questions"])
    result = submit(client, course, exercise, answers)
    assert [r["outcome"] for r in result["attempt"]["results"]] == ["MATCH", "DIFFERENT", "BLANK", "MATCH"]
    assert "同义表达" in result["match_rule"] and "不代表理解错误" in result["match_rule"]
    assert submit(client, course, exercise, answers) == result
    assert client.put(endpoint(course, exercise, True), json={"answers": {}}).status_code == 409
    assert client.post(endpoint(course, exercise, True) + "/submit", json={"answers": {}}).status_code == 409
    again = client.post(endpoint(course, exercise) + "/attempts").json()
    assert again["attempt"]["id"] != exercise["attempt"]["id"]
    assert len(again["attempts"]) == 2 and all("answer" not in q for q in again["questions"])
    assert client.post(endpoint(course, exercise) + "/attempts").json()["attempt"]["id"] == again["attempt"]["id"]
    previous = client.get(endpoint(course, exercise), params={"attempt_id": exercise["attempt"]["id"]}).json()
    assert previous["attempt"] == result["attempt"]
    assert previous["questions"] == result["questions"]


def test_rule_preserves_negation_conditions_quantities_wrapped_text_and_exact_offsets():
    text = ("定义与条件\n"
            "在单核系统中，进程是资源管理的基本单位，不能同时占有两个处理器。\n"
            "互斥：某些资源一次只能由一个任务使用。\n"
            "不可剥夺：资源不能被其他任务强行取走。\n"
            "线程是进程中的执行单元，\n同时保留各自的状态。\n"
            "这是没有完整句号的残句")
    candidates, _ = candidate_questions([page(text)])
    assert {q["answer"] for q in candidates} == {"进程", "互斥", "不可剥夺", "线程"}
    for q in candidates:
        assert text[q["offset"]:q["offset"] + len(q["original"])] == q["original"]
        assert q["before"] + q["answer"] + q["after"] == q["original"]
    process = next(q for q in candidates if q["answer"] == "进程")
    assert process["before"] == "在单核系统中，" and "不能" in process["after"] and "两个" in process["after"]
    mutex = next(q for q in candidates if q["answer"] == "互斥")
    assert "某些" in mutex["after"] and "只能" in mutex["after"] and "一个" in mutex["after"]
    thread = next(q for q in candidates if q["answer"] == "线程")
    assert "\n同时" in thread["after"]


@pytest.mark.parametrize("text", [
    "目录\n线程：执行的基本单元。", "目录\n线程是进程中的执行单元。", "线程……12",
    "进程通常是操作系统分配和管理资源的基本单位", "进程是\n思考题\n未完成",
    "思考题\n请说明进程是什么。\n线程是进程中的执行单元。",
    "复习任务\n1. 解释线程是如何运行的。\n互斥：某些资源只能由一个任务使用。",
    "练习要求：进程是资源分配单位。\n", "请分析线程是进程中的执行单元。",
    "第 2 页：线程是进程中的执行单元。", "提示：线程是进程中的执行单元。",
    "线程是进程中的执行单元？", "线程是进程中的执行单元\ufffd。",
    "下面的是资源分配的基本单位。", "在某些场景中需要的是线程的执行状态。",
])
def test_excludes_contents_headers_fragments_tasks_and_ambiguous_subjects(text):
    assert not candidate_questions([page(text)])[0]


def test_repeated_headers_and_duplicate_questions_not_used_to_fill_count():
    pages = [page("缓存：临时保存数据的存储结构。\n正文\n进程是资源分配的基本单位。\n页脚", 1),
             page("缓存：临时保存数据的存储结构。\n正文\n进程是资源分配的基本单位。\n页脚", 2)]
    candidates, _ = candidate_questions(pages)
    assert len(candidates) == 1 and candidates[0]["answer"] == "进程"
    candidates, stats = candidate_questions([page(
        "概念\n进程是资源分配的基本单位。\n进程是拥有地址空间的运行实体。\n"
        "进程是资源分配的基本单位。\n线程是进程中的执行单元。")])
    assert [q["answer"] for q in candidates] == ["进程", "线程"]
    assert stats["duplicate_or_repeated_answer"] == 2


def test_does_not_split_term_at_the_character_zhi_or_blank_generic_labels():
    candidates, _ = candidate_questions([page(
        "概念介绍\n地址指针是表示内存位置的变量。\n课程名称：操作系统课程。\n"
        "定义：线程是进程中的执行单元。\n注意：同一进程的线程共享部分资源。")])
    assert [q["answer"] for q in candidates] == ["地址指针"]


def test_does_not_take_tail_of_oversized_wrapped_condition_as_new_sentence():
    text = "如果" + "某些前提" * 60 + "，\n线程是进程中的执行单元。\n互斥：某些资源一次只能由一个任务使用。"
    candidates, _ = candidate_questions([page(text)])
    assert [q["answer"] for q in candidates] == ["互斥"]


def test_course_and_attempt_isolation_and_idempotent_generation(library):
    client, app = library
    first, second = create_course(client), create_course(client, "其他课程")
    document = sample(client, first)
    token = uuid.uuid4().hex
    exercise = generate(client, first, document, token=token)
    assert generate(client, first, document, token=token) == exercise
    assert len(client.get(f"/api/courses/{first}/exercises").json()["items"]) == 1
    assert client.get(f"/api/courses/{second}/exercises").json()["items"] == []
    assert client.get(f"/api/courses/{second}/exercise-options").json()["items"] == []
    assert client.get(endpoint(second, exercise)).status_code == 404
    assert client.put(endpoint(second, exercise, True), json={"answers": {}}).status_code == 404
    assert client.post(endpoint(second, exercise, True) + "/submit", json={"answers": {}}).status_code == 404
    assert client.post(f"/api/courses/{second}/exercises", json={
        "document_id": document, "count": 3, "request_id": uuid.uuid4().hex,
    }).status_code == 404
    another = generate(client, first, document)
    assert client.get(endpoint(first, another), params={"attempt_id": exercise["attempt"]["id"]}).status_code == 404
    assert client.put(endpoint(first, exercise, True), json={"answers": {
        another["questions"][0]["id"]: "错误题号",
    }}).status_code == 409
    with app.state.storage.connect() as db:
        db.execute("UPDATE courses SET owner_id='other' WHERE id=?", (first,))
    assert client.get(endpoint(first, exercise)).status_code == 404
    assert client.post(endpoint(first, exercise) + "/attempts").status_code == 404


@pytest.mark.parametrize("status,error", [
    ("NOT_STARTED", "尚未提取"), ("QUEUED", "正在提取"), ("PROCESSING", "正在提取"),
    ("NO_TEXT", "没有可提取文字"), ("FAILED", "提取失败"),
])
def test_unavailable_document_reason_and_no_questions(library, status, error):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    app.state.worker.stop()
    with app.state.storage.connect() as db:
        db.execute("UPDATE documents SET text_status=? WHERE id=?", (status, document))
    options = client.get(f"/api/courses/{course}/exercise-options").json()["items"]
    assert not options[0]["eligible"] and error in options[0]["reason"]
    exercise = generate(client, course, document)
    assert exercise["status"] == "INSUFFICIENT" and not exercise["questions"] and not exercise["attempt"]
    assert error in exercise["message"]


def test_partial_empty_pages_allowed_failed_pages_blocked_and_missing_original(library):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    app.state.worker.stop()
    with app.state.storage.connect() as db:
        db.execute("UPDATE documents SET text_status='PARTIAL',text_empty_pages=1 WHERE id=?", (document,))
        db.execute("UPDATE document_pages SET status='EMPTY',text='' WHERE document_id=? AND page_number=1",
                   (document,))
    partial = generate(client, course, document)
    assert partial["status"] == "READY" and "1 个无文字页" in partial["message"]
    assert all(q["page_number"] != 1 for q in originals(app, partial))
    with app.state.storage.connect() as db:
        db.execute("UPDATE documents SET text_failed_pages=1 WHERE id=?", (document,))
    assert generate(client, course, document)["status"] == "INSUFFICIENT"
    app.state.storage.file_path(document).unlink()
    assert "原文件已丢失" in generate(client, course, document)["message"]


def test_source_change_keeps_old_snapshot_fresh_generation_uses_current(library):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    exercise = generate(client, course, document)
    private = originals(app, exercise)
    result = submit(client, course, exercise, {q["id"]: q["answer"] for q in private})
    app.state.worker.stop()
    assert client.post(f"/api/documents/{document}/text-extraction").status_code == 202
    stale = client.get(endpoint(course, exercise)).json()
    assert stale["stale"] and stale["questions"] == result["questions"] and stale["attempt"] == result["attempt"]
    text = "缓存是新版讲义中的临时存储结构。"
    digest = hashlib.sha256(text.encode()).hexdigest()
    with app.state.storage.connect() as db:
        db.execute("""UPDATE documents SET text_status='COMPLETE',text_run_id='new',
                   text_pages=1,text_processed_pages=1 WHERE id=?""", (document,))
        db.execute("INSERT INTO document_pages VALUES(?,2,'new','TEXT',?,?,NULL,?)",
                   (document, text, digest, utc_now()))
    fresh = generate(client, course, document)
    assert not fresh["stale"] and len(fresh["questions"]) == 1
    assert originals(app, fresh)[0]["original"] == text and originals(app, fresh)[0]["run_id"] == "new"
    assert client.get(endpoint(course, exercise)).json()["questions"] == result["questions"]
    with app.state.storage.connect() as db:
        db.execute("UPDATE document_pages SET text_hash='changed-with-same-run' WHERE document_id=?", (document,))
    assert client.get(endpoint(course, fresh)).json()["stale"]


def test_budget_failure_retry_and_insufficient_text_preserve_history(library, monkeypatch):
    client, app = library
    course = create_course(client)
    document = sample(client, course)
    good = generate(client, course, document, 1)
    submit(client, course, good, {})
    monkeypatch.setattr("app.exercises.MAX_CHARACTERS", 1)
    failed = generate(client, course, document)
    assert failed["status"] == "FAILED" and "预算" in failed["message"]
    monkeypatch.setattr("app.exercises.MAX_CHARACTERS", 10_000_000)
    retry = generate(client, course, document)
    assert retry["status"] == "READY" and retry["id"] != failed["id"]
    app.state.worker.stop()
    with app.state.storage.connect() as db:
        db.execute("UPDATE document_pages SET text='这是普通描述但无法识别术语。' WHERE document_id=?", (document,))
    insufficient = generate(client, course, document)
    assert insufficient["status"] == "INSUFFICIENT" and "没有找到" in insufficient["message"]
    assert client.get(endpoint(course, good)).json()["attempt"]["status"] == "SUBMITTED"
    assert len(client.get(f"/api/courses/{course}/exercises").json()["items"]) == 4


@pytest.mark.parametrize("count", [0, -1, 21, 2.5, "3", True])
def test_invalid_generation_count(library, count):
    client, _ = library
    course = create_course(client)
    response = client.post(f"/api/courses/{course}/exercises", json={
        "document_id": "none", "count": count, "request_id": uuid.uuid4().hex,
    })
    assert response.status_code == 422
    assert "1–20" in response.json()["detail"]


def test_invalid_answer_shape_and_exact_matching_normalization(library):
    client, _ = library
    course = create_course(client)
    exercise = generate(client, course, sample(client, course), 1)
    for value in ({exercise["questions"][0]["id"]: "x" * 201},
                  {"foreign": "some answer"}):
        assert client.put(endpoint(course, exercise, True), json={"answers": value}).status_code == 409
    assert client.put(endpoint(course, exercise, True), json={"answers": []}).status_code == 422
    assert normalize_answer(" A \nB\t") == "AB"
    assert normalize_answer("不可剥夺") != normalize_answer("可以剥夺")
    assert normalize_answer("Process") != normalize_answer("process")
    assert normalize_answer("1.5") != normalize_answer("15")


def test_draft_submitted_results_and_all_original_data_survive_restart(tmp_path):
    root = tmp_path / "data"
    with TestClient(create_app(root)) as client:
        course = create_course(client)
        document = sample(client, course)
        first = generate(client, course, document, 3)
        submitted = submit(client, course, first, {})
        draft = generate(client, course, document, 2)
        answers = {draft["questions"][0]["id"]: "尚未提交"}
        saved = client.put(endpoint(course, draft, True), json={"answers": answers}).json()
        old_rows = {table: client.app.state.storage.query(f"SELECT * FROM {table}") for table in
                    ("courses", "documents", "document_pages", "qa_jobs", "exercise_sets", "exercise_attempts")}
        pdf_bytes = client.app.state.storage.file_path(document).read_bytes()
    with TestClient(create_app(root)) as client:
        assert client.get(endpoint(course, submitted)).json() == submitted
        assert client.get(endpoint(course, saved)).json() == saved
        assert client.get(f"/api/documents/{document}/file?download=true").content == pdf_bytes
        for table, rows in old_rows.items():
            assert client.app.state.storage.query(f"SELECT * FROM {table}") == rows
        assert client.app.state.storage.query("PRAGMA user_version")[0]["user_version"] == 6
