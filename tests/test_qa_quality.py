"""Frozen retrieval cases plus adversarial support and typed-failure regressions."""

import json

import pytest

from app.local_model import AnswerValidationError, LocalModel, ModelError
from app.qa import evidence_scope_issue, validate_answer
from app.retrieval import passage_spans, query_terms, retrieve
from app.storage import Storage, utc_now
from tests.test_library import create_course, library
from tests.test_qa import ask, backed_answer, sample, wait_answer
from tools.evaluate_round5 import CASES_PATH, corpus, covered

SUITE = json.loads(CASES_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", [c for c in SUITE["cases"] if c["facts"]], ids=lambda c: c["id"])
def test_frozen_questions_find_all_gold_facts_with_exact_physical_offsets(tmp_path, case):
    storage = corpus(tmp_path / "evaluation")
    result = retrieve(storage, "evaluation", case["question"])
    assert all(covered(fact, result["sources"]) for fact in case["facts"])
    assert not result["diagnostics"]["missing_concepts"]
    assert len(result["sources"]) <= 12
    assert sum(len(s["text"]) for s in result["sources"]) <= 2400
    expected_pages = {(fact[0], fact[1]) for fact in case["facts"]}
    for source in result["sources"]:
        assert source["document_id"] != "foreign"
        assert (source["document_id"], source["page_number"]) in expected_pages
        page = storage.query(
            "SELECT text,text_hash FROM document_pages WHERE document_id=? AND page_number=?",
            (source["document_id"], source["page_number"]),
        )[0]
        assert page["text"][source["offset"]:source["offset"] + len(source["text"])] == source["text"]
        assert page["text_hash"] == source["text_hash"]


def test_compound_definition_and_property_keep_both_parts(tmp_path):
    storage = corpus(tmp_path / "evaluation")
    result = retrieve(storage, "evaluation", "进程是什么，以及线程共享什么？")
    assert not result["diagnostics"]["missing_concepts"]
    text = "\n".join(s["text"] for s in result["sources"])
    assert "进程通常是" in text and "线程共享" in text


@pytest.mark.parametrize("question", [
    "资源的主人和干活的人有啥区别？",
    "为什么把所有等待任务唤醒，就能彻底解决死锁？",
    "死锁出现时应该优先杀掉哪个进程？",
])
def test_unresolved_mapping_causality_and_actions_refuse_before_model(library, question):
    client, app = library
    course = create_course(client)
    sample(client, course)
    app.state.qa.generator = lambda *_: pytest.fail("Unsupported interpretation must not call the model")
    job = wait_answer(client, course, ask(client, course, question)["id"])
    assert job["sources"] and job["status"] == "INSUFFICIENT"
    assert job["diagnostics"]["outcome"] == "answer_scope_insufficient"
    assert not job["claims"] and "依据" in job["message"]


def test_explicit_causality_and_advice_are_allowed_but_do_not_prove_semantics():
    assert evidence_scope_issue("为什么线程需要同步？", [
        {"text": "因为多个线程读写共享数据可能产生竞争，所以需要同步。"},
    ]) is None
    assert evidence_scope_issue("应该如何解除死锁？", [
        {"text": "建议终止形成循环等待的任务，以解除死锁。"},
    ]) is None
    assert evidence_scope_issue("为什么线程需要同步？", [
        {"text": "线程共享进程中的部分资源。"},
    ])
@pytest.mark.parametrize("case", SUITE["adversarial"], ids=lambda c: c["id"])
def test_frozen_adversarial_claims_are_rejected(case):
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [{"text": case["claim"], "source_id": 1}]},
                        [{"source_id": 1, "text": case["source"]}])


def test_exact_match_preserves_decimals_case_and_conditions():
    source = {"source_id": 1, "text": "当变量A为1.2时，最多允许3次重试。"}
    for text in ("当变量A为12时，最多允许3次重试。", "当变量a为1.2时，最多允许3次重试。",
                 "最多允许3次重试。"):
        with pytest.raises(AnswerValidationError):
            validate_answer({"insufficient": False, "claims": [{"text": text, "source_id": 1}]}, [source])
    assert validate_answer({"insufficient": False, "claims": [
        {"text": "当变量A为1.2时，\n最多允许3次重试。", "source_id": 1},
    ]}, [source])[0]["text"] == source["text"]


def test_short_notes_wrapped_conditions_lists_and_offsets_are_preserved():
    text = "中断与对称\n线程：执行单元\n只有持有锁时，\n才允许修改共享数据。\n条件\n互斥：不能同时使用。\n等待：必须持有资源。\n"
    passages = passage_spans(text)
    assert "中断" in query_terms("中断是什么？") and "对称" in query_terms("对称是什么？")
    assert any(p["text"] == "线程：执行单元" for p in passages)
    assert any("只有持有锁时，\n才允许" in p["text"] for p in passages)
    assert any("互斥：不能同时使用。\n等待：必须持有资源。" == p["text"] for p in passages)
    assert all(text[p["offset"]:p["offset"] + len(p["text"])] == p["text"] for p in passages)
    conditional = "在单核系统中\n同一时刻只能执行一个线程；其他线程需要等待。"
    assert [p["text"] for p in passage_spans(conditional)] == [conditional]


def test_valid_id_and_exact_quote_do_not_establish_an_answer():
    sources = [
        {"source_id": 1, "text": "进程之间可以交换数据。"},
        {"source_id": 2, "text": "线程是进程中的执行单元。"},
        {"source_id": 3, "text": "同一进程内的线程共享部分资源。"},
    ]
    for question, source_id in (
        ("进程是什么？", 1),
        ("线程的默认栈大小是多少？", 2),
        ("进程和线程有什么区别？", 2),
    ):
        with pytest.raises(AnswerValidationError):
            validate_answer({"insufficient": False, "claims": [
                {"text": sources[source_id - 1]["text"], "source_id": source_id},
            ]}, sources, question)


def test_descriptive_comparison_uses_explicit_aliases_not_literal_subject_names():
    sources = [
        {"source_id": 1, "text": "进程通常是操作系统分配和管理资源的基本单位。"},
        {"source_id": 2, "text": "线程是进程中的执行单元。"},
    ]
    question = "程序运行时，负责资源分配的单位和负责执行的单位有何不同？"
    answer = {"insufficient": False, "claims": [
        {"text": source["text"], "source_id": source["source_id"]} for source in sources
    ]}
    assert len(validate_answer(answer, sources, question)) == 2
    with pytest.raises(AnswerValidationError, match="执行单元"):
        validate_answer({**answer, "claims": answer["claims"][:1]}, sources, question)

def test_list_question_cannot_be_answered_by_a_related_statement():
    sources = [
        {"source_id": 1, "text": "这些是产生死锁的必要条件。", "context": "死锁 / 必要条件"},
        {"source_id": 2, "text": "互斥：资源独占。\n等待：等待资源。", "context": "死锁 / 必要条件"},
    ]
    with pytest.raises(AnswerValidationError, match="完整列表"):
        validate_answer({"insufficient": False, "claims": [
            {"text": sources[0]["text"], "source_id": 1},
        ]}, sources, "死锁有哪些必要条件？")
    answer = validate_answer({"insufficient": False, "claims": [
        {"text": sources[1]["text"], "source_id": 2},
    ]}, sources, "死锁的两个必要条件是什么？")
    assert answer[0]["source_id"] == 2


@pytest.mark.parametrize("question,missing", [
    ("线程的默认栈大小是多少？", "默认"), ("银行家算法如何避免死锁？", "算法"),
    ("死锁发生的概率是多少？", "概率"),
])
def test_related_material_without_required_information_does_not_invoke_model(library, question, missing):
    client, app = library
    course = create_course(client)
    sample(client, course)
    app.state.qa.generator = lambda *_: pytest.fail("Evidence gap must not call the model")
    job = wait_answer(client, course, ask(client, course, question)["id"])
    assert job["status"] == "INSUFFICIENT" and job["sources"]
    assert job["diagnostics"]["outcome"] == "evidence_gap"
    assert missing in job["diagnostics"]["missing_concepts"]
    assert not job["claims"]


def test_service_validation_and_abstention_have_distinct_persisted_causes(library):
    client, app = library
    course = create_course(client)
    sample(client, course)

    def unavailable(*_):
        raise ModelError("无法连接本机 Ollama，请重试。")

    app.state.qa.generator = unavailable
    service = wait_answer(client, course, ask(client, course)["id"])
    assert service["diagnostics"]["outcome"] == "model_service_error"
    app.state.qa.generator = lambda q, s: {"insufficient": False, "claims": [
        {"source_id": 1, "text": "线程不共享资源。"},
    ]}
    invalid = wait_answer(client, course, ask(client, course)["id"])
    assert invalid["diagnostics"]["outcome"] == "answer_validation_error"
    assert invalid["sources"] and not invalid["claims"]
    app.state.qa.generator = lambda *_: {"insufficient": True, "claims": []}
    insufficient = wait_answer(client, course, ask(client, course)["id"])
    assert insufficient["diagnostics"]["outcome"] == "model_abstained"
    app.state.qa.generator = backed_answer
    retried = client.post(f"/api/courses/{course}/questions/{invalid['id']}/retry").json()
    complete = wait_answer(client, course, retried["id"])
    assert complete["diagnostics"]["outcome"] == "extractive_answer"
    assert client.get(f"/api/courses/{course}/questions/{invalid['id']}").json() == invalid


@pytest.mark.parametrize("response,kind", [
    ('{"source_ids":[999]}', "answer_validation_error"),
    ('{"source_ids":[true]}', "answer_validation_error"),
    ('A：答案是这个', "model_format_error"),
    ('1', "model_format_error"),
    ('NONE,A', "model_format_error"),
    ('{"source_ids":"1"}', "model_format_error"),
    ('[]', "model_format_error"),
    ('{"claims":[]}', "model_format_error"),
])
def test_local_model_checks_selection_instead_of_trusting_valid_json(monkeypatch, response, kind):
    def request(self, method, path, payload=None, timeout=3):
        if path == "/api/tags":
            return {"models": [{"name": "qwen2:1.5b"}]}
        assert path == "/api/generate" and payload["model"] == "qwen2:1.5b"
        return {"done": True, "response": response}

    monkeypatch.setattr(LocalModel, "request", request)
    with pytest.raises(ModelError) as caught:
        LocalModel().generate("问题", [{"source_id": 1, "text": "原文。"}])
    assert caught.value.kind == kind


def test_v3_migration_preserves_existing_qa_and_adds_empty_diagnostics(tmp_path):
    storage = Storage(tmp_path)
    storage.initialize()
    with storage.connect() as db:
        db.execute("INSERT INTO courses(id,name,created_at) VALUES('old','旧课程',?)", (utc_now(),))
        db.execute("ALTER TABLE qa_jobs DROP COLUMN diagnostics_json")
        db.execute(
            """INSERT INTO qa_jobs(id,course_id,question,model,status,claims_json,created_at,updated_at)
               VALUES('old','old','旧问题','qwen2:1.5b','COMPLETE','[]',?,?)""", (utc_now(), utc_now()),
        )
        db.execute("PRAGMA user_version=3")
    before = storage.query("SELECT * FROM qa_jobs")
    storage.initialize()
    after = storage.query("SELECT * FROM qa_jobs")
    assert after == [{**before[0], "diagnostics_json": "{}"}]
    assert storage.query("PRAGMA user_version")[0]["user_version"] == 6
