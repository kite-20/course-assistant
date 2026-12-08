"""Generic evidence regressions; frozen acceptance questions are never loaded here."""

import pytest

from app.local_model import AnswerValidationError, LocalModel
from app.qa import evidence_scope_issue, validate_answer
from app.retrieval import evidence_concepts, missing_numeric_outcomes, passage_spans, retrieve
from tools.evaluate_round5 import corpus


def test_necessity_has_one_interpretation_for_scope_and_answer_validation():
    question = "资料给出的故障与死锁需要哪些必要条件？"
    text = (
        "死锁的故障条件\n独占：一次只有一个使用者。\n"
        "等待：持有一个资源并等待另一个。\n"
        "如果这些条件的任何一个没有满足，死锁就不会产生。"
    )
    assert "必要条件" in evidence_concepts(question, [text])
    assert evidence_scope_issue(question, [{"text": text}]) is None
    assert validate_answer(
        {"insufficient": False, "claims": [{"source_id": 1, "text": text}]},
        [{"source_id": 1, "text": text}], question,
    )


def test_explicit_enumerated_definitions_are_checked_without_conjunction_ngrams():
    question = "缓存的命中、失效两种状态分别是什么意思？"
    text = "命中：已找到数据。失效：副本不能使用。"
    assert evidence_scope_issue(question, [{"text": text}]) is None
    for missing in ("命中：已找到数据。", "失效：副本不能使用。"):
        with pytest.raises(AnswerValidationError):
            validate_answer(
                {"insufficient": False, "claims": [{"source_id": 1, "text": missing}]},
                [{"source_id": 1, "text": missing}], question,
            )


@pytest.mark.parametrize("text", [
    "死锁条件的例子：如果这些条件都满足，死锁就会发生。",
    "死锁介绍：如果任一参数没有满足，程序不能完成绘图。",
    "资源独占是故障的充分条件。死锁还需要其他条件。",
])
def test_sufficiency_or_unrelated_counterfactual_does_not_prove_necessity(text):
    assert evidence_scope_issue("资料给出的死锁四个必要条件分别是什么？",
                                [{"text": text}])


def test_code_and_trace_rows_never_join_prose_across_removed_blocks():
    text = (
        "互斥锁用于独占访问。\n1    int count = 0;\n2    count = count + 1;\n"
        "表 3.1 线程追踪\n主程序 线程1 线程2\n运行\n等待线程1\n"
        "两个线程交替执行，最终结果依赖具体调度。\n"
    )
    spans = passage_spans(text)
    assert all("count" not in s["text"] and "等待线程1" not in s["text"] for s in spans)
    assert any("最终结果" in s["text"] for s in spans)
    assert all(text[s["offset"]:s["offset"] + len(s["text"])] == s["text"] for s in spans)
    assert not any("独占访问" in s["text"] and "最终结果" in s["text"] for s in spans)


def test_original_conditions_negations_and_numbers_remain_exact():
    text = "当缓存未命中时，读取后端，但不允许在验证前返回。\n若校验失败，结果为-7；成功时结果为19。\n"
    spans = passage_spans(text)
    for span in spans:
        assert text[span["offset"]:span["offset"] + len(span["text"])] == span["text"]
    source = {"source_id": 1, "text": spans[0]["text"]}
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [
            {"source_id": 1, "text": source["text"].replace("不允许", "允许")},
        ]}, [source])


def test_model_selection_limit_does_not_silently_trim_or_add_answers(monkeypatch):
    monkeypatch.setattr(LocalModel, "available", lambda self: None)
    monkeypatch.setattr(LocalModel, "request", lambda *a, **k: {
        "done": True, "response": '{"source_ids":[1,2,3,4,5,6,7,8,9]}',
    })
    sources = [{"source_id": i, "text": f"候选原文{i}。"} for i in range(1, 10)]
    with pytest.raises(AnswerValidationError):
        LocalModel().generate("问题", sources)


def test_reference_continuation_is_excluded_but_new_chapter_resumes(tmp_path):
    storage = corpus(tmp_path / "isolated")
    with storage.connect() as db:
        db.execute("DELETE FROM document_pages WHERE document_id='foundation'")
        for number, text in enumerate((
            "概念\n缓存保留数据副本。\n参考资料\n[A] 缓存旧文献。",
            "12 第1章\n[A] 缓存旧文献续页。",
            "第2章 缓存策略\n缓存策略包括替换与失效。",
        ), 1):
            db.execute(
                "INSERT INTO document_pages VALUES('foundation',?,'frozen-foundation','TEXT',?,'hash',NULL,'now')",
                (number, text),
            )
    sources = retrieve(storage, "evaluation", "缓存是什么？")
    assert sources["diagnostics"]["reference_tail_pages_excluded"] == 1
    assert any("替换与失效" in s["text"] for s in sources["sources"])
    assert all("旧文献" not in s["text"] for s in sources["sources"])


def test_numeric_example_filter_uses_question_input_not_stored_expected_answer(tmp_path):
    storage = corpus(tmp_path / "isolated")
    with storage.connect() as db:
        for number, text in ((1, "并发示例\n初始为84，计数器更新结果为85。"),
                             (2, "并发示例\n初始为23，计数器更新结果为24。")):
            db.execute(
                "UPDATE document_pages SET text=? WHERE document_id='foundation' AND page_number=?",
                (text, number),
            )
    sources = retrieve(storage, "evaluation", "计数器初始为84的示例结果是多少？")["sources"]
    assert sources and all("84" in s["text"] and s["page_number"] == 1 for s in sources)


def test_numeric_outcomes_require_explicit_roles_not_just_input_and_intermediate_value():
    question = "初始为84的并发例子中，错误结果和正确结果分别是多少？"
    intermediate = "初始值为84，某线程把寄存器加到85，然后发生中断。"
    assert set(missing_numeric_outcomes(question, [intermediate])) == {"正确结果", "错误结果"}
    with pytest.raises(AnswerValidationError, match="结果"):
        validate_answer(
            {"insufficient": False, "claims": [{"source_id": 1, "text": intermediate}]},
            [{"source_id": 1, "text": intermediate}], question,
        )
    result = "在这个并发例子中，初始值为84，但是结果为85。正确版本应该导致变量等于86。"
    assert missing_numeric_outcomes(question, [result]) == []
    assert validate_answer(
        {"insufficient": False, "claims": [{"source_id": 1, "text": result}]},
        [{"source_id": 1, "text": result}], question,
    )
