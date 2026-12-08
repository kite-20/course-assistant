"""Persistent single-turn answers with validated evidence and live source-version checks."""

import json
import logging
import re
import sqlite3
import threading
import uuid

from .answer_evidence import (
    evidence_preference, heading_passage, item_list, missing_annotation_relations,
    missing_annotations, outline_passage, relation_request,
)
from .answer_requirements import (
    missing_requirements, question_requirements, requirement_hits,
)
from .local_model import AnswerValidationError, LocalModel, MODEL, ModelError
from .retrieval import (
    comparison_subjects, concept_hits, defines, definition_subjects, describes, evidence_concepts,
    is_list_source, missing_concepts, missing_numeric_outcomes, query_terms, question_concepts,
    requested_list, retrieve,
)
from .storage import utc_now

logger = logging.getLogger(__name__)
ACTIVE = ("QUEUED", "RETRIEVING", "ANSWERING")
INSUFFICIENT = "当前课程资料中没有找到足以回答这个问题的依据。请补充相关文字版资料，或把问题限定到讲义已有内容。"


class QueueFull(Exception):
    pass


def dumps(value):
    return json.dumps(value, ensure_ascii=False)


def normalized(text):
    return re.sub(r"[\s，。！？；：、,.!?;:]", "", text)


def exact_key(text):
    # Preserve punctuation and case, including decimal points and formula signs.
    return re.sub(r"\s+", "", text).rstrip("。")


def evidence_scope_issue(question, sources):
    """Conservative refusal rules for tasks an excerpt selector cannot prove."""
    texts = [s["text"] for s in sources]
    full_text = re.sub(r"\s+", "", "\n".join(texts))
    absent_annotations = missing_annotations(question, texts)
    if absent_annotations:
        return ("候选原文未直接涉及问题指定的“" + "、".join(absent_annotations)
                + "”，其他注解或标题背景不能代替所问对象。")
    absent_relations = missing_annotation_relations(question, texts)
    if absent_relations:
        return ("候选原文未分别说明“" + "、".join(absent_relations)
                + "”对应的关系类型，仅列出名称或配置用法不能答全此问题。")
    absent_outcomes = missing_numeric_outcomes(question, texts)
    if absent_outcomes:
        return ("当前原文未直接给出所问的“" + "、".join(absent_outcomes)
                + "”数值，不能用初始值、执行过程或其他例题代替最终结果。")
    absent_behaviors = missing_requirements(question, texts)
    if absent_behaviors:
        return ("候选原文未直接说明所问的“" + "、".join(absent_behaviors)
                + "”，依据不足。相关主题、另一条件或另一操作的描述不能代替对应行为。")
    comparison = re.search(
        r"(?:^|[，,])([^，,；;？?]{2,30}?)(?:有啥区别|有何不同|有什么区别|有什么不同|的区别)",
        question,
    )
    if comparison:
        parts = re.split(r"[和与、]", comparison.group(1))
        if len(parts) >= 2:
            for part in parts:
                concepts = question_concepts(part)
                distinct = set(concepts) - {"单位"}
                if part not in full_text and not (
                    distinct and concept_hits(full_text, concepts) & distinct
                ):
                    return (
                        f"问题中的“{part}”无法与讲义术语可靠对应。虽然找到了候选材料，"
                        "当前依据仍不足，请改用讲义中的具体概念再问；本次未调用模型。"
                    )
    purpose = bool(re.search(r"为什么有用[？?]?$", question))
    causal = not purpose and bool(re.search(r"为什么|为何|原因(?:是什么|在于)|怎么会", question))
    advice = bool(re.search(
        r"应该|应当|优先|建议|怎么办|(?:如何|怎么)(?:避免|解除|解决|处理|做)", question,
    ))
    if causal or advice:
        actions = {
            "唤醒": ("唤醒",),
            "终止进程": ("杀掉", "终止", "结束进程"),
            "重启": ("重启", "重新启动"),
            "避免": ("避免", "预防"),
            "解除": ("解除", "消除"),
            "解决": ("解决",),
        }
        missing = [name for name, aliases in actions.items()
                   if any(a in question for a in aliases) and not any(a in full_text for a in aliases)]
        if missing:
            return (
                "找到了主题相关材料，但原文未直接支持问题中的“" + "、".join(missing)
                + "”做法或效果，依据不足。不能沿用问题的前提推断结论；本次未调用模型。"
            )
        if causal and not any(re.search(r"因为|由于|原因在于|原因是|因此|从而|所以|导致", text) for text in texts):
            return (
                "找到了主题相关材料，但候选原文没有直接说明所问的因果关系。"
                "当前摘录模式无法可靠推导原因，依据不足；可查看原文核对，本次未调用模型。"
            )
        if advice and not any(re.search(r"建议|应当|应该|优先|步骤|方法|措施", text) for text in texts):
            return (
                "找到了主题相关材料，但候选原文没有直接给出所问的操作建议。"
                "当前依据不足，不能把概念介绍当作处理方案；本次未调用模型。"
            )
    # Explicit product versions cannot be answered by an unversioned description.
    for version in re.findall(r"[a-zA-Z][a-zA-Z_-]*\s*\d+(?:\.\d+)*", question):
        version_key = re.sub(r"\s+", "", version).lower()
        if not re.search(r"(?<![a-z0-9_.-])" + re.escape(version_key) + r"(?![a-z0-9_.-])",
                         full_text.lower()):
            return f"候选原文没有明确涉及“{version}”这一版本，依据不足。请查看资料范围后重试。"
    if all(value in question for value in ("旧值", "新值")):
        absent = [value for value in ("旧值", "新值") if value not in full_text]
        if absent:
            return "选出的原文未说明“" + "、".join(absent) + "”的处理，当前依据不足，不能只用指令名称代替具体行为。"
    terms = {term: weight for term, weight in query_terms(question).items()
             if len(term) == 2 or re.search(r"[a-z0-9]", term)}
    concepts = question_concepts(question)
    coverage_text = full_text + "".join(s.get("context", "") for s in sources)
    mapped_concepts = evidence_concepts(
        question, [s["text"] + s.get("context", "") for s in sources],
    )
    total = sum(terms.values())
    hits = sum(weight for term, weight in terms.items() if term in coverage_text.lower())
    mapped_question = len(concepts) >= 2 and not (set(concepts) - mapped_concepts)
    definitions = definition_subjects(question)
    explicit_definitions = bool(definitions) and not missing_concepts(question, texts) and all(
        any(defines(text, subject) for text in texts) for subject in definitions
    )
    chunks = re.split(r"[的和与、，,？?在]", question.lower())
    phrases = [term for term in query_terms(question)
               if len(term) >= 3 and any(term in chunk for chunk in chunks)]
    phrase_hit = any(term in coverage_text.lower() for term in phrases)
    formula = re.search(r"([^，,？?]{2,30}?)(?:如何|怎么|怎样)计算", question)
    formula_supported = False
    if formula:
        subject = formula[1].rsplit("的", 1)[-1]
        formula_supported = 2 <= len(subject) <= 12 and bool(re.search(
            re.escape(subject) + r"(?:=|等于)[^。！？\n]{3,}",
            full_text,
        ))
    example = re.search(r"([^，,？?]{2,20})的(?:例子|示例)是什么", question)
    example_supported = bool(example and re.search(
        re.escape(example[1]) + r"[:：](?:例如|比如|如)[^。！？]{2,}", full_text,
    ))
    structured_support = (
        any(item_list(question, text) for text in texts)
        or (relation_request(question) and not absent_relations)
    )
    if (total and (hits / total < 0.30 or (phrases and not phrase_hit))
            and not (mapped_question or explicit_definitions or formula_supported
                     or example_supported or structured_support)):
        return (
            "候选原文与问题的关键内容对应不足，不能仅凭少数相同词作为答案。"
            "当前依据不足，请使用讲义中的具体术语提问。"
        )
    if "公平性" in question_concepts(question) and not re.search(r"公平|饿死", full_text):
        return "候选原文没有直接说明公平性或饥饿问题，互斥并不能证明公平，当前依据不足。"
    return None


def validate_answer(answer, sources, question=None):
    if not isinstance(answer, dict) or type(answer.get("insufficient")) is not bool:
        raise AnswerValidationError("回答校验失败：模型返回的回答格式不完整，请重试。")
    if answer["insufficient"]:
        if answer.get("claims"):
            raise AnswerValidationError("回答校验失败：模型的拒答标记与回答内容矛盾，请重试。")
        return []
    claims = answer.get("claims")
    if not isinstance(claims, list) or not 1 <= len(claims) <= 12:
        raise AnswerValidationError("回答校验失败：模型没有提供可核对的回答与引用，请重试。")
    allowed = {source["source_id"]: source for source in sources}
    result = []
    for claim in claims:
        if not isinstance(claim, dict):
            raise AnswerValidationError("回答校验失败：模型返回的引用格式无效，请重试。")
        source_id, text = claim.get("source_id"), claim.get("text")
        if type(source_id) is not int or source_id not in allowed:
            raise AnswerValidationError("回答校验失败：模型引用了未提供的来源，已阻止展示，请重试。")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 650:
            raise AnswerValidationError("回答校验失败：模型返回的解释为空或过长，请重试。")
        # Exact full-passage matching prevents changed negations, numbers,
        # subjects and conditions. Similarity is not evidence of entailment.
        matches = [s for s in sources if exact_key(text) == exact_key(s["text"])]
        if not matches:
            raise AnswerValidationError(
                "回答校验失败：模型改写或省略了原文，无法可靠核对否定、数字与前提。"
                "本次回答已拦截，可查看候选原文，或缩小问题后重试。"
            )
        source = next((s for s in matches if s["source_id"] == source_id), matches[0])
        source_id = source["source_id"]
        # Source excerpts come from storage, never from model-authored quotations.
        quote = source["text"]
        if not any(c["source_id"] == source_id for c in result):
            result.append({"text": quote.strip(), "source_id": source_id, "quote": quote.strip()})
    if question:
        missing = missing_concepts(question, [
            c["text"] + allowed[c["source_id"]].get("context", "") for c in result
        ])
        if missing:
            raise AnswerValidationError(
                "回答校验失败：选出的原文未覆盖问题中的“" + "、".join(missing)
                + "”，不能把相关概念当作完整答案。请查看候选原文或拆开问题重试。"
            )
        selected_sources = [allowed[c["source_id"]] for c in result]
        if any(outline_passage(question, source["text"]) for source in selected_sources):
            raise AnswerValidationError(
                "回答校验失败：目录只能用于定位主题，不能代替正文中的具体答案。"
            )
        if any(heading_passage(source["text"]) for source in selected_sources):
            raise AnswerValidationError(
                "回答校验失败：所选原文仅为标题，未给出具体答案。"
            )
        scope_issue = evidence_scope_issue(question, selected_sources)
        if scope_issue:
            raise AnswerValidationError("回答校验失败：" + scope_issue.replace("本次未调用模型。", ""))
        if question_requirements(question) and not re.search(
            r"为什么|为何|原因|如何|怎样|什么|哪些|定义|区别|步骤|过程|证明", question,
        ):
            for source in selected_sources:
                if not requirement_hits(question, source["text"]):
                    raise AnswerValidationError(
                        f"回答校验失败：引用[{source['source_id']}]未直接支持所问的行为与条件，"
                        "不能用相同主题、代码追踪或另一操作凑引用；请查看候选原文或重试。"
                    )
        for subject in definition_subjects(question):
            if not any(defines(c["text"], subject) for c in result):
                raise AnswerValidationError(
                    f"回答校验失败：问题询问“{subject}”的定义，但所选原文没有给出该定义。"
                    "仅有相似主题不能作为答案，请查看候选原文或重试。"
                )
        definitions = definition_subjects(question)
        definition_only = definitions and not re.search(
            r"以及|还|哪些|如何|怎样|为什么|是否|能否|包含|共享", question,
        )
        if definition_only:
            for source in selected_sources:
                if not any(defines(source["text"], subject) for subject in definitions):
                    raise AnswerValidationError(
                        f"回答校验失败：引用[{source['source_id']}]没有直接给出所问对象的定义。"
                        "不能用介绍、其他对象的定义或主题相似段落凑引用；请查看候选原文或重试。"
                    )
        example_numbers = re.findall(r"\d{2,}(?:\.\d+)?", question)
        if example_numbers and re.search(r"错误(?:的)?结果|正确(?:的)?结果", question):
            for source in selected_sources:
                compact = re.sub(r"\s+", "", source["text"])
                same_input = all(re.search(
                    r"(?<![\d.])" + re.escape(number) + r"(?![\d.])", compact,
                ) for number in example_numbers)
                explicit_input = re.search(r"初始(?:值)?(?:为|是|=|[:：])\d", compact)
                if not same_input and (explicit_input or missing_numeric_outcomes(question, [compact])):
                    raise AnswerValidationError(
                        f"回答校验失败：引用[{source['source_id']}]未对应所问示例的数值或结果角色，"
                        "可能混入其他例题或无关执行过程；请查看候选原文或重试。"
                    )
        for subject in comparison_subjects(question):
            if not any(describes(c["text"], subject) for c in result):
                raise AnswerValidationError(
                    f"回答校验失败：比较问题缺少对“{subject}”的直接说明，请查看候选原文或拆开问题重试。"
                )
        focus = requested_list(question)
        lists = [s for s in sources if is_list_source(s, focus)]
        if lists and not any(c["source_id"] in {s["source_id"] for s in lists} for c in result):
            raise AnswerValidationError(
                "回答校验失败：问题要求列出具体项目，但模型没有选中原文中的完整列表。请查看候选原文或重试。"
            )
    return result


def select_model_candidates(question, sources):
    """Bound model distraction while retaining compound evidence as a fallback."""
    sufficient = []
    usable = [source for source in sources
              if not outline_passage(question, source["text"])
              and not heading_passage(source["text"])]
    for source in usable:
        try:
            validate_answer({"insufficient": False, "claims": [{
                "source_id": source["source_id"], "text": source["text"],
            }]}, sources, question)
        except AnswerValidationError:
            continue
        sufficient.append(source)
    if sufficient:
        preferred = max(evidence_preference(question, source) for source in sufficient)
        if preferred:
            sufficient = [source for source in sufficient
                          if evidence_preference(question, source) == preferred]
        primary = [source for source in sufficient if source.get("qa_recall_tier", 0) == 0]
        if primary:
            sufficient = primary
    if sufficient and sufficient[0]["source_id"] == sources[0]["source_id"]:
        ranking = sufficient[0].get("ranking", {})
        if ranking.get("dense_rank") == ranking.get("bm25_rank") == 1:
            return sufficient[:1]
    # If individual passages cannot pass coverage checks, a compound question
    # may require their union. Never discard those complementary passages.
    return sufficient[:3] if sufficient else usable


def source_changes(storage, course_id, sources):
    changed = []
    with storage.connect() as db:
        db.execute("BEGIN")
        for source in sources:
            current = db.execute(
                """SELECT d.status,d.text_status,d.text_run_id,p.status AS page_status,
                   p.text_hash FROM documents d JOIN courses c ON c.id=d.course_id
                   LEFT JOIN document_pages p ON p.document_id=d.id AND p.page_number=?
                     AND p.run_id=d.text_run_id
                   WHERE d.id=? AND c.id=? AND c.owner_id='local'""",
                (source["page_number"], source["document_id"], course_id),
            ).fetchone()
            if (
                not current or current["status"] != "READY"
                or current["text_status"] not in {"COMPLETE", "PARTIAL"}
                or current["text_run_id"] != source["run_id"]
                or current["page_status"] != "TEXT" or current["text_hash"] != source["text_hash"]
                or not storage.file_path(source["document_id"]).is_file()
            ):
                changed.append(source["source_id"])
    return changed


class QAWorker:
    def __init__(self, storage):
        self.storage = storage
        self.model = LocalModel()
        self.generator = self.model.generate
        self.retriever = retrieve
        self.result_recorder = None
        self.stop_event = threading.Event()
        self.wakeup = threading.Event()
        self.thread = None

    def start(self):
        self.interrupt_jobs("上次问答因服务停止而中断，请点击重试；不会自动重新调用模型。")
        self.thread = threading.Thread(target=self.run, name="course-qa", daemon=True)
        self.thread.start()

    def interrupt_jobs(self, message):
        with self.storage.connect() as db:
            for job in db.execute("SELECT id,diagnostics_json FROM qa_jobs WHERE status IN ('QUEUED','RETRIEVING','ANSWERING')").fetchall():
                diagnostics = json.loads(job["diagnostics_json"])
                diagnostics["outcome"] = "interrupted"
                db.execute(
                    """UPDATE qa_jobs SET status='FAILED',message=?,diagnostics_json=?,updated_at=?
                       WHERE id=?""", (message, dumps(diagnostics), utc_now(), job["id"]),
                )

    def stop(self):
        self.stop_event.set()
        self.wakeup.set()
        self.model.cancel()
        if self.thread:
            self.thread.join(timeout=5)
        self.interrupt_jobs("问答因服务停止而中断，请点击重试。")

    def submit(self, course_id, question):
        job_id = uuid.uuid4().hex
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT COUNT(*) FROM qa_jobs WHERE status IN ('QUEUED','RETRIEVING','ANSWERING')"
            ).fetchone()[0] >= 3:
                raise QueueFull()
            now = utc_now()
            db.execute(
                """INSERT INTO qa_jobs
                   (id,course_id,question,model,status,created_at,updated_at)
                   VALUES(?,?,?,?,'QUEUED',?,?)""",
                (job_id, course_id, question, MODEL, now, now),
            )
        self.wakeup.set()
        return self.get(course_id, job_id)

    def list(self, course_id):
        return self.storage.query(
            """SELECT id,question,status,model,created_at,updated_at FROM qa_jobs
               WHERE course_id=? ORDER BY created_at DESC,id DESC LIMIT 30""", (course_id,),
        )

    def get(self, course_id, job_id):
        rows = self.storage.query(
            """SELECT q.* FROM qa_jobs q JOIN courses c ON c.id=q.course_id
               WHERE q.id=? AND c.id=? AND c.owner_id='local'""", (job_id, course_id),
        )
        if not rows:
            return None
        job = rows[0]
        for field in ("sources", "claims", "coverage", "diagnostics"):
            job[field] = json.loads(job.pop(field + "_json"))
        job["changed_sources"] = source_changes(self.storage, course_id, job["sources"])
        job["stale"] = bool(job["changed_sources"])
        return job

    def update(self, job_id, status, **values):
        if self.stop_event.is_set():
            return
        values.update(status=status, updated_at=utc_now())
        assignments = ",".join(f"{key}=?" for key in values)
        with self.storage.connect() as db:
            db.execute(
                f"UPDATE qa_jobs SET {assignments} WHERE id=? AND status IN ('QUEUED','RETRIEVING','ANSWERING')",
                (*values.values(), job_id),
            )

    def answer(self, job):
        if not self.storage.get_course(job["course_id"]):
            raise ValueError("课程不存在或无法访问，请刷新课程列表。")
        self.update(job["id"], "RETRIEVING")
        result = self.retriever(self.storage, job["course_id"], job["question"])
        sources = result["sources"]
        diagnostics = result["diagnostics"]
        self.update(job["id"], "RETRIEVING", sources_json=dumps(sources),
                    coverage_json=dumps(result["coverage"]), diagnostics_json=dumps(diagnostics))
        if not sources:
            self.finish(job["id"], "INSUFFICIENT", "retrieval_miss",
                        "没有找到相关原文，不代表资料中一定没有答案。可以换用讲义术语或检查文字提取状态。")
            return
        if diagnostics["missing_concepts"]:
            self.finish(job["id"], "INSUFFICIENT", "evidence_gap",
                        "找到了相关段落，但未找到问题所需的“"
                        + "、".join(diagnostics["missing_concepts"])
                        + "”信息，当前依据不足；未调用模型。可以查看候选原文核对。")
            return
        scope_issue = evidence_scope_issue(job["question"], sources)
        if scope_issue:
            self.finish(job["id"], "INSUFFICIENT", "answer_scope_insufficient", scope_issue)
            return
        if source_changes(self.storage, job["course_id"], sources):
            self.finish(job["id"], "FAILED", "source_changed", "检索到的资料已变化，请等待提取完成后重试。")
            return
        self.update(job["id"], "ANSWERING")
        if self.stop_event.is_set():
            return
        candidates = select_model_candidates(job["question"], sources)
        diagnostics = {**diagnostics, "model_candidate_ids": [
            source["source_id"] for source in candidates
        ]}
        self.update(job["id"], "ANSWERING", diagnostics_json=dumps(diagnostics))
        if not candidates:
            self.finish(job["id"], "INSUFFICIENT", "answer_scope_insufficient",
                        "仅找到标题或目录，没有足以回答问题的正文依据；本次未调用模型。")
            return
        answer = self.generator(job["question"], candidates)
        if not isinstance(answer, dict):
            raise AnswerValidationError("回答校验失败：模型返回的回答格式不完整，请重试。")
        diagnostics = {
            **diagnostics, "answer_selector": "validated-candidate-pool-v3",
            "model_selected_ids": answer.get("selection", []),
            "generation": answer.get("generation", {}),
        }
        self.update(job["id"], "ANSWERING", diagnostics_json=dumps(diagnostics))
        # The model may only select from the supplied pool, even though the
        # complete retrieved set stays visible for auditing.
        claims = validate_answer(answer, candidates, job["question"])
        if source_changes(self.storage, job["course_id"], sources):
            self.finish(job["id"], "FAILED", "source_changed",
                        "回答期间资料已重新提取或原文件丢失，本次结果未展示，请重试。")
            return
        self.update(
            job["id"], "COMPLETE" if claims else "INSUFFICIENT",
            claims_json=dumps(claims), message=None if claims else INSUFFICIENT,
            diagnostics_json=dumps({**diagnostics, "outcome": "extractive_answer" if claims else "model_abstained"}),
        )

    def finish(self, job_id, status, outcome, message):
        rows = self.storage.query("SELECT diagnostics_json FROM qa_jobs WHERE id=?", (job_id,))
        diagnostics = json.loads(rows[0]["diagnostics_json"]) if rows else {}
        self.update(job_id, status, message=message,
                    diagnostics_json=dumps({**diagnostics, "outcome": outcome}))

    def run(self):
        while not self.stop_event.is_set():
            if not self.storage.gate.enter():
                self.stop_event.wait(0.1)
                continue
            try:
                worked = self.step()
            finally:
                self.storage.gate.leave()
            if not worked:
                self.wakeup.wait(0.5)
                self.wakeup.clear()

    def step(self):
        pending = self.storage.query(
            "SELECT * FROM qa_jobs WHERE status='QUEUED' ORDER BY created_at,id LIMIT 1"
        )
        if not pending:
            return False
        job = pending[0]
        try:
            self.answer(job)
        except ModelError as error:
            self.finish(job["id"], "FAILED", error.kind, str(error))
        except ValueError as error:
            self.finish(job["id"], "FAILED", "retrieval_error", str(error))
        except sqlite3.OperationalError:
            self.finish(job["id"], "FAILED", "storage_error", "问答资料读取超时或暂不可用，请稍后重试。")
        except Exception:
            logger.exception("Course question failed")
            self.finish(job["id"], "FAILED", "unexpected_error", "本次问答意外中断，请点击重试。")
        if self.result_recorder:
            try:
                self.result_recorder(job["course_id"], job["question"], "answer",
                                     self.get(job["course_id"], job["id"]), 0.0)
            except Exception:
                logger.exception("Could not mirror question trace to knowledge database")
        return True
