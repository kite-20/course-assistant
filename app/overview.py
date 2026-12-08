"""Read-only course overview from one consistent database snapshot."""

import json

from .exercises import ExerciseError, availability

TEXT_STATES = ("NOT_STARTED", "QUEUED", "PROCESSING", "COMPLETE", "PARTIAL", "NO_TEXT", "FAILED")


def course_overview(storage, exercises, course_id):
    with storage.connect() as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM courses WHERE id=? AND owner_id='local'", (course_id,)).fetchone():
            raise ExerciseError("课程不存在或不属于本机。")
        documents = []
        states = dict.fromkeys(TEXT_STATES, 0)
        for row in db.execute(
            """SELECT d.*,(SELECT COUNT(*) FROM document_pages p WHERE p.document_id=d.id
               AND p.run_id=d.text_run_id AND p.status='TEXT' AND length(trim(p.text))>0) AS current_text_pages
               FROM documents d WHERE d.course_id=? ORDER BY d.created_at DESC,d.id""", (course_id,),
        ):
            doc = dict(row)
            states[doc["text_status"]] += 1
            present = storage.file_path(doc["id"]).is_file()
            qa = bool(present and doc["status"] == "READY"
                      and doc["text_status"] in {"COMPLETE", "PARTIAL"} and doc["current_text_pages"])
            reason = availability(doc, storage)
            if not reason and not doc["current_text_pages"]:
                reason = "当前提取批次没有可用文字页，请重新提取。"
            documents.append({
                "id": doc["id"], "name": doc["name"], "status": doc["status"],
                "text_status": doc["text_status"], "text_pages": doc["current_text_pages"],
                "empty_pages": doc["text_empty_pages"], "failed_pages": doc["text_failed_pages"],
                "qa_searchable": qa, "cloze_eligible": reason is None,
                "reason": reason, "error": doc["error"] or doc["text_error"],
                "limited": bool(qa and (reason or doc["text_empty_pages"])),
            })

        practice = {}
        for name, sql in (
            ("exercise", """SELECT a.status,COUNT(*) AS n FROM exercise_attempts a
                           JOIN exercise_sets e ON e.id=a.exercise_id WHERE e.course_id=? GROUP BY a.status"""),
            ("review", "SELECT status,COUNT(*) AS n FROM review_sessions WHERE course_id=? GROUP BY status"),
        ):
            counts = {r["status"]: r["n"] for r in db.execute(sql, (course_id,))}
            practice[f"{name}_submitted"] = counts.get("SUBMITTED", 0)
            practice[f"{name}_drafts"] = counts.get("DRAFT", 0)

        review = {"pending": 0, "mastered": 0, "removed": 0, "stale": 0}
        for row in db.execute("SELECT status,question_json FROM review_items WHERE course_id=?", (course_id,)):
            review[{"PENDING": "pending", "MASTERED": "mastered", "REMOVED": "removed"}[row["status"]]] += 1
            if row["status"] != "REMOVED" and exercises.stale([json.loads(row["question_json"])], db):
                review["stale"] += 1
        review["active"] = review["pending"] + review["mastered"]
        review["available"] = review["active"] - review["stale"]

        def exercise_records(drafts=False):
            return [dict(r) for r in db.execute(
                """SELECT e.id AS exercise_id,a.id AS id,'exercise' AS kind,e.filename AS title,
                   a.status,a.updated_at AS time,json_array_length(e.questions_json) AS question_count
                   FROM exercise_attempts a JOIN exercise_sets e ON e.id=a.exercise_id
                   WHERE e.course_id=? """ + ("AND a.status='DRAFT' " if drafts else "") +
                "ORDER BY a.updated_at DESC,a.id LIMIT 5", (course_id,),
            )]

        def review_records(drafts=False):
            return [dict(r) for r in db.execute(
                """SELECT id,'review' AS kind,'复习自测' AS title,status,updated_at AS time,
                   json_array_length(questions_json) AS question_count FROM review_sessions
                   WHERE course_id=? """ + ("AND status='DRAFT' " if drafts else "") +
                "ORDER BY updated_at DESC,id LIMIT 5", (course_id,),
            )]

        recent_exercises = exercise_records()
        # Failed/insufficient generation has no attempt but remains a navigable record.
        recent_exercises.extend(dict(r) for r in db.execute(
            """SELECT id AS exercise_id,id,'exercise' AS kind,filename AS title,status,
               created_at AS time,0 AS question_count FROM exercise_sets
               WHERE course_id=? AND status!='READY' ORDER BY created_at DESC,id LIMIT 5""", (course_id,),
        ))
        recent_exercises.sort(key=lambda r: (r["time"], r["id"]), reverse=True)
        questions = [dict(r) for r in db.execute(
            """SELECT id,'qa' AS kind,question AS title,status,created_at AS time
               FROM qa_jobs WHERE course_id=? ORDER BY created_at DESC,id DESC LIMIT 5""", (course_id,),
        )]
        drafts = sorted(exercise_records(True) + review_records(True),
                        key=lambda r: (r["time"], r["id"]), reverse=True)[:5]
        return {
            "course_id": course_id,
            "documents": {
                "total": len(documents), "qa_searchable": sum(d["qa_searchable"] for d in documents),
                "cloze_eligible": sum(d["cloze_eligible"] for d in documents),
                "unavailable": sum(not d["qa_searchable"] and not d["cloze_eligible"] for d in documents),
                "limited": sum(d["limited"] for d in documents), "extraction_states": states, "items": documents,
            },
            "practice": practice, "review": review, "drafts": drafts,
            "recent": {"exercises": recent_exercises[:5], "reviews": review_records(), "questions": questions},
        }
