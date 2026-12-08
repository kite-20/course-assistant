"""Regression examples for wrapped text and question/evidence scope, not canned answers."""

import pytest

from app.local_model import AnswerValidationError
from app.qa import evidence_scope_issue, validate_answer
from app.retrieval import defines, definition_subjects, missing_concepts, passage_spans


def test_wrapped_english_inside_sentence_is_not_a_heading():
    text = "并发缺陷\n两类问题是原子性（atomicity violation）和顺序（order\nviolation）缺陷。\n另一个主题\n其他内容是说明。\n"
    passages = passage_spans(text)
    assert any("顺序（order\nviolation）缺陷。" in p["text"] for p in passages)
    assert all(text[p["offset"]:p["offset"] + len(p["text"])] == p["text"] for p in passages)


def test_wrapped_list_keeps_labels_explanations_and_following_qualification():
    text = (
        "资源条件\n互斥：资源独占。\n持有并等待：持有部分资源，\n同时等待另一个资源。\n"
        "不可剥夺：资源不能被夺走。\n循环等待：存在环路。\n如果任一条件不成立，死锁不会产生。\n"
    )
    passages = passage_spans(text)
    assert any(all(label in p["text"] for label in ("互斥：", "持有并等待：", "不可剥夺：", "循环等待："))
               for p in passages)
    assert all("同时等待" not in p["text"] or "持有并等待" in p["text"] for p in passages)


def test_exercise_and_reference_sections_are_not_fact_sources():
    for heading in ("问题", "习题", "参考资料"):
        text = "概念\n缓存是数据副本。\n" + heading + "\n1．现在运行程序，设置温度参数并回答问题。\n"
        passages = passage_spans(text)
        assert any("缓存是数据副本" in p["text"] for p in passages)
        assert all("设置温度" not in p["text"] for p in passages)


def test_definition_objects_ignore_context_prefix_and_resolve_enumerated_states():
    assert definition_subjects("操作系统中的进程是什么？") == ["进程"]
    assert definition_subjects("进程的运行、就绪和阻塞三种状态分别是什么意思？") == ["运行", "就绪", "阻塞"]
    assert definition_subjects("互斥和同步分别是什么？") == ["互斥", "同步"]


@pytest.mark.parametrize("question,text", [
    ("海洋潮汐的成因是什么？", "程序在运行过程中产生反应，设置相关参数。"),
    ("电池充电时应设置多少摄氏度？", "现在设置程序的标志，并运行进程。"),
    ("Framework 3.2的默认缓冲区是多少字节？", "Framework 的缓冲区用于存放数据。"),
    ("Framework 3.2的默认缓冲区是多少字节？", "Framework 3.20 的默认缓冲区为128字节。"),
])
def test_missing_topic_or_explicit_version_is_insufficient(question, text):
    assert evidence_scope_issue(question, [{"source_id": 1, "text": text}])
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [{"source_id": 1, "text": text}]},
                        [{"source_id": 1, "text": text}], question)


def test_versioned_information_is_not_blanket_refused():
    question = "Framework 3.2的默认缓冲区是多少字节？"
    text = "Framework 3.2 的默认缓冲区为128字节。"
    assert evidence_scope_issue(question, [{"text": text}]) is None
    assert validate_answer({"insufficient": False, "claims": [{"source_id": 1, "text": text}]},
                           [{"source_id": 1, "text": text}], question)


def test_exact_quote_about_mutual_exclusion_does_not_prove_fairness():
    question = "互斥锁是否保证公平性？"
    text = "互斥锁保证同时只有一个线程进入临界区。"
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [{"source_id": 1, "text": text}]},
                        [{"source_id": 1, "text": text}], question)


def test_short_concept_pair_is_not_rejected_due_to_conjunction_ngrams():
    question = "互斥和同步分别是什么？"
    text = "互斥：同一时刻只有一个执行者。同步：协调执行的先后顺序。"
    assert evidence_scope_issue(question, [{"text": text}]) is None


def test_exercise_page_header_does_not_turn_commands_into_answers():
    text = "习题 127\n\n3．现在设置程序的温度参数，运行并记录结果。\n"
    assert passage_spans(text) == []


@pytest.mark.parametrize("subject,text", [
    ("进程", "可以查看刚刚完成的进程是否成功执行。"),
    ("临界区", "当然，其他临界区也是可能的，比如为链表增加一个元素。"),
    ("进程", "既然已经了解了进程是什么，让我们研究它的状态。"),
])
def test_definition_requires_a_statement_not_an_embedded_question_or_possibility(subject, text):
    assert not defines(text, subject)
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [{"source_id": 1, "text": text}]},
                        [{"source_id": 1, "text": text}], f"{subject}是什么？")


def test_explicit_missing_condition_prevents_result_is_necessary_evidence():
    assert missing_concepts("死锁需要满足哪些必要条件？", [
        "互斥：线程独占资源。\n等待：等待其他资源。\n"
        "如果这些条件的任何一个没有满足，死锁就不会产生。",
    ]) == []
    assert "必要条件" in missing_concepts("死锁有哪些必要条件？", [
        "这些是死锁的常见情况。如果满足条件，死锁就会产生。",
    ])


def test_old_and_new_values_cannot_be_replaced_by_an_instruction_name():
    question = "交换操作对旧值和新值做什么？"
    text = "该操作称为交换指令，是一种原子指令。"
    with pytest.raises(AnswerValidationError, match="旧值"):
        validate_answer({"insufficient": False, "claims": [{"source_id": 1, "text": text}]},
                        [{"source_id": 1, "text": text}], question)
    text = "交换操作返回旧值，并把内存更新为新值。"
    assert validate_answer({"insufficient": False, "claims": [{"source_id": 1, "text": text}]},
                           [{"source_id": 1, "text": text}], question)
