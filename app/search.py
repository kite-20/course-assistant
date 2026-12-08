"""Literal page search over the current extraction, with no duplicate text index."""

import time


REVISION_FIELDS = (
    "id", "name", "status", "text_status", "text_run_id", "text_updated_at",
    "text_processed_pages", "text_pages", "text_empty_pages", "text_failed_pages",
)
PAGE_SIZE = 20
MATCHING_PAGES = """
    FROM document_pages p
    JOIN documents d ON d.id=p.document_id AND d.text_run_id=p.run_id
    JOIN courses c ON c.id=d.course_id
    WHERE c.id=? AND c.owner_id='local' AND d.status='READY'
      AND d.text_status NOT IN ('NOT_STARTED','QUEUED')
      AND p.status='TEXT'
"""


def search_pages(storage, course_id, keyword, offset=0):
    with storage.connect() as db:
        # One read snapshot keeps counts, source revisions and page results consistent.
        db.execute("BEGIN")
        deadline = time.monotonic() + 5
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
        documents = [dict(row) for row in db.execute(
            """SELECT d.* FROM documents d JOIN courses c ON c.id=d.course_id
               WHERE c.id=? AND c.owner_id='local' ORDER BY d.id""", (course_id,),
        )]
        coverage = {
            "documents": len(documents),
            "not_started": sum(d["status"] == "READY" and d["text_status"] == "NOT_STARTED" for d in documents),
            "processing": sum(
                d["status"] in {"QUEUED", "PROCESSING"}
                or d["text_status"] in {"QUEUED", "PROCESSING"} for d in documents
            ),
            "failed": sum(
                d["status"] == "FAILED" or d["text_status"] == "FAILED"
                or d["text_failed_pages"] > 0 for d in documents
            ),
            "no_text": sum(d["text_status"] == "NO_TEXT" for d in documents),
            "empty_pages": sum(d["text_empty_pages"] for d in documents),
            "searchable_pages": db.execute(
                "SELECT COUNT(*) " + MATCHING_PAGES, (course_id,),
            ).fetchone()[0],
        }
        condition = MATCHING_PAGES + " AND instr(lower(p.text),lower(?))>0"
        total = db.execute("SELECT COUNT(*) " + condition, (course_id, keyword)).fetchone()[0]
        rows = db.execute(
            """SELECT d.id AS document_id,d.name AS filename,d.page_count,p.page_number,
               p.run_id,p.text_hash,
               substr(p.text,max(1,instr(lower(p.text),lower(?))-65),length(?)+160) AS snippet,
               instr(lower(p.text),lower(?))>66 AS leading_ellipsis,
               length(p.text)>max(1,instr(lower(p.text),lower(?))-65)+length(?)+159
                 AS trailing_ellipsis """
            + condition
            + " ORDER BY d.created_at DESC,d.id,p.page_number LIMIT ? OFFSET ?",
            (keyword, keyword, keyword, keyword, keyword, course_id, keyword, PAGE_SIZE, offset),
        ).fetchall()
        return {
            "course_id": course_id, "query": keyword, "offset": offset,
            "limit": PAGE_SIZE, "total": total, "has_more": offset + PAGE_SIZE < total,
            "coverage": coverage,
            "revision": [[d[field] for field in REVISION_FIELDS] for d in documents],
            "items": [dict(row) for row in rows],
        }
