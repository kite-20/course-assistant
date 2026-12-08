"""Synthetic behavior and numeric regressions; no unseen acceptance questions."""

import hashlib

import pytest

from app.answer_requirements import missing_requirements, requirement_hits
from app.local_model import AnswerValidationError
from app.qa import evidence_scope_issue, validate_answer
from app.retrieval import retrieve
from tools.evaluate_round5 import corpus


def validate(question, texts, chosen=None):
    sources = [{"source_id": i, "text": text} for i, text in enumerate(texts, 1)]
    return validate_answer({
        "insufficient": False,
        "claims": [s for s in sources if chosen is None or s["source_id"] in chosen],
    }, sources, question)


def synthetic_library(tmp_path, pages):
    storage = corpus(tmp_path / "library")
    with storage.connect() as db:
        db.execute("DELETE FROM document_pages")
        for document, text in pages:
            db.execute("INSERT INTO document_pages VALUES(?,1,?,'TEXT',?,?,NULL,'now')",
                       (document, "frozen-" + document, text, hashlib.sha256(text.encode()).hexdigest()))
    return storage


def test_behavior_requires_direct_predicate_and_the_queried_function():
    question = "锁已被占用时，调用take()会返回吗？"
    direct = "锁被其他线程持有时，take()该调用不会返回。"
    assert not missing_requirements(question, [direct])
    for text in (
        "锁被其他线程持有时，take()让线程休眠。",
        "锁被其他线程持有时，release()该调用会返回。",
        "锁被其他线程持有时，take()会返回吗？",
        "锁被其他线程持有时，take()可能会返回。",
        "没有其他线程持有锁时，take()该调用会返回。",
        "take()用于获得锁。锁被其他线程持有时，release()会返回。",
    ):
        assert missing_requirements(question, [text])
        assert evidence_scope_issue(question, [{"text": text}])
        with pytest.raises(AnswerValidationError):
            validate(question, [text])


def test_free_and_held_are_not_interchangeable_and_unlock_is_not_lock():
    question = "没有线程持有锁时，lock()会返回吗？"
    assert not missing_requirements(question, ["没有线程持有锁时，lock()该调用会返回。"])
    assert missing_requirements(question, ["锁被其他线程持有时，lock()该调用不会返回。"])
    assert missing_requirements(question, ["没有线程持有锁时，unlock()该调用会返回。"])


def test_partial_support_is_union_not_inferred_from_topic_or_held_owner():
    question = "锁已被占用时，take()会返回吗，能进入临界区吗？"
    returning = "锁被其他线程持有时，take()该调用不会返回。"
    entry = "锁被其他线程持有时，其他线程就无法进入临界区。"
    assert len(missing_requirements(question, [returning])) == 1
    assert not missing_requirements(question, [returning, entry + "take()用于申请锁。"])
    assert missing_requirements(question, [returning, "锁被其他线程持有时，持有锁的线程能进入临界区。"])
    assert len(validate(question, [returning, entry + "take()用于申请锁。"])) == 2
    with pytest.raises(AnswerValidationError, match="引用"):
        validate(question, [returning, entry + "take()用于申请锁。", "take()实现了一个线程锁。"])


def test_condition_branches_cannot_borrow_the_other_branch_update():
    question = "save()在成功和失败时是否更新数据？"
    direct = "save()执行条件写入。成功时，数据更新为新内容。失败时，不会更新数据。"
    assert not missing_requirements(question, [direct])
    assert len(requirement_hits(question, direct)) == 2
    for text in (
        "save()执行条件写入。成功时，数据更新为新内容。失败时，返回错误。",
        "save()执行条件写入。成功时，返回标志；失败时，不会更新数据。",
        "save()执行条件写入。成功时，是否更新数据？失败时，不会更新数据。",
        "save()执行条件写入。成功时，数据可能更新为新内容。失败时，不会更新数据。",
    ):
        assert missing_requirements(question, [text])
    assert len(validate(question, [direct])) == 1
    with pytest.raises(AnswerValidationError, match="引用"):
        validate(question, [direct, "save()的线程执行追踪记录了另一个调度算法。"])


def test_open_return_value_question_is_not_misclassified_as_boolean_return():
    assert not missing_requirements("take()返回什么？", ["只包含主题词。"])
    assert not requirement_hits("take()返回几？", "take()返回一个状态。")


def test_retrieval_preserves_direct_action_across_generic_subject_filter(tmp_path):
    question = "锁已被占用时，另一线程调用take()会返回吗？"
    direct = "锁被其他线程持有时，take()该调用不会返回。"
    storage = synthetic_library(tmp_path, [
        ("foundation", direct), ("deadlock", "线程调用take()讨论了算法性能与调度。"),
        ("foreign", direct + "外课程文本。"),
    ])
    result = retrieve(storage, "evaluation", question)
    assert [s["text"] for s in result["sources"]] == [direct]
    assert not result["diagnostics"]["missing_requirements"]


def test_retrieval_preserves_partial_behaviors_from_different_files(tmp_path):
    question = "锁已被占用时，take()会返回吗，能进入临界区吗？"
    returning = "锁被其他线程持有时，take()该调用不会返回。"
    entry = "take()申请锁。锁被其他线程持有时，其他线程就无法进入临界区。"
    storage = synthetic_library(tmp_path, [("foundation", returning), ("deadlock", entry)])
    sources = retrieve(storage, "evaluation", question)["sources"]
    assert {s["document_id"] for s in sources} == {"foundation", "deadlock"}
    assert not missing_requirements(question, [s["text"] for s in sources])


def test_numeric_retrieval_keeps_explicit_results_without_computing_them(tmp_path):
    question = "计数器初始为84，错误结果和正确结果分别是多少？"
    direct = "初始值为84，但是结果为87。正确结果为91。"
    storage = synthetic_library(tmp_path, [
        ("foundation", direct), ("deadlock", "计数器初始为84，线程执行中间过程得到85。"),
        ("foreign", "计数器初始为84，但是结果为99。正确结果为100。"),
    ])
    result = retrieve(storage, "evaluation", question)
    assert [s["text"] for s in result["sources"]] == [direct]
    assert validate(question, [direct])
    # Selection failure is not silently repaired from an unselected source.
    with pytest.raises(AnswerValidationError):
        validate(question, [direct, "计数器初始为84，线程执行中间过程得到85。"], {2})


def test_exact_quote_conditions_still_cannot_be_rewritten():
    source = {"source_id": 1, "text": "锁被其他线程持有时，take()该调用不会返回。"}
    with pytest.raises(AnswerValidationError, match="改写或省略"):
        validate_answer({"insufficient": False, "claims": [
            {"source_id": 1, "text": source["text"].replace("不会", "会")},
        ]}, [source], "锁已被占用时，take()会返回吗？")


def test_numeric_result_keeps_adjacent_original_subject_within_same_page(tmp_path):
    question = "两个线程计数初始为84，错误结果和正确结果分别是多少？"
    context = "两个线程执行计数更新，初始值为84，先保存线程的运行状态。"
    direct = "该例初始值为84，但是结果为87。正确结果为91。"
    text = context + "\n\n" + direct
    storage = synthetic_library(tmp_path, [("foundation", text)])
    sources = retrieve(storage, "evaluation", question)["sources"]
    assert len(sources) == 1
    assert sources[0]["text"] == text
    assert text[sources[0]["offset"]:sources[0]["offset"] + len(sources[0]["text"])] == text
    assert not evidence_scope_issue(question, sources)


def test_extra_causal_evidence_is_not_rejected_as_irrelevant_behavior():
    question = "锁已被占用时，take()会返回吗，为什么？"
    texts = ["锁被其他线程持有时，take()该调用不会返回。",
             "因为线程必须等待锁的持有者完成，所以线程需要等待。"]
    assert len(validate(question, texts)) == 2
