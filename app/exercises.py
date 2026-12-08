"""Conservative original-text cloze generation and immutable submitted attempts."""

import json
import re
import time
import uuid

from .storage import utc_now

GENERATOR_VERSION = "cloze-rules-1"
MAX_CHARACTERS = 10_000_000
MAX_CANDIDATES = 2000
MATCH_RULE = "忽略所有空白字符；其余文字、标点、大小写必须与原文一致。空答案记为未填写；不匹配不代表理解错误，同义表达请自行核对。"
TASK_HEADING = re.compile(r"^(?:[一二三四五六七八九十\d]+[、.．）)]\s*)?(?:思考题|复习任务|习题|练习|自测|思考与练习|课后作业|问题|例题|练习要求)")
INSTRUCTION = re.compile(r"^(?:请|试|尝试|说明|解释|画出|列出|计算|证明|回答|讨论|分析|提示[：:]|答案[：:]|参考答案|本资料|第\s*\d+\s*页)")
TERM = r"[\u3400-\u9fff]{2,12}?|[A-Za-z][A-Za-z0-9 -]{1,29}?"
DEFINITION = re.compile(
    rf"^(?:(?:\d+[.．、）)]|[（(]\d+[）)])\s*)?"
    rf"(?:(?:在|当|若|如果|只有|对于)[^。！？：:]{{1,50}}[，,]\s*)?"
    rf"(?P<term>{TERM})(?:通常|一般|主要)?(?:是指|指的是|是)\s*(?P<body>.+)。$",
    re.DOTALL,
)
LABEL = re.compile(
    rf"^(?:(?:\d+[.．、）)]|[（(]\d+[）)])\s*)?"
    rf"(?P<term>{TERM})[：:]\s*(?P<body>.+)。$", re.DOTALL,
)
BAD_TERM = re.compile(r"^(?:在|当|若|如|只|每|各|某|本|此|这|该|其|不|无|没有|需要|可以|为了|通过|因此|所以|同时)")
TERM_EXCEPTIONS = {"不可剥夺", "非抢占", "无连接"}
GENERIC_LABELS = {
    "定义", "概念", "注意", "说明", "总结", "结论", "例如", "示例", "问题", "要求",
    "练习", "思考", "提示", "备注", "答案", "标准答案", "参考答案",
    "课程", "课程名称", "授课教师", "教师", "作者", "来源", "页码", "章节", "目录",
}
BAD_LINE = re.compile(r"^(?:知页\s*/|第[一二三四五六七八九十\d]+章\s*/|示例资料|第\s*\d+\s*页[：:]|\d{1,4}$)")


class ExerciseError(ValueError):
    pass


def normalize_answer(value):
    return re.sub(r"\s+", "", value)


def availability(document, storage):
    if document["status"] != "READY":
        return "文件检查尚未完成或已失败，请先查看文件状态。"
    if not storage.file_path(document["id"]).is_file():
        return "原文件已丢失，请重新上传。"
    status = document["text_status"]
    if status == "NOT_STARTED":
        return "尚未提取文字，请先提取。"
    if status in {"QUEUED", "PROCESSING"}:
        return "文字正在提取，请完成后再出题。"
    if status == "NO_TEXT":
        return "没有可提取文字，可能是扫描件或空白页；本轮不做 OCR。"
    if status == "FAILED" or document["text_failed_pages"]:
        return "文字提取失败或部分页失败，请重试提取后再出题。"
    if status not in {"COMPLETE", "PARTIAL"} or not document["text_run_id"] or not document["text_pages"]:
        return "当前没有可用于出题的文字页。"
    return None


def sentence_spans(text, repeated_lines=()):
    """Keep contiguous complete sentences, including wrapped conditions and lists."""
    pending = None
    discard_fragment = False
    in_tasks = False
    in_contents = False
    for line_match in re.finditer(r"[^\n]+", text):
        raw = line_match.group()
        line = raw.strip()
        start = line_match.start() + len(raw) - len(raw.lstrip())
        end = line_match.start() + len(raw.rstrip())
        if not line:
            continue
        if line in repeated_lines or BAD_LINE.search(line):
            pending = None
            continue
        if TASK_HEADING.search(line):
            in_tasks, pending = True, None
            continue
        if line in {"目录", "目 录", "Contents"} or re.search(r"[.．·…]{3,}\s*\d+\s*$", line):
            in_contents, pending = True, None
            continue
        # A short unpunctuated heading starts a new section, except a task heading.
        heading = (len(line) <= 24 and not re.search(r"[。！？：:，,；;]", line)
                   and not re.search(r"(?:是|指|称为)", line)
                   and not re.match(r"^(?:在|当|若|如果|只有|对于)", line))
        if heading:
            # A single phrase inside an exercise section is not evidence that
            # the exercise ended. Only an explicit numbered chapter ends it.
            if re.match(r"^第[一二三四五六七八九十\d]+[章节]", line):
                in_tasks, in_contents = False, False
            pending = None
            continue
        if in_tasks or in_contents or INSTRUCTION.search(line):
            pending = None
            continue
        for piece in re.finditer(r"[^。！？]+[。！？]?|[。！？]", text[start:end]):
            first, last = start + piece.start(), start + piece.end()
            if discard_fragment:
                if text[last - 1] in "。！？":
                    discard_fragment = False
                continue
            if pending is None:
                pending = first
            if text[last - 1] in "。！？":
                original = text[pending:last]
                if text[last - 1] == "。" and 10 <= len(original) <= 280:
                    yield pending, original
                pending = None
        if pending is not None and end - pending > 280:
            pending = None
            discard_fragment = True


def candidate_questions(pages):
    deadline = time.monotonic() + 5
    counts = {}
    for page in pages:
        if time.monotonic() > deadline:
            raise ExerciseError("本次出题超过本地处理预算，请拆分较大的 PDF 后重试。")
        for line in {line.strip() for line in page["text"].splitlines() if line.strip()}:
            counts[line] = counts.get(line, 0) + 1
    # Repeated first/last lines are likely running headers/footers.
    repeated = set()
    if len(pages) >= 2:
        for page in pages:
            lines = [line.strip() for line in page["text"].splitlines() if line.strip()]
            repeated.update(line for line in lines[:1] + lines[-1:] if counts.get(line, 0) >= 2)
    candidates, seen_original, seen_answer = [], set(), set()
    stats = {"text_pages": len(pages), "complete_sentences": 0, "eligible_sentences": 0,
             "duplicate_or_repeated_answer": 0, "unsupported_sentences": 0}
    scanned = 0
    for page in pages:
        scanned += len(page["text"])
        if scanned > MAX_CHARACTERS or time.monotonic() > deadline:
            raise ExerciseError("本次出题超过本地处理预算，请拆分较大的 PDF 后重试。")
        for offset, original in sentence_spans(page["text"], repeated):
            if time.monotonic() > deadline:
                raise ExerciseError("本次出题超过本地处理预算，请拆分较大的 PDF 后重试。")
            stats["complete_sentences"] += 1
            flat = re.sub(r"\s+", "", original)
            if (INSTRUCTION.search(flat) or re.search(r"[？?\ufffd|=]", flat)
                    or re.search(r"(?:填空|下列|正确的是|错误的是|参考答案)", flat)):
                stats["unsupported_sentences"] += 1
                continue
            # Match with whitespace kept: offsets always refer to actual page text.
            match = LABEL.fullmatch(original) or DEFINITION.fullmatch(original)
            if not match:
                stats["unsupported_sentences"] += 1
                continue
            answer = match["term"].strip()
            body = match["body"]
            if (len(normalize_answer(body)) < 5
                    or answer in GENERIC_LABELS
                    or (BAD_TERM.search(answer) and answer not in TERM_EXCEPTIONS)
                    or re.search(r"[的与和或及]", answer)
                    or original.count(answer) != 1):
                stats["unsupported_sentences"] += 1
                continue
            key, answer_key = normalize_answer(original), normalize_answer(answer)
            if key in seen_original or answer_key in seen_answer:
                stats["duplicate_or_repeated_answer"] += 1
                continue
            # Remove just the complete named subject/label, leaving every predicate.
            blank_start = match.start("term")
            blank_end = blank_start + len(answer)
            if original[blank_start:blank_end] != answer:
                raise ExerciseError("原文位置核对失败，未生成题目，请重试。")
            seen_original.add(key)
            seen_answer.add(answer_key)
            candidates.append({
                "id": uuid.uuid4().hex,
                "document_id": page["document_id"], "filename": page["filename"],
                "page_number": page["page_number"], "run_id": page["run_id"],
                "text_hash": page["text_hash"], "offset": offset,
                "original": original, "answer": answer,
                "before": original[:blank_start], "after": original[blank_end:],
            })
            if len(candidates) >= MAX_CANDIDATES:
                raise ExerciseError("可选材料超过本轮出题预算，请拆分 PDF 后重试。")
    stats["eligible_sentences"] = len(candidates)
    return candidates, stats


def choose_questions(candidates, count):
    # Round-robin across physical pages, then retain their original reading order.
    by_page = {}
    for candidate in candidates:
        by_page.setdefault(candidate["page_number"], []).append(candidate)
    chosen = []
    while len(chosen) < count and any(by_page.values()):
        for page in sorted(by_page):
            if by_page[page] and len(chosen) < count:
                chosen.append(by_page[page].pop(0))
    return sorted(chosen, key=lambda q: (q["page_number"], q["offset"]))


class Exercises:
    def __init__(self, storage):
        self.storage = storage

    def options(self, course_id):
        documents = self.storage.query(
            "SELECT * FROM documents WHERE course_id=? ORDER BY created_at DESC,id", (course_id,),
        )
        items = []
        for document in documents:
            reason = availability(document, self.storage)
            items.append({"id": document["id"], "name": document["name"], "eligible": reason is None,
                          "reason": reason, "empty_pages": document["text_empty_pages"]})
        return items

    def row(self, course_id, exercise_id, db):
        row = db.execute(
            """SELECT e.* FROM exercise_sets e JOIN courses c ON c.id=e.course_id
               WHERE e.id=? AND e.course_id=? AND c.owner_id='local'""", (exercise_id, course_id),
        ).fetchone()
        if not row:
            raise ExerciseError("练习不存在或不属于当前课程。")
        return dict(row)

    def list(self, course_id):
        return self.storage.query(
            """SELECT id,filename,status,requested_count,created_at,
               json_array_length(questions_json) AS question_count
               FROM exercise_sets WHERE course_id=? ORDER BY created_at DESC,id""", (course_id,),
        )

    def generate(self, course_id, document_id, count, request_id):
        exercise_id = uuid.uuid4().hex
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT id FROM exercise_sets WHERE course_id=? AND request_id=?", (course_id, request_id),
            ).fetchone()
            if prior:
                return self.get(course_id, prior["id"])
            document = db.execute(
                """SELECT d.* FROM documents d JOIN courses c ON c.id=d.course_id
                   WHERE d.id=? AND d.course_id=? AND c.owner_id='local'""", (document_id, course_id),
            ).fetchone()
            if not document:
                raise ExerciseError("文件不存在或不属于当前课程。")
            document = dict(document)
            reason = availability(document, self.storage)
            questions, stats = [], {}
            status = "INSUFFICIENT"
            if not reason:
                pages = [dict(row) for row in db.execute(
                    """SELECT d.id AS document_id,d.name AS filename,p.page_number,
                       p.run_id,p.text_hash,p.text FROM document_pages p
                       JOIN documents d ON d.id=p.document_id AND d.text_run_id=p.run_id
                       WHERE d.id=? AND p.status='TEXT' ORDER BY p.page_number""", (document_id,),
                )]
                try:
                    if sum(len(p["text"]) for p in pages) > MAX_CHARACTERS:
                        raise ExerciseError("本次出题超过本地处理预算，请拆分 PDF 后重试。")
                    candidates, stats = candidate_questions(pages)
                    questions = choose_questions(candidates, count)
                    if questions:
                        status = "READY"
                        reason = f"已生成 {len(questions)} 题。"
                        if len(questions) < count:
                            reason += (f"申请 {count} 题，但仅找到 {len(questions)} 个不重复的明确术语句；"
                                       "目录、页眉、练习要求、残句和规则无法可靠识别的表达已跳过，不凑数。")
                    else:
                        reason = ("文字已提取，但没有找到适合本轮规则的完整定义句或“术语：解释”句。"
                                  "目录、页眉、练习要求、残句和含糊表达不会用于出题。")
                    if document["text_empty_pages"]:
                        reason += f" 另有 {document['text_empty_pages']} 个无文字页未参与。"
                except ExerciseError as error:
                    status, reason, questions = "FAILED", str(error), []
            now = utc_now()
            db.execute(
                """INSERT INTO exercise_sets VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (exercise_id, course_id, document_id, document["name"], count, status, reason,
                 json.dumps(questions, ensure_ascii=False), json.dumps(stats, ensure_ascii=False),
                 GENERATOR_VERSION, request_id, now),
            )
            if questions:
                self._new_attempt(db, exercise_id)
        return self.get(course_id, exercise_id)

    def _new_attempt(self, db, exercise_id):
        attempt_id, now = uuid.uuid4().hex, utc_now()
        db.execute(
            """INSERT INTO exercise_attempts(id,exercise_id,status,created_at,updated_at)
               VALUES(?,?,'DRAFT',?,?)""", (attempt_id, exercise_id, now, now),
        )
        return attempt_id

    def stale(self, questions, db):
        for question in questions:
            current = db.execute(
                """SELECT d.status,d.text_status,d.text_run_id,p.status AS page_status,p.text_hash
                   FROM documents d LEFT JOIN document_pages p ON p.document_id=d.id AND p.page_number=?
                   WHERE d.id=?""", (question["page_number"], question["document_id"]),
            ).fetchone()
            if (not current or current["status"] != "READY"
                    or current["text_status"] not in {"COMPLETE", "PARTIAL"}
                    or current["text_run_id"] != question["run_id"]
                    or current["page_status"] != "TEXT" or current["text_hash"] != question["text_hash"]
                    or not self.storage.file_path(question["document_id"]).is_file()):
                return True
        return False

    def get(self, course_id, exercise_id, attempt_id=None):
        with self.storage.connect() as db:
            db.execute("BEGIN")
            row = self.row(course_id, exercise_id, db)
            questions = json.loads(row.pop("questions_json"))
            row["diagnostics"] = json.loads(row.pop("diagnostics_json"))
            row.pop("request_id")
            attempts = [dict(a) for a in db.execute(
                """SELECT id,status,created_at,submitted_at FROM exercise_attempts
                   WHERE exercise_id=? ORDER BY created_at DESC,id""", (exercise_id,),
            )]
            selected = attempt_id or (attempts[0]["id"] if attempts else None)
            attempt = db.execute(
                "SELECT * FROM exercise_attempts WHERE id=? AND exercise_id=?", (selected, exercise_id),
            ).fetchone()
            if attempt_id and not attempt:
                raise ExerciseError("这次作答不存在或不属于当前练习。")
            submitted = bool(attempt and attempt["status"] == "SUBMITTED")
            row["questions"] = [{
                "id": q["id"], "before": q["before"], "after": q["after"],
                **({key: q[key] for key in (
                    "answer", "original", "document_id", "filename", "page_number",
                    "run_id", "text_hash", "offset",
                )} if submitted else {}),
            } for q in questions]
            row["attempts"] = attempts
            row["attempt"] = None if not attempt else {
                "id": attempt["id"], "status": attempt["status"],
                "answers": json.loads(attempt["answers_json"]),
                "results": json.loads(attempt["results_json"]),
                "updated_at": attempt["updated_at"], "submitted_at": attempt["submitted_at"],
            }
            row["stale"] = self.stale(questions, db)
            row["match_rule"] = MATCH_RULE
            return row

    def start_attempt(self, course_id, exercise_id):
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.row(course_id, exercise_id, db)
            if row["status"] != "READY":
                raise ExerciseError("这组练习没有可作答的题目，请重新生成。")
            # Reuse an unfinished attempt, keeping every submitted attempt immutable.
            draft = db.execute(
                "SELECT id FROM exercise_attempts WHERE exercise_id=? AND status='DRAFT'", (exercise_id,),
            ).fetchone()
            attempt_id = draft["id"] if draft else self._new_attempt(db, exercise_id)
        return self.get(course_id, exercise_id, attempt_id)

    def save(self, course_id, exercise_id, attempt_id, answers, submit=False):
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.row(course_id, exercise_id, db)
            attempt = db.execute(
                "SELECT * FROM exercise_attempts WHERE id=? AND exercise_id=?", (attempt_id, exercise_id),
            ).fetchone()
            if not attempt:
                raise ExerciseError("这次作答不存在或不属于当前练习。")
            if attempt["status"] == "SUBMITTED":
                if submit and json.loads(attempt["answers_json"]) == answers:
                    return self.get(course_id, exercise_id, attempt_id)
                raise ExerciseError("这次作答已经提交，记录已保留；请点击再做一次。")
            questions = json.loads(row["questions_json"])
            allowed = {q["id"] for q in questions}
            if set(answers) - allowed:
                raise ExerciseError("作答中含有其他练习的题号，请刷新后重试。")
            if any(len(value) > 200 for value in answers.values()):
                raise ExerciseError("每个答案最多 200 个字符。")
            results = []
            if submit:
                for question in questions:
                    value = normalize_answer(answers.get(question["id"], ""))
                    results.append({
                        "question_id": question["id"],
                        "outcome": "BLANK" if not value else
                        "MATCH" if value == normalize_answer(question["answer"]) else "DIFFERENT",
                    })
            now = utc_now()
            if submit:
                from .review import record_exercise
                record_exercise(db, course_id, exercise_id, attempt_id, questions, answers, results, now)
            db.execute(
                """UPDATE exercise_attempts SET answers_json=?,results_json=?,status=?,
                   updated_at=?,submitted_at=? WHERE id=?""",
                (json.dumps(answers, ensure_ascii=False), json.dumps(results, ensure_ascii=False),
                 "SUBMITTED" if submit else "DRAFT", now, now if submit else None, attempt_id),
            )
        return self.get(course_id, exercise_id, attempt_id)
