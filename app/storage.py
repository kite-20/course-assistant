import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .maintenance import LibraryGate

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class Storage:
    def __init__(self, root=None):
        self.root = Path(root or os.environ.get("COURSE_DATA_DIR", DEFAULT_DATA_DIR)).resolve()
        self.uploads = self.root / "uploads"
        self.previews = self.root / "previews"
        self.database = self.root / "library.sqlite3"
        self.gate = LibraryGate()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.database, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        from .backups import recover_interrupted_restore
        recover_interrupted_restore(self.root)
        self.uploads.mkdir(parents=True, exist_ok=True)
        self.previews.mkdir(parents=True, exist_ok=True)
        generation = self.root / "generation.txt"
        if not generation.exists():
            generation.write_text("initial", encoding="ascii")
        self.gate.generation = generation.read_text(encoding="ascii")
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 6:
                raise RuntimeError("此资料库来自更新版本，请使用对应版本的应用。")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS courses (
                    id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL DEFAULT 'local',
                    name TEXT NOT NULL COLLATE NOCASE,
                    created_at TEXT NOT NULL,
                    UNIQUE(owner_id, name)
                );
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id),
                    name TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('QUEUED','PROCESSING','READY','FAILED')),
                    page_count INTEGER,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(course_id, sha256)
                );
                CREATE INDEX IF NOT EXISTS document_course
                    ON documents(course_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS document_work
                    ON documents(status, created_at);
                """
            )
            # Additive migration preserves all existing course IDs and original PDF paths.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(documents)")}
            additions = {
                "text_status": "TEXT NOT NULL DEFAULT 'NOT_STARTED'",
                "text_processed_pages": "INTEGER NOT NULL DEFAULT 0",
                "text_pages": "INTEGER NOT NULL DEFAULT 0",
                "text_empty_pages": "INTEGER NOT NULL DEFAULT 0",
                "text_failed_pages": "INTEGER NOT NULL DEFAULT 0",
                "text_error": "TEXT",
                "text_run_id": "TEXT",
                "text_updated_at": "TEXT",
                "text_parser_version": "TEXT",
            }
            for name, definition in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE documents ADD COLUMN {name} {definition}")
            db.execute(
                """CREATE TABLE IF NOT EXISTS document_pages (
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    page_number INTEGER NOT NULL CHECK(page_number >= 1),
                    run_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('TEXT','EMPTY','FAILED')),
                    text TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    error TEXT,
                    extracted_at TEXT NOT NULL,
                    PRIMARY KEY(document_id, page_number)
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS text_work ON documents(text_status, text_updated_at)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS qa_jobs (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id),
                    question TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                      ('QUEUED','RETRIEVING','ANSWERING','COMPLETE','INSUFFICIENT','FAILED')),
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    claims_json TEXT NOT NULL DEFAULT '[]',
                    coverage_json TEXT NOT NULL DEFAULT '{}',
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS qa_course ON qa_jobs(course_id,created_at DESC)"
            )
            qa_columns = {row["name"] for row in db.execute("PRAGMA table_info(qa_jobs)")}
            if "diagnostics_json" not in qa_columns:
                db.execute("ALTER TABLE qa_jobs ADD COLUMN diagnostics_json TEXT NOT NULL DEFAULT '{}'")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS exercise_sets (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id),
                    document_id TEXT NOT NULL REFERENCES documents(id),
                    filename TEXT NOT NULL,
                    requested_count INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('READY','INSUFFICIENT','FAILED')),
                    message TEXT NOT NULL,
                    questions_json TEXT NOT NULL DEFAULT '[]',
                    diagnostics_json TEXT NOT NULL DEFAULT '{}',
                    generator_version TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(course_id, request_id)
                );
                CREATE INDEX IF NOT EXISTS exercise_course
                    ON exercise_sets(course_id,created_at DESC);
                CREATE TABLE IF NOT EXISTS exercise_attempts (
                    id TEXT PRIMARY KEY,
                    exercise_id TEXT NOT NULL REFERENCES exercise_sets(id),
                    status TEXT NOT NULL CHECK(status IN ('DRAFT','SUBMITTED')),
                    answers_json TEXT NOT NULL DEFAULT '{}',
                    results_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    submitted_at TEXT
                );
                CREATE INDEX IF NOT EXISTS exercise_attempt_set
                    ON exercise_attempts(exercise_id,created_at DESC);
                """
            )
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS review_items (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id),
                    source_key TEXT NOT NULL,
                    question_json TEXT NOT NULL,
                    exercise_id TEXT NOT NULL REFERENCES exercise_sets(id),
                    question_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('PENDING','MASTERED','REMOVED')),
                    reason TEXT NOT NULL CHECK(reason IN ('DIFFERENT','BLANK','MANUAL')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(course_id,source_key)
                );
                CREATE INDEX IF NOT EXISTS review_course ON review_items(course_id,created_at DESC);
                CREATE TABLE IF NOT EXISTS review_sessions (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id),
                    request_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('DRAFT','SUBMITTED')),
                    questions_json TEXT NOT NULL,
                    answers_json TEXT NOT NULL DEFAULT '{}',
                    results_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    submitted_at TEXT,
                    UNIQUE(course_id,request_id)
                );
                CREATE INDEX IF NOT EXISTS review_session_course ON review_sessions(course_id,created_at DESC);
                CREATE TABLE IF NOT EXISTS review_answers (
                    id TEXT PRIMARY KEY,
                    course_id TEXT NOT NULL REFERENCES courses(id),
                    source_key TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('EXERCISE','REVIEW')),
                    attempt_id TEXT NOT NULL,
                    question_id TEXT NOT NULL,
                    exercise_id TEXT REFERENCES exercise_sets(id),
                    answer TEXT NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN ('MATCH','DIFFERENT','BLANK')),
                    submitted_at TEXT NOT NULL,
                    UNIQUE(kind,attempt_id,question_id)
                );
                CREATE INDEX IF NOT EXISTS review_answer_source
                    ON review_answers(course_id,source_key,submitted_at DESC);
                CREATE TABLE IF NOT EXISTS review_meta (key TEXT PRIMARY KEY);
                """
            )
            db.execute("PRAGMA user_version = 6")

    def query(self, sql, params=()):
        with self.connect() as db:
            return [dict(row) for row in db.execute(sql, params).fetchall()]

    def get_course(self, course_id):
        rows = self.query("SELECT * FROM courses WHERE id = ? AND owner_id = 'local'", (course_id,))
        return rows[0] if rows else None

    def get_document(self, document_id):
        rows = self.query(
            """SELECT d.* FROM documents d JOIN courses c ON c.id=d.course_id
               WHERE d.id=? AND c.owner_id='local'""",
            (document_id,),
        )
        return rows[0] if rows else None

    def file_path(self, document_id):
        # IDs only come from stored rows, never from the original upload filename.
        return self.uploads / f"{document_id}.pdf"

    def queue_extraction(self, document_id, db=None):
        if db is None:
            with self.connect() as connection:
                return self.queue_extraction(document_id, connection)
        result = db.execute(
            """UPDATE documents SET text_status='QUEUED',text_processed_pages=0,
               text_pages=0,text_empty_pages=0,text_failed_pages=0,text_error=NULL,
               text_run_id=?,text_updated_at=?,text_parser_version=NULL
               WHERE id=? AND status='READY'
                 AND text_status NOT IN ('QUEUED','PROCESSING')""",
            (uuid.uuid4().hex, utc_now(), document_id),
        )
        if result.rowcount:
            db.execute("DELETE FROM document_pages WHERE document_id=?", (document_id,))
        return bool(result.rowcount)

