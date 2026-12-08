"""Bounded evidence-shape checks; these do not establish general entailment."""

import re


ANNOTATION = re.compile(r"(?<![\w@])@[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")
RELATION = re.compile(r"(?:一|多)对(?:一|多)")


def annotation_anchors(question):
    return tuple(dict.fromkeys(ANNOTATION.findall(question)))


def missing_annotations(question, texts):
    present = set().union(*(set(ANNOTATION.findall(text)) for text in texts))
    return [name for name in annotation_anchors(question) if name not in present]


def outline_passage(question, text):
    if re.search(r"目录|章节(?:列表|安排|结构)|课程大纲", question):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines and re.fullmatch(
        r"contents|table\s+of\s+contents|目\s*录|目", lines[0], re.I,
    ))


def heading_passage(text):
    compact = re.sub(r"\s+", "", text)
    return len(compact) < 25 and not re.search(
        r"[:：=<>]|是|指|为|有|不|能|需|应|可|共享|保留|拥有|管理|提供|等待|形成|"
        r"限制|执行|调用|返回|更新|采用|存储|创建|组成|实现|用于|加载|相同|等于|由|计算|包括|分为",
        compact,
    )


def requested_items(question):
    match = re.search(r"(?:哪些|什么)(配置文件|包)(?:[？?]|$)", question.strip())
    return match[1] if match else None


def item_list(question, text):
    """Recognize an explicit named list, not a generic mention of its topic."""
    target = requested_items(question)
    if not target:
        return False
    label = r"包(?:结构)?" if target == "包" else re.escape(target)
    compact = re.sub(r"\s+", "", text)
    return bool(re.search(
        label + r"[（(:：]([^。；;）)\n]*[、,，][^。；;）)\n]+)", compact,
    ))


def relation_request(question):
    return (len(annotation_anchors(question)) >= 2 and "分别" in question
            and "关系" in question)


def annotation_relation_clauses(question, text):
    if not relation_request(question):
        return {}
    compact = re.sub(r"\s+", "", text)
    result = {}
    for name in annotation_anchors(question):
        # Stop at the next annotation: a nearby other object's relation cannot
        # satisfy this key. Keep case and identifier boundaries intact.
        pattern = (re.escape(name) + r"(?![\w$])(?:注解)?"
                   r"(?P<clause>[（(:：][^@。；;]{1,80}|"
                   r"(?:实现|用于|用来|封装|表示)[^@。；;]{1,80})")
        clauses = [match["clause"] for match in re.finditer(pattern, compact)]
        supported = [clause for clause in clauses if RELATION.search(clause)]
        if supported:
            result[name] = supported
    return result


def missing_annotation_relations(question, texts):
    if not relation_request(question):
        return []
    present = set().union(*(set(annotation_relation_clauses(question, text)) for text in texts))
    return [name for name in annotation_anchors(question) if name not in present]


def evidence_preference(question, source):
    """Prefer explicit requested lists/relations among already validated excerpts."""
    if item_list(question, source["text"]):
        return 2
    clauses = annotation_relation_clauses(question, source["text"])
    if len(clauses) == len(annotation_anchors(question)) and clauses:
        verbs = [verb for verb in ("封装", "实现", "表示") if verb in question]
        direct = verbs and all(
            any(verb in clause for clause in values for verb in verbs)
            for values in clauses.values()
        )
        return 2 if direct else 1
    return 0
