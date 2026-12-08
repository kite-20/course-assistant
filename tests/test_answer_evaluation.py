from tools.evaluate_answer_revision import counts


def row(answerable, status, covered=False, outcome="extractive_answer"):
    return {"answerable": answerable, "answer_gold_covered": covered,
            "answer": {"status": status, "diagnostics": {"outcome": outcome}}}


def test_failures_and_uncovered_completions_are_not_counted_as_correct_refusals():
    result = counts([
        row(True, "COMPLETE", True),
        row(True, "COMPLETE", False),
        row(True, "INSUFFICIENT", False, "model_abstained"),
        row(True, "FAILED", False, "answer_validation_error"),
        row(False, "INSUFFICIENT", False, "retrieval_miss"),
        row(False, "FAILED", False, "model_service_error"),
        row(False, "COMPLETE", False),
    ])
    assert result["questions"] == 7
    assert result["positive_questions"] == 4
    assert result["gold_covered"] == 1
    assert result["positive_refused"] == 1
    assert result["negative_questions"] == 3
    assert result["negative_refused"] == 1
    assert result["negative_completed"] == 1
    assert result["status_counts"]["FAILED"] == 2


def test_empty_evaluation_does_not_invent_successes():
    result = counts([])
    assert result["questions"] == result["gold_covered"] == 0
    assert result["status_counts"] == {}
