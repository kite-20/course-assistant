import hashlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unicodedata
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .storage import PROJECT_ROOT, Storage, utc_now
from .search import search_pages
from .qa import ACTIVE, QAWorker, QueueFull
from .exercises import Exercises, ExerciseError
from .review import Reviews
from .overview import course_overview
from .backups import Backups, BackupError
from .maintenance import LibraryBusy, LibraryGateMiddleware, single_library_process
from .local_model import MODEL, ModelError
from .worker import DocumentWorker, hidden_process_options

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
STATIC_DIR = PROJECT_ROOT / "static"
PREVIEW_SLOTS = threading.Semaphore(2)


def poppler_executable():
    configured = os.environ.get("PDFTOPPM_PATH")
    if configured and Path(configured).is_file():
        return configured
    found = shutil.which("pdftoppm")
    if found:
        return found
    return None


class CourseInput(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class QuestionInput(BaseModel):
    question: str = Field(min_length=2, max_length=300)


class ExerciseInput(BaseModel):
    document_id: str = Field(min_length=1, max_length=64)
    count: int = Field(ge=1, le=20, strict=True)
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[a-zA-Z0-9-]+$")


class AttemptInput(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict, max_length=20)


class ReviewItemInput(BaseModel):
    exercise_id: str = Field(min_length=1, max_length=64)
    question_id: str = Field(min_length=1, max_length=64)


class ReviewStatusInput(BaseModel):
    status: str = Field(pattern=r"^(PENDING|MASTERED|REMOVED)$")


class ReviewSessionInput(BaseModel):
    item_ids: list[str] = Field(min_length=1, max_length=20)
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[a-zA-Z0-9-]+$")


class RestoreInput(BaseModel):
    confirmed: bool = Field(strict=True)
    generation: str = Field(min_length=1, max_length=64)


def create_app(data_dir=None, rag_enabled=None):
    storage = Storage(data_dir)
    worker = DocumentWorker(storage)
    qa = QAWorker(storage)
    exercises = Exercises(storage)
    reviews = Reviews(storage, exercises)
    backups = Backups(storage)
    if rag_enabled is None:
        rag_enabled = os.getenv("COURSE_RETRIEVAL_MODE", "hybrid") != "legacy"
    rag = None
    if rag_enabled:
        from .rag.engine import HybridEngine
        rag = HybridEngine(storage)
        qa.retriever = rag.retrieve_for_qa
        qa.result_recorder = rag.repository.record

    @asynccontextmanager
    async def lifespan(app):
        with single_library_process(storage.root):
            storage.initialize()
            if rag:
                rag.initialize()
            reviews.initialize_records()
            worker.start()
            qa.start()
            try:
                yield
            finally:
                qa.stop()
                worker.stop()
                if rag:
                    rag.close()

    app = FastAPI(
        title="知页 · 课程资料库", version="1.0.0", lifespan=lifespan,
        docs_url="/docs", redoc_url=None,
    )
    app.state.storage = storage
    app.state.worker = worker
    app.state.qa = qa
    app.state.exercises = exercises
    app.state.reviews = reviews
    app.state.backups = backups
    app.state.rag = rag
    if rag:
        from .rag.api import install_routes
        install_routes(app, rag, storage)

    @app.exception_handler(BackupError)
    async def backup_error(request, error):
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(LibraryBusy)
    async def library_busy(request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(OSError)
    async def file_error(request, error):
        if request.url.path.startswith("/api/backups"):
            return JSONResponse(
                {"detail": "本机文件操作失败，请检查磁盘空间、文件权限后重试。当前操作未报告成功。"},
                status_code=507,
            )
        return JSONResponse({"detail": "本机文件暂不可用，请稍后重试。"}, status_code=500)

    @app.middleware("http")
    async def local_boundaries(request: Request, call_next):
        # The first version is deliberately bound to localhost with no remote identity.
        host = request.headers.get("host", "").split(":")[0].lower()
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            return JSONResponse({"detail": "此服务仅允许本机访问。"}, status_code=403)
        origin = request.headers.get("origin")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and origin:
            allowed = {f"http://{request.headers.get('host')}", f"https://{request.headers.get('host')}"}
            if origin not in allowed:
                return JSONResponse({"detail": "请求来源无效，请从本应用页面操作。"}, status_code=403)
        if request.method == "POST" and request.url.path.endswith("/documents"):
            length = request.headers.get("content-length")
            if length:
                try:
                    too_large = int(length) > MAX_UPLOAD_BYTES + 1024 * 1024
                except ValueError:
                    return JSONResponse({"detail": "上传请求长度无效。"}, status_code=400)
                if too_large:
                    return JSONResponse(
                        {"detail": "文件超过 50 MB，请压缩或拆分后上传。"}, status_code=413
                    )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' blob:; connect-src 'self'; "
            "object-src 'none'; frame-src 'self'; frame-ancestors 'self'; base-uri 'self'"
        )
        if request.url.path == "/docs":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
                "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
                "img-src 'self' data: https://fastapi.tiangolo.com; connect-src 'self'"
            )
        if request.url.path.startswith("/api/") and (
            "/pages/" not in request.url.path or request.url.path.endswith("/text")
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path.startswith("/api/backups"):
            return JSONResponse({"detail": "备份参数无效：请选择完整备份，并明确确认整库替换。"}, status_code=422)
        if "/review" in request.url.path:
            return JSONResponse(
                {"detail": "复习参数无效：请选择 1–20 道题，每个答案需为文字（最多 200 字），状态需为列表中的选项。"},
                status_code=422,
            )
        if "/exercises" in request.url.path or "/exercise-options" in request.url.path:
            return JSONResponse(
                {"detail": "练习参数无效：请选择 PDF 和 1–20 的整数题量，每个答案需为文字（最多 200 字）。"},
                status_code=422,
            )
        if "/questions" in request.url.path:
            return JSONResponse(
                {"detail": "请输入 2–300 个字符的课程问题。"}, status_code=422,
            )
        if request.url.path.endswith("/search"):
            return JSONResponse(
                {"detail": "搜索参数无效，请输入 1–80 个字符的关键词，结果偏移量需为非负整数。"},
                status_code=422,
            )
        return JSONResponse(
            {"detail": "输入无效：课程名称需为 1–60 个字符，上传时请选择 PDF 文件。"},
            status_code=422,
        )

    def require_course(course_id):
        course = storage.get_course(course_id)
        if not course:
            raise HTTPException(404, "课程不存在，请刷新课程列表。")
        return course

    def require_document(document_id, ready=False):
        document = storage.get_document(document_id)
        if not document:
            raise HTTPException(404, "文件不存在。")
        if ready and document["status"] != "READY":
            raise HTTPException(409, document["error"] or "文件仍在处理中，请稍后再试。")
        if not storage.file_path(document_id).is_file():
            with storage.connect() as db:
                db.execute(
                    """UPDATE documents SET status='FAILED',error=?,updated_at=?,
                       text_status='FAILED',text_run_id=NULL,text_error=?,text_updated_at=?
                       WHERE id=?""",
                    (
                        "原文件已不在本机存储中，请重新上传。", utc_now(),
                        "原文件丢失，请重新上传后提取文字。", utc_now(), document_id,
                    ),
                )
            raise HTTPException(410, "原文件已不在本机存储中，请重新上传。")
        return document

    def courses():
        return storage.query(
            """SELECT c.*,
               COUNT(d.id) AS document_count,
               SUM(CASE WHEN d.status='READY' THEN 1 ELSE 0 END) AS ready_count,
               COALESCE(SUM(d.size_bytes),0) AS size_bytes,
               COALESCE(SUM(d.page_count),0) AS page_count
               FROM courses c LEFT JOIN documents d ON d.course_id=c.id
               WHERE c.owner_id='local'
               GROUP BY c.id ORDER BY c.created_at, c.id"""
        )

    def add_course(name):
        name = name.strip()
        if not name or any(ord(character) < 32 for character in name):
            raise HTTPException(422, "请输入 1–60 个字符的课程名称。")
        course_id = uuid.uuid4().hex
        try:
            with storage.connect() as db:
                db.execute(
                    "INSERT INTO courses(id,name,created_at) VALUES(?,?,?)",
                    (course_id, name, utc_now()),
                )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "已经有同名课程，请使用其他名称。") from None
        return storage.get_course(course_id)

    def register_file(course_id, name, temporary_path, size, digest):
        document_id = uuid.uuid4().hex
        destination = storage.file_path(document_id)
        temporary_path.replace(destination)
        try:
            with storage.connect() as db:
                now = utc_now()
                db.execute(
                    """INSERT INTO documents
                       (id,course_id,name,size_bytes,sha256,status,created_at,updated_at)
                       VALUES(?,?,?,?,?,'QUEUED',?,?)""",
                    (document_id, course_id, name, size, digest, now, now),
                )
        except sqlite3.IntegrityError:
            existing = storage.query(
                "SELECT * FROM documents WHERE course_id=? AND sha256=?", (course_id, digest)
            )
            if existing:
                existing_path = storage.file_path(existing[0]["id"])
                if not existing_path.exists():
                    destination.replace(existing_path)
                    with storage.connect() as db:
                        db.execute(
                            """UPDATE documents SET status='QUEUED',error=NULL,page_count=NULL,
                               text_status='NOT_STARTED',text_run_id=NULL,text_error=NULL,
                               text_processed_pages=0,text_pages=0,text_empty_pages=0,
                               text_failed_pages=0,text_parser_version=NULL,text_updated_at=NULL,
                               updated_at=? WHERE id=?""",
                            (utc_now(), existing[0]["id"]),
                        )
                        db.execute("DELETE FROM document_pages WHERE document_id=?", (existing[0]["id"],))
                    worker.wakeup.set()
                    return storage.get_document(existing[0]["id"])
                destination.unlink(missing_ok=True)
                raise HTTPException(409, "这份文件已在当前课程中，无需重复上传。") from None
            destination.unlink(missing_ok=True)
            raise
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        worker.wakeup.set()
        return storage.get_document(document_id)

    @app.get("/api/health")
    def health():
        return {
            "app": "zhiye-course-library",
            "status": "ok",
            "version": "1.0.0",
            "retrieval": "hybrid" if rag else "legacy",
            "local_only": True,
            "project_directory": str(PROJECT_ROOT.resolve()),
            "data_directory": str(storage.root),
        }

    @app.get("/api/config")
    def config():
        return {
            "max_upload_bytes": MAX_UPLOAD_BYTES,
            "max_pages": 1000,
            "preview_available": bool(poppler_executable()),
        }

    @app.get("/api/backups/status")
    def backup_status():
        return {**backups.status, "generation": storage.gate.generation,
                "backup_directory": str(backups.folder), "max_archive_bytes": 512 * 1024 * 1024}

    @app.post("/api/backups", status_code=201)
    def create_backup():
        return backups.export()

    @app.get("/api/backups/download/{filename}")
    def download_backup(filename: str):
        return FileResponse(backups.download(filename), media_type="application/zip",
                            filename=filename, headers={"Cache-Control": "no-store"})

    @app.post("/api/backups/check")
    def check_backup(file: UploadFile = File(...)):
        try:
            result = backups.check(file.file)
            return {**result, "generation": storage.gate.generation}
        finally:
            file.file.close()

    @app.delete("/api/backups/checks/{token}")
    def cancel_backup_check(token: str):
        backups.cancel(token)
        return {"cancelled": True}

    @app.post("/api/backups/checks/{token}/restore")
    def restore_backup(token: str, body: RestoreInput):
        return backups.restore(token, body.confirmed, body.generation)

    @app.get("/api/courses")
    def list_courses():
        return {"items": courses()}

    @app.post("/api/courses", status_code=201)
    def create_course(body: CourseInput):
        return add_course(body.name)

    @app.get("/api/courses/{course_id}/documents")
    def list_documents(course_id: str):
        require_course(course_id)
        return {
            "items": storage.query(
                "SELECT * FROM documents WHERE course_id=? ORDER BY created_at DESC,id",
                (course_id,),
            )
        }

    @app.get("/api/courses/{course_id}/overview")
    def overview(course_id: str):
        require_course(course_id)
        try:
            return course_overview(storage, exercises, course_id)
        except ExerciseError as error:
            raise HTTPException(404, str(error)) from None
        except sqlite3.OperationalError:
            raise HTTPException(503, "学习概览暂时无法读取，请稍后重试；已有记录仍保留。") from None

    @app.get("/api/courses/{course_id}/search")
    def search_course(course_id: str, q: str = "", offset: int = 0):
        require_course(course_id)
        keyword = q.strip()
        if not 1 <= len(keyword) <= 80 or any(
            unicodedata.category(character) in {"Cc", "Cf"} for character in keyword
        ):
            raise HTTPException(422, "请输入 1–80 个字符的正文关键词，不含控制字符。")
        if not 0 <= offset <= 1_000_000:
            raise HTTPException(422, "搜索结果页码无效，请重新搜索。")
        try:
            return search_pages(storage, course_id, keyword, offset)
        except sqlite3.OperationalError as error:
            if "interrupted" in str(error).lower():
                raise HTTPException(503, "本次搜索超时，请缩小课程资料量或稍后重试。") from None
            raise

    @app.get("/api/courses/{course_id}/exercise-options")
    def exercise_options(course_id: str):
        require_course(course_id)
        return {"items": exercises.options(course_id)}

    @app.get("/api/courses/{course_id}/exercises")
    def exercise_list(course_id: str):
        require_course(course_id)
        return {"items": exercises.list(course_id)}

    @app.post("/api/courses/{course_id}/exercises", status_code=201)
    def generate_exercise(course_id: str, body: ExerciseInput):
        require_course(course_id)
        document = storage.get_document(body.document_id)
        if not document or document["course_id"] != course_id:
            raise HTTPException(404, "文件不存在或不属于当前课程。")
        try:
            return exercises.generate(course_id, body.document_id, body.count, body.request_id)
        except ExerciseError as error:
            raise HTTPException(409, str(error)) from None
        except sqlite3.OperationalError:
            raise HTTPException(503, "本机资料库暂时繁忙，未确认出题结果；请重新连接查看记录后重试。") from None

    def require_exercise(course_id, exercise_id, attempt_id=None):
        require_course(course_id)
        try:
            return exercises.get(course_id, exercise_id, attempt_id)
        except ExerciseError as error:
            raise HTTPException(404, str(error)) from None

    @app.get("/api/courses/{course_id}/exercises/{exercise_id}")
    def exercise_detail(course_id: str, exercise_id: str, attempt_id: str | None = None):
        return require_exercise(course_id, exercise_id, attempt_id)

    @app.post("/api/courses/{course_id}/exercises/{exercise_id}/attempts", status_code=201)
    def exercise_attempt(course_id: str, exercise_id: str):
        require_exercise(course_id, exercise_id)
        try:
            return exercises.start_attempt(course_id, exercise_id)
        except ExerciseError as error:
            raise HTTPException(409, str(error)) from None

    def save_exercise(course_id, exercise_id, attempt_id, answers, submit=False):
        require_exercise(course_id, exercise_id, attempt_id)
        try:
            return exercises.save(course_id, exercise_id, attempt_id, answers, submit)
        except ExerciseError as error:
            raise HTTPException(409, str(error)) from None
        except sqlite3.OperationalError:
            raise HTTPException(503, "本机资料库暂时繁忙，作答未确认保存，请重新连接后重试。") from None

    @app.put("/api/courses/{course_id}/exercises/{exercise_id}/attempts/{attempt_id}")
    def save_exercise_draft(course_id: str, exercise_id: str, attempt_id: str, body: AttemptInput):
        return save_exercise(course_id, exercise_id, attempt_id, body.answers)

    @app.post("/api/courses/{course_id}/exercises/{exercise_id}/attempts/{attempt_id}/submit")
    def submit_exercise(course_id: str, exercise_id: str, attempt_id: str, body: AttemptInput):
        return save_exercise(course_id, exercise_id, attempt_id, body.answers, True)

    def review_call(course_id, operation, *args):
        require_course(course_id)
        try:
            return operation(course_id, *args)
        except ExerciseError as error:
            message = str(error)
            raise HTTPException(404 if "不存在或不属于" in message else 409, message) from None
        except sqlite3.OperationalError:
            raise HTTPException(503, "本机资料库暂时繁忙，复习操作尚未确认；请重新连接查看记录后重试。") from None

    @app.get("/api/courses/{course_id}/review-items")
    def review_items(course_id: str, document_id: str = "", status: str = "ACTIVE"):
        return review_call(course_id, reviews.list, document_id, status)

    @app.post("/api/courses/{course_id}/review-items", status_code=201)
    def add_review_item(course_id: str, body: ReviewItemInput):
        return review_call(course_id, reviews.manual_add, body.exercise_id, body.question_id)

    @app.get("/api/courses/{course_id}/review-items/{item_id}")
    def review_item(course_id: str, item_id: str):
        return review_call(course_id, reviews.get, item_id)

    @app.patch("/api/courses/{course_id}/review-items/{item_id}")
    def change_review_item(course_id: str, item_id: str, body: ReviewStatusInput):
        return review_call(course_id, reviews.change, item_id, body.status)

    @app.get("/api/courses/{course_id}/review-sessions")
    def review_sessions(course_id: str):
        return {"items": review_call(course_id, reviews.sessions)}

    @app.post("/api/courses/{course_id}/review-sessions", status_code=201)
    def start_review_session(course_id: str, body: ReviewSessionInput):
        return review_call(course_id, reviews.start, body.item_ids, body.request_id)

    @app.get("/api/courses/{course_id}/review-sessions/{session_id}")
    def review_session(course_id: str, session_id: str):
        return review_call(course_id, reviews.get_session, session_id)

    @app.put("/api/courses/{course_id}/review-sessions/{session_id}")
    def save_review_session(course_id: str, session_id: str, body: AttemptInput):
        return review_call(course_id, reviews.save, session_id, body.answers)

    @app.post("/api/courses/{course_id}/review-sessions/{session_id}/submit")
    def submit_review_session(course_id: str, session_id: str, body: AttemptInput):
        return review_call(course_id, reviews.save, session_id, body.answers, True)

    @app.get("/api/qa/config")
    def qa_config():
        try:
            # Separate probe avoids cancelling or replacing an active generation.
            from .local_model import LocalModel
            LocalModel().available()
            return {"model": MODEL, "local_only": True, "available": True, "message": None}
        except ModelError as error:
            return {"model": MODEL, "local_only": True, "available": False, "message": str(error)}

    @app.get("/api/courses/{course_id}/questions")
    def questions(course_id: str):
        require_course(course_id)
        return {"items": qa.list(course_id)}

    def submit_question(course_id, question):
        require_course(course_id)
        question = question.strip()
        if not 2 <= len(question) <= 300 or any(
            unicodedata.category(character) in {"Cc", "Cf"} for character in question
        ):
            raise HTTPException(422, "请输入 2–300 个字符的问题，不含换行或控制字符。")
        try:
            return qa.submit(course_id, question)
        except QueueFull:
            raise HTTPException(429, "已有 3 个问题等待或正在回答，请等待完成后再提交。") from None

    @app.post("/api/courses/{course_id}/questions", status_code=202)
    def ask_question(course_id: str, body: QuestionInput):
        return submit_question(course_id, body.question)

    @app.get("/api/courses/{course_id}/questions/{question_id}")
    def question_result(course_id: str, question_id: str):
        require_course(course_id)
        job = qa.get(course_id, question_id)
        if not job:
            raise HTTPException(404, "问题不存在或不属于当前课程。")
        return job

    @app.post("/api/courses/{course_id}/questions/{question_id}/retry", status_code=202)
    def retry_question(course_id: str, question_id: str):
        job = question_result(course_id, question_id)
        if job["status"] in ACTIVE:
            raise HTTPException(409, "这个问题仍在处理中，请等待结果。")
        return submit_question(course_id, job["question"])

    @app.post("/api/courses/{course_id}/documents", status_code=202)
    def upload_document(course_id: str, file: UploadFile = File(...)):
        temporary = None
        try:
            require_course(course_id)
            name = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
            if not name.lower().endswith(".pdf"):
                raise HTTPException(415, "仅支持 PDF 文件，请选择 .pdf 格式的资料。")
            if len(name) > 180 or any(ord(character) < 32 for character in name):
                raise HTTPException(422, "文件名过长或含特殊控制字符，请重命名后上传。")
            if file.content_type not in {"application/pdf", "application/octet-stream", None, ""}:
                raise HTTPException(415, "文件类型不匹配，请上传真正的 PDF 文件。")
            digest = hashlib.sha256()
            size = 0
            with tempfile.NamedTemporaryFile(dir=storage.uploads, suffix=".part", delete=False) as target:
                temporary = Path(target.name)
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(413, "文件超过 50 MB，请压缩或拆分后上传。")
                    digest.update(chunk)
                    target.write(chunk)
            if not size:
                raise HTTPException(422, "文件为空，请选择包含内容的 PDF。")
            with temporary.open("rb") as source:
                if not source.read(1024).lstrip().startswith(b"%PDF-"):
                    raise HTTPException(422, "文件内容不是 PDF，修改扩展名不能转换格式。")
            return register_file(course_id, name, temporary, size, digest.hexdigest())
        finally:
            file.file.close()
            if temporary:
                temporary.unlink(missing_ok=True)

    @app.post("/api/documents/{document_id}/retry", status_code=202)
    def retry_document(document_id: str):
        document = require_document(document_id)
        if document["status"] != "FAILED":
            raise HTTPException(409, "只有处理失败的文件可以重试。")
        with storage.connect() as db:
            db.execute(
                """UPDATE documents SET status='QUEUED',error=NULL,updated_at=?
                   WHERE id=? AND status='FAILED'""",
                (utc_now(), document_id),
            )
        worker.wakeup.set()
        return storage.get_document(document_id)

    @app.post("/api/documents/{document_id}/text-extraction", status_code=202)
    def extract_text(document_id: str):
        require_document(document_id, ready=True)
        if not storage.queue_extraction(document_id):
            raise HTTPException(409, "文字提取已在排队或处理中，请等待完成。")
        worker.wakeup.set()
        return storage.get_document(document_id)

    @app.get("/api/documents/{document_id}/pages/{page_number}/text")
    def page_text(document_id: str, page_number: int):
        document = require_document(document_id, ready=True)
        if not 1 <= page_number <= document["page_count"]:
            raise HTTPException(404, "页码超出文件范围。")
        pages = storage.query(
            """SELECT page_number,status,text,text_hash,error,extracted_at
               FROM document_pages WHERE document_id=? AND page_number=? AND run_id=?""",
            (document_id, page_number, document["text_run_id"]),
        ) if document["text_status"] not in {"NOT_STARTED", "QUEUED"} else []
        return {
            "document_id": document_id,
            "filename": document["name"],
            "page_number": page_number,
            "page_count": document["page_count"],
            "extraction_status": document["text_status"],
            "run_id": document["text_run_id"],
            "processed_pages": document["text_processed_pages"],
            "text_pages": document["text_pages"],
            "empty_pages": document["text_empty_pages"],
            "failed_pages": document["text_failed_pages"],
            "extraction_error": document["text_error"],
            "parser_version": document["text_parser_version"],
            "page": pages[0] if pages else None,
        }

    @app.get("/api/documents/{document_id}/file")
    def original_file(document_id: str, download: bool = False):
        document = require_document(document_id, ready=True)
        disposition = "attachment" if download else "inline"
        return FileResponse(
            storage.file_path(document_id),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(document['name'])}"
            },
        )

    @app.get("/api/documents/{document_id}/pages/{page_number}")
    def page_preview(document_id: str, page_number: int, thumbnail: bool = False):
        document = require_document(document_id, ready=True)
        if not 1 <= page_number <= document["page_count"]:
            raise HTTPException(404, "页码超出文件范围。")
        executable = poppler_executable()
        if not executable:
            raise HTTPException(503, "本机缺少 PDF 预览组件，可使用“打开原文件”。")
        scale = 320 if thumbnail else 1400
        cache = storage.previews / document_id
        cache.mkdir(exist_ok=True)
        cached = cache / f"{page_number}-{scale}.png"
        if not cached.exists():
            if not PREVIEW_SLOTS.acquire(timeout=5):
                raise HTTPException(503, "预览正在排队，请稍后重试。")
            prefix = cache / uuid.uuid4().hex
            rendered = prefix.with_suffix(".png")
            try:
                subprocess.run(
                    [
                        executable, "-f", str(page_number), "-l", str(page_number),
                        "-singlefile", "-scale-to", str(scale), "-png",
                        str(storage.file_path(document_id)), str(prefix),
                    ],
                    check=True,
                    timeout=25,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **hidden_process_options(),
                )
                if not rendered.is_file():
                    raise OSError("No rendered page")
                os.replace(rendered, cached)
            except (OSError, subprocess.SubprocessError):
                raise HTTPException(
                    422, "此页预览生成失败，请尝试“打开原文件”查看。"
                ) from None
            finally:
                rendered.unlink(missing_ok=True)
                PREVIEW_SLOTS.release()
        return FileResponse(cached, media_type="image/png", headers={"Cache-Control": "private,max-age=3600"})

    @app.post("/api/demo", status_code=201)
    def import_demo():
        name = "操作系统 · 示例"
        existing = storage.query("SELECT * FROM courses WHERE name=? AND owner_id='local'", (name,))
        course = existing[0] if existing else add_course(name)
        sample = PROJECT_ROOT / "assets" / "操作系统导学（示例）.pdf"
        if not sample.is_file():
            raise HTTPException(503, "示例资料暂不可用，请上传自己的 PDF。")
        digest = hashlib.sha256(sample.read_bytes()).hexdigest()
        documents = storage.query(
            "SELECT * FROM documents WHERE course_id=? AND sha256=?", (course["id"], digest)
        )
        if not documents:
            with tempfile.NamedTemporaryFile(dir=storage.uploads, suffix=".part", delete=False) as target:
                temporary = Path(target.name)
            try:
                shutil.copyfile(sample, temporary)
                register_file(course["id"], sample.name, temporary, sample.stat().st_size, digest)
            finally:
                temporary.unlink(missing_ok=True)
        return course

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.add_middleware(LibraryGateMiddleware, gate=storage.gate)
    return app


app = create_app()

