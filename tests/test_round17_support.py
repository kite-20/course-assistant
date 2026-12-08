"""Synthetic support tests; no frozen textbook questions or answers."""

import pytest

from app.local_model import AnswerValidationError, LocalModel
from app.qa import evidence_scope_issue, validate_answer
from app.retrieval import definition_subjects, defines, evidence_concepts


def answer(texts, question, selected=None):
    sources = [{"source_id": i, "text": text} for i, text in enumerate(texts, 1)]
    return validate_answer({
        "insufficient": False,
        "claims": [s for s in sources if selected is None or s["source_id"] in selected],
    }, sources, question)


@pytest.mark.parametrize("question", [
    "资料对缓存失效缺陷给出的正式定义是什么？",
    "讲义中缓存失效缺陷的正式定义是什么？",
    "缓存失效的定义是什么？",
])
def test_formal_definition_target_is_object_not_request(question):
    assert definition_subjects(question) == ["缓存失效"]
    assert defines("缓存失效更正式的定义是：副本已经不能使用。", "缓存失效")
    assert not defines("缓存失效的定义是什么？", "缓存失效")
    assert answer(["缓存失效的定义是：副本已经不能使用。"], question)


def test_named_definitions_cannot_be_replaced_with_intro_and_unrelated_definition():
    question = "资料对缓存失效缺陷给出的正式定义是什么？"
    with pytest.raises(AnswerValidationError):
        answer(["另一类问题叫作缓存失效。", "队列是存放任务的结构。"], question)
    with pytest.raises(AnswerValidationError, match="引用"):
        answer(["缓存失效的定义是：副本已经不能使用。", "队列是存放任务的结构。"], question)


def test_parallel_meanings_require_both_definitions_and_no_title_citations():
    question = "调度器中，优先级和配额分别指什么？"
    assert definition_subjects(question) == ["优先级", "配额"]
    texts = ["优先级是任务的排序依据。", "配额是任务允许使用的资源上限。", "本节介绍优先级与配额。"]
    assert len(answer(texts, question, {1, 2})) == 2
    with pytest.raises(AnswerValidationError):
        answer(texts, question, {1})
    with pytest.raises(AnswerValidationError, match="引用|标题"):
        answer(texts, question)


def test_compound_question_keeps_property_evidence_in_addition_to_definition():
    texts = ["缓存是数据的临时副本。", "线程共享缓存中的部分数据。"]
    assert len(answer(texts, "缓存是什么，以及线程共享什么？")) == 2


@pytest.mark.parametrize("text,supported", [
    ("操作原子地执行。它可以实现一个简单的自旋锁。", True),
    ("操作原子地（atomically）执行。这条操作能够实现互斥锁。", True),
    ("操作原子地执行。", False),
    ("操作原子地执行。它不能实现一个简单的自旋锁。", False),
    ("操作不能原子地执行。它可以实现一个简单的自旋锁。", False),
    ("操作原子地执行。能否实现自旋锁？不能确定。", False),
])
def test_atomic_execution_and_positive_lock_implementation_are_both_required(text, supported):
    assert ("同步" in evidence_concepts("同步原语", [text])) == supported


def test_atomic_fact_and_lock_fact_cannot_be_joined_across_unrelated_passages():
    assert "同步" not in evidence_concepts("同步原语", [
        "磁盘写入原子地执行。", "另一个方案可以实现自旋锁。",
    ])


def test_extra_numeric_example_is_blocked_without_silently_pruning():
    texts = [
        "初始值为84，但是结果为85。正确结果为86。",
        "另一个示例初始为23，但是结果为24。该例介绍了竞争。",
    ]
    question = "初始为84的例子，错误结果和正确结果分别是多少？"
    assert answer(texts, question, {1})
    with pytest.raises(AnswerValidationError, match="引用"):
        answer(texts, question)
    with pytest.raises(AnswerValidationError, match="引用"):
        answer([texts[0], "初始为23，但是结果为24。正确结果为25。"], question)
    assert answer(["初始值为84，但是结果为85。正确结果为86。",
                   "初始值为84，读取到寄存器后被中断。"], question)


def test_compact_model_prompt_keeps_full_passages_and_selection(monkeypatch):
    captured = {}
    monkeypatch.setattr(LocalModel, "available", lambda self: None)

    def request(self, method, path, payload=None, timeout=3):
        captured.update(payload)
        return {"done": True, "response": '{"source_ids":[2]}', "prompt_eval_count": 123}

    monkeypatch.setattr(LocalModel, "request", request)
    sources = [{"source_id": 1, "filename": "私有资料.pdf", "page_number": 3,
                "text": "只有满足前提时才可以返回，但不得提前修改。"},
               {"source_id": 2, "text": "缓存是临时存储的数据。"}]
    result = LocalModel().generate("缓存是什么？", sources)
    assert captured["prompt"].count("缓存是什么？") == 1
    assert "私有资料.pdf" not in captured["prompt"]
    assert all(s["text"] in captured["prompt"] for s in sources)
    assert result["selection"] == [2] and result["claims"][0]["text"] == sources[1]["text"]
    assert result["generation"]["prompt_eval_count"] == 123
    assert captured["options"] == {"temperature": 0, "num_ctx": 4096, "num_predict": 700}
