import copy

import pytest

from app.local_model import AnswerValidationError
from app.qa import evidence_scope_issue, select_model_candidates, validate_answer
from app.rag.config import RagConfig
from app.rag.engine import HybridEngine
from app.retrieval import definition_subjects


def source(identity, text, dense=2, sparse=2):
    return {"source_id": identity, "text": text, "context": "",
            "ranking": {"dense_rank": dense, "bm25_rank": sparse}}


def test_consensus_candidate_requires_individual_question_coverage():
    sources = [source(7, "缓存是暂时保存数据的存储区域，可用于减少重复读取。", 1, 1),
               source(12, "缓存的实现方式有许多种，需要根据具体场景进行选择。")]
    original = copy.deepcopy(sources)
    assert select_model_candidates("缓存是什么？", sources) == sources[:1]
    assert sources == original


def test_compound_question_keeps_complementary_sources():
    sources = [source(7, "进程通常是操作系统分配和管理资源的基本单位。", 1, 1),
               source(12, "线程是进程中的执行单元。")]
    assert select_model_candidates("进程和线程是什么？", sources) == sources


def test_default_question_cannot_narrow_to_a_nondefault_configuration():
    sources = [source(7, "线程的栈大小可以由调用方在创建线程时自行配置。", 1, 1),
               source(12, "线程的默认栈大小是1MB，可以通过参数进行调整。")]
    assert select_model_candidates("线程的默认栈大小是多少？", sources) == sources[1:]


def test_title_is_removed_when_a_substantive_candidate_exists():
    sources = [source(7, "课程成绩", 1, 1),
               source(12, "课程成绩由日常考勤、平时测验和期末考试三个部分组成。")]
    assert select_model_candidates("课程成绩由什么组成？", sources) == sources[1:]


@pytest.mark.parametrize("question", [
    "教材里的中断原因中，程序性事故的例子是什么？",
    "程序性事故的示例是什么？",
])
def test_examples_are_not_treated_as_definitions(question):
    assert definition_subjects(question) == []
    sources = [source(1, "程序性事故：如计算中出现除数为0。")]
    assert validate_answer({"insufficient": False, "claims": [{
        "source_id": 1, "text": sources[0]["text"],
    }]}, sources, question)


def test_formula_subject_is_not_drowned_by_course_context_words():
    assert evidence_scope_issue("这门计算机原理课程的总分如何计算？", [
        {"text": "总分=实验分*40%+考试分*60%"},
    ]) is None
    assert evidence_scope_issue("这门计算机原理课程的总分如何计算？", [
        {"text": "实验分=出勤分*40%+测验分*60%"},
    ])


def test_usefulness_question_does_not_require_a_causal_connector():
    assert evidence_scope_issue("Archive 标签为什么有用？", [
        {"text": "Archive标签用于加载外部文件并保存归档数据。"},
    ]) is None
    assert evidence_scope_issue("为什么Archive标签可以避免死锁？", [
        {"text": "Archive标签用于加载外部文件并保存归档数据。"},
    ])


def test_original_definition_and_negation_guards_remain_active():
    sources = [source(1, "缓存可以保留临时数据。")]
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [{
            "source_id": 1, "text": sources[0]["text"],
        }]}, sources, "缓存是什么？")
    with pytest.raises(AnswerValidationError):
        validate_answer({"insufficient": False, "claims": [{
            "source_id": 1, "text": "缓存不可以保留临时数据。",
        }]}, sources, "缓存可以保留临时数据吗？")


def candidate(identity, text, dense, rank):
    return {"source_id": identity, "text": text, "context": "",
            "dense_score": dense, "ranking": {"bm25_rank": rank}}


def test_lexical_rescue_requires_body_support_rank_and_similarity_floor():
    engine = HybridEngine.__new__(HybridEngine)
    engine.config = RagConfig(database_url="sqlite://")
    rows = [
        candidate(1, "课程总成绩由平时成绩和期末成绩计算。", .46, 1),
        candidate(2, "课程总成绩由平时成绩和期末成绩计算。", .10, 1),
        candidate(3, "课程总成绩由平时成绩和期末成绩计算。", .46, 9),
        candidate(4, "课程介绍", .46, 1),
        candidate(5, "操作系统管理处理器、内存与设备。", .60, None),
    ]
    rows[3]["context"] = rows[0]["text"]
    engine.search = lambda *args, **kwargs: {
        "sources": copy.deepcopy(rows), "diagnostics": {},
    }
    result = engine.retrieve_for_qa(None, "course", "课程总成绩由平时成绩和期末成绩怎样计算？")
    assert [s["source_id"] for s in result["sources"]] == [1, 5]
    assert result["diagnostics"]["qa_lexical_rescued_ids"] == [1]
    assert result["diagnostics"]["qa_passages_after_gate"] == 2


def test_no_lexical_rescue_for_unknown_query():
    engine = HybridEngine.__new__(HybridEngine)
    engine.config = RagConfig(database_url="sqlite://")
    engine.search = lambda *args, **kwargs: {
        "sources": [candidate(1, "操作系统管理内存和进程。", .45, 1)],
        "diagnostics": {},
    }
    assert not engine.retrieve_for_qa(None, "course", "如何制作草莓蛋糕？")["sources"]
