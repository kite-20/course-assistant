import json
import logging
import subprocess
import sys
import threading
import uuid

from .storage import PROJECT_ROOT, utc_now

logger = logging.getLogger(__name__)
TEXT_TIMEOUT_SECONDS = 180


def hidden_process_options():
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


class DocumentWorker:
    def __init__(self, storage):
        self.storage = storage
        self.stop_event = threading.Event()
        self.wakeup = threading.Event()
        self.thread = None
        self.process = None

    def start(self):
        with self.storage.connect() as db:
            db.execute(
                "UPDATE documents SET status='QUEUED', updated_at=? WHERE status='PROCESSING'",
                (utc_now(),),
            )
            db.execute(
                """UPDATE documents SET text_status='QUEUED',text_updated_at=?
                   WHERE text_status='PROCESSING'""",
                (utc_now(),),
            )
        self.thread = threading.Thread(target=self.run, name="pdf-inspection", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.wakeup.set()
        if self.process and self.process.poll() is None:
            try:
                self.process.terminate()
            except OSError:
                pass
        if self.thread:
            self.thread.join(timeout=5)

    def inspect(self, path):
        return self.execute(
            ["-m", "app.pdf_tasks", str(path)], 30,
            "PDF 检查超时，请将文件拆分或重新导出后重试。",
        )

    def execute(self, arguments, timeout, timeout_error):
        self.process = subprocess.Popen(
            [sys.executable, "-X", "utf8", *arguments],
            cwd=PROJECT_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **hidden_process_options(),
        )
        try:
            output, _ = self.process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.communicate()
            return {"ok": False, "error": timeout_error}
        if self.stop_event.is_set():
            return None
        if self.process.returncode:
            return {"ok": False, "error": "文件处理进程未完成，请重试或重新导出 PDF。"}
        return json.loads(output)

    def extract(self, document):
        document_id, run_id = document["id"], uuid.uuid4().hex
        with self.storage.connect() as db:
            claimed = db.execute(
                """UPDATE documents SET text_status='PROCESSING',text_processed_pages=0,
                   text_pages=0,text_empty_pages=0,text_failed_pages=0,text_error=NULL,
                   text_updated_at=?,text_run_id=? WHERE id=? AND text_run_id=? AND text_status='QUEUED'
                   AND status='READY'""",
                (utc_now(), run_id, document_id, document["text_run_id"]),
            )
            if not claimed.rowcount:
                return
            db.execute("DELETE FROM document_pages WHERE document_id=?", (document_id,))
        document["text_run_id"] = run_id
        result = self.execute(
            ["-m", "app.text_tasks", str(self.storage.root), document_id, run_id],
            TEXT_TIMEOUT_SECONDS,
            "文字提取超过 3 分钟，请拆分 PDF 后重试。已处理页面可供核对。",
        )
        if result is None:
            return
        current = self.storage.get_document(document_id)
        if not result["ok"]:
            status, error = "FAILED", result["error"]
        elif current["text_failed_pages"] == current["page_count"]:
            status, error = "FAILED", "全部页面文字提取失败，请重新导出 PDF 或重试。"
        elif current["text_failed_pages"]:
            status, error = "PARTIAL", "部分页面提取失败，请核对页面后重试。"
        elif not current["text_pages"]:
            status, error = "NO_TEXT", "没有可提取文字，可能是扫描件或空白页；本轮未启用 OCR。"
        elif current["text_empty_pages"]:
            status, error = "PARTIAL", "部分页面没有可提取文字，可能是图片页或空白页。"
        else:
            status, error = "COMPLETE", None
        with self.storage.connect() as db:
            db.execute(
                """UPDATE documents SET text_status=?,text_error=?,text_updated_at=?
                   WHERE id=? AND text_run_id=? AND text_status='PROCESSING'""",
                (status, error, utc_now(), document_id, run_id),
            )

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
        pending = []
        text_document = None
        try:
            pending = self.storage.query(
                "SELECT id FROM documents WHERE status='QUEUED' ORDER BY created_at LIMIT 1"
            )
            if not pending:
                text_pending = self.storage.query(
                    """SELECT * FROM documents WHERE status='READY' AND text_status='QUEUED'
                       ORDER BY text_updated_at LIMIT 1"""
                )
                if text_pending:
                    text_document = text_pending[0]
                    self.extract(text_document)
                    return True
                return False
            document_id = pending[0]["id"]
            with self.storage.connect() as db:
                db.execute(
                    "UPDATE documents SET status='PROCESSING', updated_at=? WHERE id=?",
                    (utc_now(), document_id),
                )
            result = self.inspect(self.storage.file_path(document_id))
            if result is None:
                return False
            with self.storage.connect() as db:
                db.execute(
                    """UPDATE documents SET status=?, page_count=?, error=?, updated_at=?
                       WHERE id=?""",
                    (
                        "READY" if result["ok"] else "FAILED",
                        result.get("page_count"),
                        result.get("error"),
                        utc_now(),
                        document_id,
                    ),
                )
                if result["ok"]:
                    self.storage.queue_extraction(document_id, db)
        except Exception:
            logger.exception("Document inspection failed")
            if pending:
                with self.storage.connect() as db:
                    db.execute(
                        "UPDATE documents SET status='FAILED', error=?, updated_at=? WHERE id=?",
                        ("文件处理失败，请稍后重试。", utc_now(), pending[0]["id"]),
                    )
            elif text_document:
                with self.storage.connect() as db:
                    db.execute(
                        """UPDATE documents SET text_status='FAILED',text_error=?,
                           text_updated_at=? WHERE id=? AND text_run_id=?
                           AND text_status='PROCESSING'""",
                        (
                            "文字提取意外中断，请重试。", utc_now(),
                            text_document["id"], text_document["text_run_id"],
                        ),
                    )
        return True

