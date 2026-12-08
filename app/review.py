"""Local review bookmarks, original-source identity and append-only answer history."""

import hashlib
import json
import uuid

from .exercises import ExerciseError, MATCH_RULE, normalize_answer
from .storage import utc_now

STATUSES = {"PENDING", "MASTERED", "REMOVED"}
IDENTITY_FIELDS = ("document_id", "run_id", "text_hash", "page_number", "offset",
                   "original", "before", "after", "answer")


def source_key(question):
    value = json.dumps([question[k] for k in IDENTITY_FIELDS], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def add_item(db, course, question, exercise_id, reason, now):
    """Never change a user's mastered/removed decision on an automatic arrival."""
    key = source_key(question)
    db.execute(
        """INSERT OR IGNORE INTO review_items VALUES(?,?,?,?,?,?,'PENDING',?,?,?)""",
        (uuid.uuid4().hex, course, key, json.dumps(question, ensure_ascii=False),
         exercise_id, question["id"], reason, now, now),
    )
    return db.execute("SELECT id FROM review_items WHERE course_id=? AND source_key=?", (course, key)).fetchone()["id"]


def record_exercise(db, course, exercise_id, attempt_id, questions, answers, results, now):
    outcomes = {r["question_id"]: r["outcome"] for r in results}
    for question in questions:
        outcome = outcomes[question["id"]]
        db.execute(
            """INSERT OR IGNORE INTO review_answers VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, course, source_key(question), "EXERCISE", attempt_id, question["id"],
             exercise_id, answers.get(question["id"], ""), outcome, now),
        )
        if outcome in {"DIFFERENT", "BLANK"}:
            add_item(db, course, question, exercise_id, outcome, now)


class Reviews:
    def __init__(self, storage, exercises):
        self.storage, self.exercises = storage, exercises

    def initialize_records(self):
        # Add history for pre-round-seven submissions once, without touching old rows.
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM review_meta WHERE key='existing-attempts'").fetchone():
                return
            for row in db.execute(
                """SELECT a.*,e.course_id,e.questions_json FROM exercise_attempts a
                   JOIN exercise_sets e ON e.id=a.exercise_id
                   WHERE a.status='SUBMITTED' ORDER BY a.submitted_at,a.id""",
            ).fetchall():
                record_exercise(db, row["course_id"], row["exercise_id"], row["id"],
                                json.loads(row["questions_json"]), json.loads(row["answers_json"]),
                                json.loads(row["results_json"]), row["submitted_at"])
            db.execute("INSERT INTO review_meta VALUES('existing-attempts')")

    def row(self, db, course, item_id):
        row = db.execute(
            """SELECT r.* FROM review_items r JOIN courses c ON c.id=r.course_id
               WHERE r.id=? AND r.course_id=? AND c.owner_id='local'""", (item_id, course),
        ).fetchone()
        if not row:
            raise ExerciseError("复习题不存在或不属于当前课程。")
        return dict(row)

    def summary(self, db, row):
        question = json.loads(row["question_json"])
        recent = db.execute(
            """SELECT submitted_at,outcome FROM review_answers WHERE course_id=? AND source_key=?
               ORDER BY submitted_at DESC,id DESC LIMIT 1""", (row["course_id"], row["source_key"]),
        ).fetchone()
        return {
            "id": row["id"], "exercise_id": row["exercise_id"], "question_id": row["question_id"],
            "document_id": question["document_id"], "filename": question["filename"],
            "page_number": question["page_number"], "before": question["before"], "after": question["after"],
            "status": row["status"], "reason": row["reason"], "created_at": row["created_at"],
            "updated_at": row["updated_at"], "stale": self.exercises.stale([question], db),
            "last_answered_at": recent["submitted_at"] if recent else None,
            "last_outcome": recent["outcome"] if recent else None,
        }

    def list(self, course, document_id="", status="ACTIVE"):
        if status not in STATUSES | {"ACTIVE", "ALL"}:
            raise ExerciseError("复习状态筛选无效。")
        with self.storage.connect() as db:
            db.execute("BEGIN")
            rows = [dict(r) for r in db.execute(
                """SELECT r.* FROM review_items r JOIN courses c ON c.id=r.course_id
                   WHERE r.course_id=? AND c.owner_id='local' ORDER BY r.created_at DESC,r.id""", (course,),
            )]
            documents = {}
            items = []
            counts = {s: 0 for s in STATUSES}
            for row in rows:
                q = json.loads(row["question_json"])
                documents[q["document_id"]] = q["filename"]
                counts[row["status"]] += 1
                if document_id and q["document_id"] != document_id:
                    continue
                if status == "ACTIVE" and row["status"] == "REMOVED":
                    continue
                if status in STATUSES and row["status"] != status:
                    continue
                items.append(self.summary(db, row))
            return {"items": items, "counts": counts,
                    "documents": [{"id": k, "name": v} for k, v in documents.items()]}

    def get(self, course, item_id):
        with self.storage.connect() as db:
            db.execute("BEGIN")
            row = self.row(db, course, item_id)
            item = self.summary(db, row)
            item["question"] = json.loads(row["question_json"])
            item["history"] = [dict(r) for r in db.execute(
                """SELECT id,kind,attempt_id,exercise_id,question_id,answer,outcome,submitted_at
                   FROM review_answers WHERE course_id=? AND source_key=?
                   ORDER BY submitted_at DESC,id DESC""", (course, row["source_key"]),
            )]
            item["match_rule"] = MATCH_RULE
            return item

    def manual_add(self, course, exercise_id, question_id):
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            exercise = self.exercises.row(course, exercise_id, db)
            questions = json.loads(exercise["questions_json"])
            question = next((q for q in questions if q["id"] == question_id), None)
            if not question:
                raise ExerciseError("题目不存在或不属于当前练习。")
            # Manual bookmarking is offered after submission, so this endpoint
            # cannot be used to reveal the answer of a never-submitted question.
            submitted = db.execute(
                "SELECT 1 FROM exercise_attempts WHERE exercise_id=? AND status='SUBMITTED' LIMIT 1",
                (exercise_id,),
            ).fetchone()
            if not submitted:
                raise ExerciseError("请先提交这组练习，再将题目加入待复习。")
            key, now = source_key(question), utc_now()
            prior = db.execute(
                "SELECT id,status FROM review_items WHERE course_id=? AND source_key=?", (course, key),
            ).fetchone()
            item_id = add_item(db, course, question, exercise_id, "MANUAL", now)
            if prior and prior["status"] == "REMOVED":
                db.execute("UPDATE review_items SET status='PENDING',reason='MANUAL',updated_at=? WHERE id=?",
                           (now, item_id))
        return self.get(course, item_id)

    def change(self, course, item_id, status):
        if status not in STATUSES:
            raise ExerciseError("请选择继续复习、暂时掌握或移出列表。")
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.row(db, course, item_id)
            if row["status"] != status:
                db.execute("UPDATE review_items SET status=?,updated_at=? WHERE id=?", (status, utc_now(), item_id))
        return self.get(course, item_id)

    def sessions(self, course):
        return self.storage.query(
            """SELECT id,status,created_at,submitted_at,json_array_length(questions_json) AS question_count
               FROM review_sessions WHERE course_id=? ORDER BY created_at DESC,id""", (course,),
        )

    def session_row(self, db, course, session_id):
        row = db.execute(
            """SELECT s.* FROM review_sessions s JOIN courses c ON c.id=s.course_id
               WHERE s.id=? AND s.course_id=? AND c.owner_id='local'""", (session_id, course),
        ).fetchone()
        if not row:
            raise ExerciseError("复习自测不存在或不属于当前课程。")
        return dict(row)

    def get_session(self, course, session_id):
        with self.storage.connect() as db:
            db.execute("BEGIN")
            row = self.session_row(db, course, session_id)
            questions = json.loads(row.pop("questions_json"))
            submitted = row["status"] == "SUBMITTED"
            row.pop("request_id")
            row["answers"] = json.loads(row.pop("answers_json"))
            row["results"] = json.loads(row.pop("results_json"))
            row["stale"] = self.exercises.stale(questions, db)
            row["questions"] = [{
                "id": q["id"], "before": q["before"], "after": q["after"],
                **(q if submitted else {}),
            } for q in questions]
            row["match_rule"] = MATCH_RULE
            return row

    def start(self, course, item_ids, request_id):
        if not 1 <= len(item_ids) <= 20 or len(set(item_ids)) != len(item_ids):
            raise ExerciseError("请选择 1–20 道不重复的复习题。")
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT id,questions_json FROM review_sessions WHERE course_id=? AND request_id=?",
                (course, request_id),
            ).fetchone()
            if prior:
                if [q["id"] for q in json.loads(prior["questions_json"])] != item_ids:
                    raise ExerciseError("这次请求已用于其他选题，请重新连接后再开始。")
                return self.get_session(course, prior["id"])
            questions = []
            for item_id in item_ids:
                item = self.row(db, course, item_id)
                question = json.loads(item["question_json"])
                if item["status"] == "REMOVED":
                    raise ExerciseError("选中的题已移出列表，请先重新加入。")
                if self.exercises.stale([question], db):
                    raise ExerciseError("选中的题来源已变化或不可用，暂不能自测；请从当前资料重新生成练习。")
                question["id"] = item_id
                questions.append(question)
            session_id, now = uuid.uuid4().hex, utc_now()
            db.execute(
                """INSERT INTO review_sessions(id,course_id,request_id,status,questions_json,created_at,updated_at)
                   VALUES(?,?,?,'DRAFT',?,?,?)""",
                (session_id, course, request_id, json.dumps(questions, ensure_ascii=False), now, now),
            )
        return self.get_session(course, session_id)

    def save(self, course, session_id, answers, submit=False):
        with self.storage.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.session_row(db, course, session_id)
            if row["status"] == "SUBMITTED":
                if submit and json.loads(row["answers_json"]) == answers:
                    return self.get_session(course, session_id)
                raise ExerciseError("这次复习已提交，记录不能覆盖；请重新选题开始新的自测。")
            questions = json.loads(row["questions_json"])
            if set(answers) - {q["id"] for q in questions}:
                raise ExerciseError("作答中含有本次自测之外的题号。")
            if any(len(v) > 200 for v in answers.values()):
                raise ExerciseError("每个答案最多 200 个字符。")
            results, now = [], utc_now()
            if submit:
                if self.exercises.stale(questions, db):
                    raise ExerciseError("自测期间来源已变化，暂不能提交核对；草稿保留，请从当前资料重新生成练习。")
                for q in questions:
                    value = normalize_answer(answers.get(q["id"], ""))
                    outcome = "BLANK" if not value else "MATCH" if value == normalize_answer(q["answer"]) else "DIFFERENT"
                    results.append({"question_id": q["id"], "outcome": outcome})
                    db.execute(
                        "INSERT INTO review_answers VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (uuid.uuid4().hex, course, source_key(q), "REVIEW", session_id, q["id"],
                         None, answers.get(q["id"], ""), outcome, now),
                    )
            db.execute(
                """UPDATE review_sessions SET status=?,answers_json=?,results_json=?,updated_at=?,submitted_at=?
                   WHERE id=?""",
                ("SUBMITTED" if submit else "DRAFT", json.dumps(answers, ensure_ascii=False),
                 json.dumps(results, ensure_ascii=False), now, now if submit else None, session_id),
            )
        return self.get_session(course, session_id)
