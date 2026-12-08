"""Bounded local sentence retrieval, preserving complete facts and physical pages."""

import math
import re
import time

from .answer_requirements import (
    missing_requirements, only_behavior_requirements, requirement_hits,
)
from .search import REVISION_FIELDS
from .lexical_ranking import BM25Statistics, rank_candidates

MAX_SCANNED_CHARACTERS = 12_000_000
MAX_SOURCES = 6
MAX_PAGES = 4
MAX_CHARACTERS = 2400
MAX_PASSAGE = 600
FILLERS = (
    "请问", "请帮我", "帮我", "解释一下", "介绍一下", "讲解一下", "告诉我",
    "这份讲义", "讲义里", "讲义中", "资料里", "资料中", "根据资料", "根据讲义",
    "有哪些", "有什么", "是什么", "为什么", "怎么样", "怎么", "如何", "什么",
    "哪些", "区别", "不同", "联系", "以及", "之间", "一下", "是否", "能否",
    "有何", "分别", "多少", "多大", "应该", "怎样",
)
ENGLISH_STOPWORDS = {"what", "is", "are", "the", "a", "an", "how", "why", "and", "or",
                     "of", "in", "to", "between", "difference", "explain", "please"}
GRAM_STOPWORDS = {
    "的单", "的资", "的执", "里的", "中的", "时需", "需要", "同时", "具备", "运行",
    "负责", "单位和", "又保", "又有", "就能", "了吗", "谁也", "继续", "有关", "可以",
}

# An inspectable vocabulary, not embeddings or stored answers. Unknown subjects
# still use literal n-grams; expansion never invents evidence text.
CONCEPTS = {
    "进程": ("进程", "process"),
    "线程": ("线程", "thread"),
    "死锁": ("死锁", "互相卡住", "相互卡住"),
    "资源分配": ("资源分配", "分配资源", "管理资源"),
    "执行单元": ("执行单元", "执行单位", "执行的单位"),
    "单位": ("单位", "单元"),
    "共享": ("共享", "共同使用", "共用"),
    "保留": ("保留", "各自拥有", "各自保存"),
    "地址空间": ("地址空间",),
    "必要条件": ("必要条件", "同时具备", "需要满足"),
    "充分条件": ("充分条件",),
    "默认": ("默认", "缺省"),
    "大小": ("大小", "容量"),
    "概率": ("概率", "几率"),
    "算法": ("算法",),
    "时间复杂度": ("时间复杂度",),
    "性能": ("性能", "速度"),
    "同步": ("同步", "互斥原语"),
    "公平性": ("公平性", "公平", "最终获得锁", "最终获取锁", "饿死"),
    "加锁": ("加锁", "保护", "临界区周围"),
}
STOP_LINE = re.compile(
    r"^(?:知页\s*/|第[一二三四五六七八九十\d]+章\s*/|示例资料\s*[·/]|"
    r"第\s*\d+\s*页[：:]|本资料(?:包含|用于)|画出|尝试说明)"
)
FACT_CUE = re.compile(r"[:：=]|是|有|不|能|需|共享|保留|拥有|管理|提供|等待|形成|限制")
NUMERIC_OUTCOMES = {
    "正确结果": r"正确[^。！？]{0,80}(?:等于|为|是|得到|导致)[^。！？\d]{0,20}[+-]?\d+(?:\.\d+)?",
    "错误结果": r"(?:错误|实际|但是|但|却)[^。！？]{0,30}(?:结果|输出)[^。！？\d]{0,12}[+-]?\d+(?:\.\d+)?",
}


def numeric_outcomes(question):
    if not re.search(r"\d", question):
        return {}
    return {name: pattern for name, pattern in NUMERIC_OUTCOMES.items()
            if re.search(name[:2] + r"(?:的)?结果", question)}


def missing_numeric_outcomes(question, texts):
    compact = re.sub(r"\s+", "", "\n".join(texts))
    return [name for name, pattern in numeric_outcomes(question).items()
            if not re.search(pattern, compact)]


def question_concepts(question):
    folded = question.lower()
    return {
        name: variants for name, variants in CONCEPTS.items()
        if any(variant in folded for variant in variants)
    }


def concept_hits(text, concepts):
    folded = text.lower()
    return {name for name, variants in concepts.items() if any(v in folded for v in variants)}


def evidence_concepts(question, texts):
    """Use the same explicit evidence interpretation at every validation stage."""
    concepts = question_concepts(question)
    hits = set()
    for text in texts:
        hits.update(concept_hits(text, concepts))
        # A stated counterfactual can explicitly express necessity without
        # using the noun "necessary". Do not confuse it with sufficiency.
        compact = re.sub(r"\s+", "", text)
        if "必要条件" in concepts:
            subjects = set(concepts) & {"进程", "线程", "死锁"}
            for match in re.finditer(
                r"(?:如果|若)[^。！？]{0,24}(?:任一|任何一个|其中一个)"
                r"[^。！？]{0,8}(?:不成立|没有满足|不满足)"
                r"(?P<result>[^。！？]{0,16}(?:不会|不能|不可能)[^。！？]*)", compact,
            ):
                if not subjects or concept_hits(match["result"], concepts) & subjects:
                    hits.add("必要条件")
        # Explicitly implementing a lock with indivisible execution describes
        # a synchronization primitive even without the noun "synchronization".
        # Atomicity alone, or a failed attempt to implement a lock, is not enough.
        if "同步" in concepts:
            sentences = re.split(r"[。！？]", compact)
            atomic = any(
                re.search(r"原子(?:地|性地)?(?:[（(][^）)]{1,30}[）)])?执行", sentence)
                and not re.search(r"不|无法|未能|不能|能否|是否|[？?]", sentence)
                for sentence in sentences
            )
            lock = any(
                re.search(r"(?:可以|能够|能)?实现(?:一个|了)?(?:简单的|有效的)?(?:自旋锁|互斥锁)", sentence)
                and not re.search(r"不|无法|未能|不能|能否|是否|[？?]", sentence)
                for sentence in sentences
            )
            if atomic and lock:
                hits.add("同步")
    return hits


def missing_concepts(question, texts):
    return sorted(set(question_concepts(question)) - evidence_concepts(question, texts))


def definition_subjects(question):
    subjects = []
    for match in re.finditer(r"(?:^|[，,；;])([^，,；;？?]{2,40}?)是什么", question):
        if requested_list(match.group()):
            continue
        value = re.sub(r"^(?:请问|请解释)|分别$", "", match.group(1))
        value = re.sub(r"^(?:.+?中的|.+?里的)", "", value)
        if "、" in value:
            value = value.rsplit("的", 1)[-1]
            value = re.sub(r"[一二两三四五六七八九十\d]+种(?:状态|类型|情况)$", "", value)
        subjects.extend(part for part in re.split(r"[和与、]", value) if 2 <= len(part) <= 12)
    for match in re.finditer(r"(?:^|[，,；;])什么是([^，,；;？?]{2,12})", question):
        subjects.append(match.group(1))
    for pattern in (
        r"(?:^|[，,；;])([^，,；;？?]{2,40}?)(?:分别)?指什么",
        r"(?:^|[，,；;])([^，,；;？?]{2,40}?)(?:给出的|所给出的|的)(?:正式|非正式)?定义是什么",
    ):
        for match in re.finditer(pattern, question):
            value = re.sub(r"^(?:请问|请解释)", "", match[1])
            value = re.sub(r"^(?:资料|讲义|教材)(?:中|里|对|对于)", "", value)
            value = re.sub(r"(?:分别|缺陷)$", "", value)
            subjects.extend(part for part in re.split(r"[和与、]", value)
                            if 2 <= len(part) <= 12)
    # The original "是什么" match may have included the whole definition request.
    subjects = [s for s in subjects if not re.search(r"定义|给出", s)]
    subjects = [re.sub(r"(?<=\S)(?:在|于)[^，。！？]{1,20}(?:中|内|里)$", "", s)
                for s in subjects]
    subjects = [s for s in subjects if not re.search(r"(?:的例子|的示例)$", s)]
    return list(dict.fromkeys(subjects))


def defines(text, subject):
    value = re.sub(r"\s+", "", text)
    return bool(re.search(
        re.escape(subject) + r"(?:[（(][^）)]{1,60}[）)])?(?:通常|一般|主要|本质上|就|只)?"
        r"(?:是(?!否|什么|不是|可能)|指(?!令)|称为|[：:])",
        value,
    ) or re.search(r"(?:抽象|概念)[^。]{0,12}(?:就是|称为|所谓的)" + re.escape(subject), value)
        or re.search(
            re.escape(subject) + r"(?:缺陷)?(?:更正式的|的正式|的非正式|的)?定义"
            r"(?:非常简单[：:]|是(?!什么|否|不是|可能)|为(?!什么)|[：:])",
            value,
        ))


def comparison_subjects(question):
    match = re.search(r"(?:^|[，,])([^，,；;？?]{2,24}?)(?:有何不同|有什么区别|有什么不同|的区别)", question)
    if not match:
        return []
    parts = re.split(r"[和与、]", match.group(1))
    # Relative descriptions ("负责...的单位") are checked through the concept
    # aliases, not mistaken for literal subject names in a definition.
    return parts if (len(parts) >= 2 and all(
        2 <= len(p) <= 12 and not re.search(r"的|负责|运行", p) for p in parts
    )) else []


def describes(text, subject):
    text = re.sub(r"\s+", "", text)
    return bool(re.search(
        re.escape(subject) + r"(?:[（(][^）)]{1,60}[）)])?(?:通常|一般|主要|各自)?"
        r"(?:是|有|拥有|共享|保留|负责|作为|[：:])", text,
    ))


def requested_list(question):
    match = re.search(r"(?:哪些|[一二两三四五六七八九十\d]+个)(?:必要)?(条件|步骤|要点|特征|原因)", question)
    return match.group(1) if match else None


def is_list_source(source, focus):
    return bool(focus and focus in source.get("context", "") + source["text"]
                and len(re.findall(r"(?:^|\n)\s*[^\n。]{1,60}[：:]", source["text"])) >= 2)


def query_terms(question):
    value = question.lower()
    for filler in sorted(set(FILLERS), key=len, reverse=True):
        value = value.replace(filler, " ")
    # Do not delete individual characters: 中断、对称、有序 are content words.
    segments = re.findall(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_+-]*", value)
    terms = {}
    for segment in segments:
        if segment in ENGLISH_STOPWORDS or len(segment) < 2:
            continue
        if not re.search(r"[\u3400-\u9fff]", segment):
            terms[segment] = 1.5
            continue
        for size, weight in ((2, 1.0), (3, 1.4), (4, 1.7)):
            for start in range(len(segment) - size + 1):
                term = segment[start:start + size]
                if term not in GRAM_STOPWORDS:
                    terms[term] = weight
        if len(segment) <= 12 and segment not in GRAM_STOPWORDS:
            terms[segment] = max(terms.get(segment, 0), 2.0)
    for variants in question_concepts(question).values():
        for variant in variants:
            terms[variant] = 2.5
    return dict(list(terms.items())[:160])


def passage_spans(text):
    """Yield exact slices; join wrapped sentences and adjacent list entries."""
    pending = None
    heading, page_heading = "", ""
    passages = []
    boundary = True
    table = False

    def labelled(value):
        match = re.match(r"^([^。；，,：:\n]{1,60})[：:]", value.strip())
        if not match:
            return False
        name = re.sub(r"[（(][^）)]*[）)]", "", match[1]).strip()
        return len(name) <= 12 and not re.search(r"[的了这说是章]|问题|标准|首先|下一个|最后", name)

    def flush(separate=False):
        nonlocal pending, boundary
        if pending is None:
            boundary = boundary or separate
            return
        start, last = pending
        while last > start and text[last - 1].isspace():
            last -= 1
        value = text[start:last]
        context = " / ".join(dict.fromkeys(v for v in (page_heading, heading) if v))
        if len(value) >= 6:
            passage = {"text": value, "offset": start, "context": context}
            previous = passages[-1] if passages else None
            list_continuation = previous and labelled(previous["text"])
            if (previous and not boundary and previous["context"] == context
                    and (list_continuation or labelled(value) == labelled(previous["text"]))
                    and not text[previous["offset"] + len(previous["text"]):start].strip()
                    and last - previous["offset"] <= (MAX_PASSAGE if list_continuation else 360)):
                previous["text"] = text[previous["offset"]:last]
            else:
                passages.append(passage)
            boundary = separate
        pending = None

    for line_index, match in enumerate(re.finditer(r"[^\n]*\n|[^\n]+$", text)):
        raw = match.group()
        line = raw.strip()
        start = match.start() + len(raw) - len(raw.lstrip())
        end = match.start() + len(raw.rstrip())
        if not line or re.fullmatch(r"\d{1,4}", line) or STOP_LINE.search(line):
            flush(separate=True)
            continue
        if re.match(r"^第第\s*\d+\s*章章", line):
            flush(separate=True)
            continue
        # Code/table content is not prose. Keep surrounding prose as exact,
        # separate slices, so deleting a code block cannot join two conditions.
        if re.match(r"^(?:表|图)\s*\d+[.．]\d+", line):
            flush(separate=True)
            table = line.startswith("表")
            continue
        if re.match(
            r"^(?:\d+\s+)?(?:#include|//|/\*|[{};]|"
            r"(?:typedef|struct|enum|int|void|char|return)\b|"
            r"[A-Za-z_]\w*(?:->\w+)?\s*(?:\(|=))", line,
        ) and not re.search(r"[\u3400-\u9fff]{4}", line):
            flush(separate=True)
            continue
        if table:
            if len(line) < 12 or not re.search(r"[。；，,？?]", line):
                flush(separate=True)
                continue
            table = False
        if line_index < 3 and re.fullmatch(r"(?:课后)?(?:问题|习题|练习)\s+\d+", line):
            flush(separate=True)
            break
        if (line_index < 3 and (re.match(r"^\d+\s+第\s*\d+\s*章", line)
                               or re.search(r"\s\d{2,4}$", line))):
            flush(separate=True)
            continue
        if re.fullmatch(r"(?:课后)?(?:习题|练习|问题)|参考(?:资料|文献)|思考题|复习任务", line):
            flush(separate=True)
            break
        if line.endswith(("？", "?")) or line in {"思考题", "复习任务"}:
            # A question embedded in a wrapped paragraph is not a heading.
            if pending is not None:
                pending = pending[0], end
            flush(separate=True)
            continue
        numbered_heading = bool(re.match(r"^\d+\.\d+\s+\D", line) and len(line) < 65)
        if numbered_heading or (pending is None and len(line) <= 20 and not re.search(r"[。；，,]$", line)
                and not FACT_CUE.search(line) and not re.match(r"^(?:在|当|若|只有|对于)", line)):
            flush(separate=True)
            heading = line
            if not page_heading:
                page_heading = line
            continue
        # Never cut a leading condition or negation to make a fixed window fit.
        pieces = re.finditer(r"[^。！？]+[。！？]?|[。！？]", text[start:end])
        for piece in pieces:
            piece_start, piece_end = start + piece.start(), start + piece.end()
            if pending is None:
                pending = piece_start, piece_end
            else:
                pending = pending[0], piece_end
            if text[piece_end - 1] in "。！？":
                flush()
        if (pending is not None and labelled(line) and not line.endswith(("，", ",", "：", ":"))
                and not re.search(r"[（(][^）)]*$", line) and len(line) <= 20):
            flush(separate=True)
    flush()
    return passages


def evidence_paragraphs(text):
    yield from (passage["text"] for passage in passage_spans(text))


def retrieve(storage, course_id, question, mode="baseline"):
    if mode not in {"baseline", "score", "bm25", "hybrid"}:
        raise ValueError("未知检索模式。")
    terms = query_terms(question)
    concepts = question_concepts(question)
    definitions, list_focus = definition_subjects(question), requested_list(question)
    comparisons = comparison_subjects(question)
    bm25_query = question
    for filler in sorted(set(FILLERS), key=len, reverse=True):
        bm25_query = bm25_query.replace(filler, " ")
    bm25 = BM25Statistics(bm25_query) if mode != "baseline" else None
    deadline = time.monotonic() + 8
    with storage.connect() as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
        documents = [dict(row) for row in db.execute(
            """SELECT d.* FROM documents d JOIN courses c ON c.id=d.course_id
               WHERE c.id=? AND c.owner_id='local' ORDER BY d.id""", (course_id,),
        )]
        coverage = {
            "documents": len(documents),
            "not_started": sum(d["status"] == "READY" and d["text_status"] == "NOT_STARTED" for d in documents),
            "processing": sum(d["status"] in {"QUEUED", "PROCESSING"} or d["text_status"] in {"QUEUED", "PROCESSING"} for d in documents),
            "failed": sum(d["status"] == "FAILED" or d["text_status"] == "FAILED" or d["text_failed_pages"] > 0 for d in documents),
            "no_text": sum(d["text_status"] == "NO_TEXT" for d in documents),
            "empty_pages": sum(d["text_empty_pages"] for d in documents),
            "searchable_pages": 0,
        }
        rows = db.execute(
            """SELECT d.id AS document_id,d.name AS filename,d.page_count,p.page_number,
               p.run_id,p.text_hash,p.text
               FROM document_pages p JOIN documents d ON d.id=p.document_id AND d.text_run_id=p.run_id
               JOIN courses c ON c.id=d.course_id
               WHERE c.id=? AND c.owner_id='local' AND d.status='READY'
                 AND d.text_status IN ('COMPLETE','PARTIAL') AND p.status='TEXT'
               ORDER BY d.id,p.page_number""", (course_id,),
        )
        candidates, scanned, oversized = [], 0, 0
        reference_documents = set()
        reference_pages = 0
        frequencies = {term: 0 for term in terms}
        population = 0
        for row in rows:
            coverage["searchable_pages"] += 1
            scanned += len(row["text"])
            if scanned > MAX_SCANNED_CHARACTERS or time.monotonic() > deadline:
                raise ValueError("当前课程文字量超过本版问答检索预算，请将资料分到更小的课程后重试。")
            # A standalone section heading starts the reference tail. A running
            # page header such as "参考资料 233" does not suppress real prose.
            if row["document_id"] in reference_documents:
                if re.search(
                    r"(?m)^\s*(?:第\s*[一二两三四五六七八九十\d]+\s*章|"
                    r"第第\s*\d+\s*章章|\d+\.\d+\s+[\u3400-\u9fff])", row["text"],
                ):
                    reference_documents.remove(row["document_id"])
                else:
                    reference_pages += 1
                    continue
            if re.search(r"(?m)^\s*参考(?:资料|文献)\s*$", row["text"]):
                reference_documents.add(row["document_id"])
            passages = passage_spans(row["text"])
            for index, passage in enumerate(passages):
                if time.monotonic() > deadline:
                    raise ValueError("本次问答检索超时，请缩小课程资料范围后重试。")
                # A result paragraph can refer back to the immediately preceding
                # subject. Retain both complete paragraphs as one exact slice,
                # within the unchanged passage budget; never invent that subject.
                if index and numeric_outcomes(question) and not missing_numeric_outcomes(
                    question, [passage["text"]],
                ):
                    previous = passages[index - 1]
                    missing = set(missing_concepts(question, [passage["text"]]))
                    end = passage["offset"] + len(passage["text"])
                    gap = row["text"][previous["offset"] + len(previous["text"]):passage["offset"]]
                    if (missing and concept_hits(previous["text"], concepts) & missing
                            and not gap.strip() and end - previous["offset"] <= MAX_PASSAGE):
                        passage = {**passage, "offset": previous["offset"],
                                   "text": row["text"][previous["offset"]:end]}
                if len(passage["text"]) > MAX_PASSAGE:
                    oversized += 1
                    continue
                population += 1
                counts = bm25.add(passage["text"]) if bm25 else None
                body = re.sub(r"\s+", "", passage["text"]).lower()
                context = re.sub(r"\s+", "", passage["context"]).lower()
                matches = {term: body.count(term) + 0.3 * context.count(term)
                           for term in terms if term in body or term in context}
                for term in matches:
                    frequencies[term] += 1
                body_match = any(term in body for term in terms)
                contextual_list = bool(re.search(r"(?:^|\n)[^\n。]{1,15}[：:]", passage["text"]))
                if not matches or (not body_match and not contextual_list):
                    continue
                source = {key: row[key] for key in
                          ("document_id", "filename", "page_count", "page_number", "run_id", "text_hash")}
                source.update(passage, matches=matches)
                if bm25:
                    source["bm25_counts"] = counts
                candidates.append(source)
                if len(candidates) > 20_000:
                    raise ValueError("当前课程匹配段落过多，请缩小课程范围后重试；本次未截断资料。")
        behavior_sources = [c for c in candidates if requirement_hits(question, c["text"])]
        # A definition and a requested list are distinct parts of a question.
        # Keep their union for compound questions; never replace a missing
        # definition with a paragraph that merely mentions the same subject.
        facets = set(concepts) & {
            "单位", "共享", "保留", "地址空间", "默认", "大小", "概率", "算法", "性能", "时间复杂度",
            "资源分配", "执行单元",
        }
        focused = [
            candidate for candidate in candidates
            if any(defines(candidate["text"], subject) for subject in definitions)
            or is_list_source(candidate, list_focus)
            or (bool(facets) and
                len(concept_hits(candidate["text"], concepts) & facets) >= min(2, len(facets)))
        ]
        if focused and (definitions or comparisons or list_focus or len(facets) >= 2) and not re.search(
            r"[，,；;].*(?:怎样|如何|怎么)", question,
        ):
            candidates = focused
        subjects = set(concepts) & {"进程", "线程", "死锁"}
        if subjects and not re.search(r"\d", question):
            candidates = [c for c in candidates
                          if concept_hits(c["text"] + c["context"], concepts) & subjects]
        # Narrow an explicitly named algorithm or numeric example only when
        # that literal anchor actually occurs in the candidate prose. No gold
        # answers, expected output values or document IDs enter this decision.
        anchors = [term for term in terms if len(term) >= 3 and term.endswith(("锁", "指令"))
                   and not term.startswith(("评价", "评估", "介绍", "使用", "获得", "获取",
                                            "竞争", "持有", "释放", "等待"))
                   and any(term in re.sub(r"\s+", "", c["text"] + c["context"])
                           for c in candidates)]
        anchors = [a for a in anchors if not any(a != b and a in b for b in anchors)]
        complementary = set()
        if anchors:
            anchored = [c for c in candidates
                        if any(a in re.sub(r"\s+", "", c["text"] + c["context"]) for a in anchors)]
            missing = set(missing_concepts(question, [c["text"] for c in anchored]))
            anchor_pages = {(c["document_id"], c["page_number"]) for c in anchored}
            complements = [
                c for c in candidates if c not in anchored
                and (c["document_id"], c["page_number"]) in anchor_pages
                and concept_hits(c["text"], concepts) & missing
            ]
            complementary = {(c["document_id"], c["page_number"], c["offset"]) for c in complements}
            candidates = anchored + complements
        example_numbers = (re.findall(r"\d{2,}(?:\.\d+)?", question)
                           if re.search(r"初始|例子|示例", question) else [])
        if example_numbers:
            numeric = [c for c in candidates if all(
                re.search(r"(?<![\d.])" + re.escape(number) + r"(?![\d.])", c["text"])
                for number in example_numbers
            )]
            if numeric:
                candidates = numeric
        # Direct behavior evidence must survive generic subject/algorithm filters.
        # Keep partial evidence as a union; never infer or insert missing facts.
        existing = {(c["document_id"], c["page_number"], c["offset"]) for c in candidates}
        candidates.extend(c for c in behavior_sources
                          if (c["document_id"], c["page_number"], c["offset"]) not in existing)
        if (only_behavior_requirements(question) and behavior_sources
                and not missing_requirements(question, [c["text"] for c in behavior_sources])):
            candidates = behavior_sources
        if numeric_outcomes(question) and not re.search(
            r"为什么|为何|原因|如何|怎样|怎么|步骤|过程|证明", question,
        ):
            direct_results = [c for c in candidates
                              if not missing_numeric_outcomes(question, [c["text"]])]
            if direct_results:
                candidates = direct_results
        for candidate in candidates:
            if time.monotonic() > deadline:
                raise ValueError("本次问答检索超时，请缩小课程资料范围后重试。")
            length = len(candidate["text"])
            candidate["score"] = sum(
                terms[term] * math.log(1 + (population + 0.5) / (frequencies[term] + 0.5))
                * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * length / 100))
                for term, count in candidate["matches"].items()
            )
            candidate["concepts"] = concept_hits(candidate["text"] + candidate["context"], concepts)
            candidate["score"] += 50 * sum(defines(candidate["text"], subject) for subject in definitions)
            candidate["score"] += 10 * sum(describes(candidate["text"], subject) for subject in comparisons)
            if re.search(r"属于|组成|部分", question) and re.search(
                r"(?:是|属于)[^。！？]{0,20}(?:一部分|组成部分)", candidate["text"],
            ):
                candidate["score"] += 20
            if ("地址空间" in concepts and re.search(r"同一|之间.*使用", question)
                    and re.search(
                        r"(?:共享|共用|各自|独立|私有)[^。！？]{0,8}地址空间|"
                        r"地址空间[^。！？]{0,12}(?:共享|共用|各自|独立|私有)",
                        re.sub(r"\s+", "", candidate["text"]),
                    )):
                candidate["score"] += 25
            if re.search(r"评价|评估|衡量", question) and re.search(
                r"(?:第一|第二|第三|最后)是", candidate["text"],
            ):
                candidate["score"] += 20
            # Numeric examples need the requested starting value, not just the
            # ubiquitous topic word. This does not infer any requested result.
            numbers = re.findall(r"\d+(?:\.\d+)*", question)
            candidate["score"] += 12 * sum(
                bool(re.search(r"(?<!\d)" + re.escape(number) + r"(?!\d)", candidate["text"]))
                for number in numbers
            )
            if is_list_source(candidate, list_focus):
                candidate["score"] += 20
            if numeric_outcomes(question) and not missing_numeric_outcomes(question, [candidate["text"]]):
                candidate["score"] += 60
            candidate["score"] += 45 * len(requirement_hits(question, candidate["text"]))
            if (candidate["document_id"], candidate["page_number"], candidate["offset"]) in complementary:
                candidate["score"] += 20
        candidate_pool = len(candidates)
        if candidates and mode == "baseline":
            floor = max(c["score"] for c in candidates) * 0.35
            candidates = [c for c in candidates if c["score"] >= floor]
        if bm25:
            candidates = rank_candidates(candidates, bm25, mode)
        # Cover different question aspects rather than requiring every single
        # page to match the entire question.
        sources, pages, seen_concepts, seen_terms = [], set(), set(), set()
        characters = 0
        while candidates and len(sources) < MAX_SOURCES:
            if time.monotonic() > deadline:
                raise ValueError("本次问答检索超时，请缩小课程资料范围后重试。")
            candidate = candidates[0] if bm25 else max(candidates, key=lambda c: (
                c["score"] + 7 * len(c["concepts"] - seen_concepts)
                + 1.5 * len(set(c["matches"]) - seen_terms)
            ))
            candidates.remove(candidate)
            key = candidate["document_id"], candidate["page_number"]
            if ((key not in pages and len(pages) >= MAX_PAGES)
                    or characters + len(candidate["text"]) > MAX_CHARACTERS):
                continue
            seen_terms.update(candidate.pop("matches"))
            seen_concepts.update(candidate.pop("concepts"))
            candidate.pop("score")
            candidate["source_id"] = len(sources) + 1
            sources.append(candidate)
            pages.add(key)
            characters += len(candidate["text"])
        return {
            "sources": sources,
            "coverage": coverage,
            "diagnostics": {
                "retriever": "local-ngrams-context-v2" if mode == "baseline"
                else "prefiltered-ngrams-score-v1" if mode == "score"
                else "prefiltered-bm25-v1" if mode == "bm25"
                else "prefiltered-ngrams-bm25-rrf-v1",
                **({"candidate_pool": candidate_pool, "bm25_population": bm25.population,
                    "bm25_tokens": bm25.total_length, "experimental": True} if bm25 else {}),
                "concepts": sorted(concepts),
                "missing_concepts": missing_concepts(
                    question, [s["text"] + s.get("context", "") for s in sources]),
                "missing_requirements": missing_requirements(question, [s["text"] for s in sources]),
                "oversized_passages": oversized,
                "reference_tail_pages_excluded": reference_pages,
                "passages": len(sources),
                "pages": len(pages),
            },
            "revision": [[document[field] for field in REVISION_FIELDS] for document in documents],
        }
