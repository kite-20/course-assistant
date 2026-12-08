import copy

import pytest

from app.answer_evidence import heading_passage, missing_annotations, outline_passage
from app.local_model import AnswerValidationError
from app.qa import evidence_scope_issue, select_model_candidates, validate_answer
from app.rag.config import RagConfig
from app.rag.engine import HybridEngine
from tests.test_answer_revision import source


def answer(sources):
    return {"insufficient": False, "claims": [
        {"source_id": row["source_id"], "text": row["text"]} for row in sources
    ]}


@pytest.mark.parametrize("header", ["Contents", "TABLE OF CONTENTS", "目录", "目\n录", "目"])
def test_directory_cannot_answer_a_body_question_even_with_exact_quotes(header):
    sources = [source(1, header + "\n缓存的用途\n缓存的配置\n缓存的维护")]
    assert select_model_candidates("缓存的用途有哪些？", sources) == []
    with pytest.raises(AnswerValidationError, match="目录"):
        validate_answer(answer(sources), sources, "缓存的用途有哪些？")


def test_contents_mentioned_in_prose_and_explicit_outline_requests_are_retained():
    assert not outline_passage("文件是什么？", "文件的 contents 字段用于保存正文。")
    assert not outline_passage("课程目录有哪些章节？", "Contents\n缓存原理\n缓存配置")
    for text in ("线程共享地址空间。", "任务不能立即返回。", "设备管理需要同步。",
                 "更新调用返回结果。", "缓存采用分层存储。"):
        assert not heading_passage(text)


def test_explicit_list_beats_directory_and_generic_background_without_mutation():
    sources = [
        source(1, "Contents\n课程初始化环境\n课程服务配置\n课程运行检查", 1, 1),
        source(2, "课程环境搭建过程中需要先了解工程结构和服务配置。"),
        source(3, "课程环境搭建步骤\n创建包结构（api、logic、repository）。"),
    ]
    original = copy.deepcopy(sources)
    assert select_model_candidates("课程环境要求建立哪些包？", sources) == sources[2:]
    assert sources == original


def test_file_list_can_support_a_scoped_question_but_unrelated_list_cannot():
    question = "课程实验环境要求创建哪些配置文件？"
    valid = [source(1, "环境搭建步骤\n创建配置文件（core.xml、logging.properties）。")]
    assert validate_answer(answer(valid), valid, question)
    assert evidence_scope_issue(question, [source(2, "物品包括（纸张、笔墨）。")])


def test_annotation_scope_uses_case_and_complete_identifiers_not_title_context():
    question = "@Inject 按照什么进行依赖注入？"
    for text in ("@InjectExtra 用于按类型注入。", "@inject 用于按类型注入。",
                 "依赖注入有很多种方式，其中包含构造方法注入。"):
        row = source(1, text)
        row["context"] = "@Inject 按名称注入"
        with pytest.raises(AnswerValidationError, match="@Inject"):
            validate_answer(answer([row]), [row], question)
    assert missing_annotations(question, ["@Inject 用于按类型进行依赖注入。"]) == []


def test_separately_requested_relations_need_each_keys_value():
    question = "ORM 的 @Single 和 @Multiple 分别封装什么关系？"
    overview = source(1, "ORM 的 @Single 和 @Multiple 注解组合实现复杂关系配置。", 1, 1)
    complete = source(2, "@Single：实现一对一结果封装。\n@Multiple：实现一对多结果封装。")
    assert select_model_candidates(question, [overview, complete]) == [complete]
    with pytest.raises(AnswerValidationError, match="关系类型"):
        validate_answer(answer([overview]), [overview, complete], question)


def test_relation_cannot_be_borrowed_from_next_annotation_and_cross_page_union_is_valid():
    question = "@Single 和 @Multiple 分别封装什么关系？"
    partial = source(1, "@Single：用于配置子查询。\n@Multiple：实现一对多结果封装。")
    with pytest.raises(AnswerValidationError, match="@Single"):
        validate_answer(answer([partial]), [partial], question)
    sources = [source(2, "@Single：实现一对一结果封装。"),
               source(3, "@Multiple：实现一对多结果封装。")]
    assert select_model_candidates(question, sources) == sources
    assert len(validate_answer(answer(sources), sources, question)) == 2


def test_qa_search_reaches_body_beyond_outline_slots_and_caps_retained_sources():
    engine = HybridEngine.__new__(HybridEngine)
    engine.config = RagConfig(database_url="sqlite://")
    rows = [
        {**source(i, "Contents\n缓存原理\n缓存配置"), "dense_score": .7}
        for i in range(1, 8)
    ] + [
        {**source(i, "缓存用于保存临时数据，减少重复访问。"), "dense_score": .7}
        for i in range(8, 16)
    ]
    seen = []

    def search(*args, **kwargs):
        seen.append(kwargs)
        return {"sources": copy.deepcopy(rows), "diagnostics": {}}

    engine.search = search
    result = engine.retrieve_for_qa(None, "course", "缓存有什么作用？")
    assert seen == [{"top_k": 20}]
    assert [row["source_id"] for row in result["sources"]] == list(range(8, 14))
    assert result["diagnostics"]["qa_outline_filtered_ids"] == list(range(1, 8))
    assert result["diagnostics"]["qa_passages_after_gate"] == 6


def test_unrelated_annotation_cannot_consume_the_qa_candidate_limit():
    engine = HybridEngine.__new__(HybridEngine)
    engine.config = RagConfig(database_url="sqlite://")
    rows = [{**source(1, "@InjectExtra 用于按名称注入。"), "dense_score": .9},
            {**source(2, "@Inject 用于按类型进行依赖注入。"), "dense_score": .8}]
    engine.search = lambda *args, **kwargs: {"sources": rows, "diagnostics": {}}
    result = engine.retrieve_for_qa(None, "course", "@Inject 按照什么进行依赖注入？")
    assert result["sources"] == [{**rows[1], "qa_recall_tier": 0}]
    assert result["diagnostics"]["qa_annotation_filtered_ids"] == [1]


def test_expanded_recall_does_not_distract_from_validated_primary_evidence():
    primary = {**source(1, "缓存用于保存临时数据，减少重复访问。"), "qa_recall_tier": 0}
    expanded = {**source(9, "缓存可以配置容量和失效时间，也可以配置数据同步。"),
                "qa_recall_tier": 1}
    assert select_model_candidates("缓存有什么作用？", [primary, expanded]) == [primary]


def test_expanded_explicit_list_can_replace_a_generic_primary_passage():
    primary = {**source(1, "环境创建时需要配置文件，配置文件可以根据实际情况调整。"),
               "qa_recall_tier": 0}
    expanded = {**source(9, "环境创建步骤\n创建配置文件（core.xml、logging.properties）。"),
                "qa_recall_tier": 1}
    assert select_model_candidates("环境创建时需要哪些配置文件？",
                                   [primary, expanded]) == [expanded]
