"""Isolated end-to-end acceptance using the approved real local model and Edge."""

import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.storage import Storage, utc_now
from tests.pdf_factory import make_pdf
from tests.test_search import chinese_pdf


def wait_until(callback, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = callback()
            if result:
                return result
        except httpx.HTTPError:
            pass
        time.sleep(0.15)
    raise AssertionError("Acceptance condition timed out")


def main():
    check_root = ROOT.parent.parent / "work" / f"round4-browser-{uuid.uuid4().hex[:8]}"
    fixtures = check_root / "fixtures"
    fixtures.mkdir(parents=True)
    (fixtures / "scan.pdf").write_bytes(make_pdf(["__IMAGE_ONLY__"]))
    storage = Storage(check_root / "data")
    storage.initialize()
    with storage.connect() as db:
        for course_id, name in (("library", "操作系统"), ("other", "其他课程")):
            db.execute("INSERT INTO courses(id,name,created_at) VALUES(?,?,?)", (course_id, name, utc_now()))
        for document_id, status in (("old", "NOT_STARTED"), ("failed", "FAILED")):
            content = chinese_pdf(document_id)
            storage.file_path(document_id).write_bytes(content)
            db.execute(
                """INSERT INTO documents
                   (id,course_id,name,size_bytes,sha256,status,page_count,created_at,updated_at,text_status,text_error)
                   VALUES(?,'library',?,?,?,'READY',3,?,?,?,?)""",
                (document_id, document_id + ".pdf", len(content), hashlib.sha256(content).hexdigest(),
                 utc_now(), utc_now(), status, "测试：提取失败。" if status == "FAILED" else None),
            )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    environment = os.environ.copy()
    environment.update(
        COURSE_DATA_DIR=str(storage.root), TEST_BASE_URL=base_url,
        ROUND4_FIXTURES=str(fixtures), TEST_EVIDENCE_DIR=str(ROOT / "docs/screenshots/round4"),
    )
    node = os.environ.get("NODE_BINARY", "node")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (check_root / "server.log").open("wb") as log, httpx.Client(base_url=base_url, timeout=10, trust_env=False) as client:
        def launch():
            child = subprocess.Popen(
                [sys.executable, "-X", "utf8", "run.py", "--port", str(port)],
                cwd=ROOT, env=environment, stdout=log, stderr=log, **flags,
            )
            wait_until(lambda: client.get("/api/health").status_code == 200)
            return child

        try:
            process = launch()
            payload = chinese_pdf("round4")
            response = client.post(
                "/api/courses/library/documents", files={"file": ("操作系统讲义.pdf", payload, "application/pdf")},
            )
            assert response.status_code == 202, response.text
            document_id = response.json()["id"]
            wait_until(lambda: next(
                item for item in client.get("/api/courses/library/documents").json()["items"]
                if item["id"] == document_id
            )["text_status"] == "COMPLETE")
            environment["ROUND4_DOCUMENT_ID"] = document_id
            result = subprocess.run(
                [str(node), "tools/browser_check_round4.cjs"],
                cwd=ROOT, env=environment, capture_output=True, text=True, encoding="utf-8",
                timeout=240, **flags,
            )
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0, "Browser acceptance failed"
            items = client.get("/api/courses/library/questions").json()["items"]
            complete = next(item for item in items if item["status"] == "COMPLETE")
            saved = client.get(f"/api/courses/library/questions/{complete['id']}").json()
            assert not saved["stale"]
            search_before = client.get("/api/courses/library/search", params={"q": "进程通常"}).json()
            process.kill()
            process.wait(timeout=5)
            with sqlite3.connect(storage.database) as db:
                db.execute(
                    """INSERT INTO qa_jobs(id,course_id,question,model,status,created_at,updated_at)
                       VALUES('interrupted','library','进程是什么','qwen2:1.5b','ANSWERING',?,?)""",
                    (utc_now(), utc_now()),
                )
            process = launch()
            restored = client.get(f"/api/courses/library/questions/{complete['id']}").json()
            assert restored == saved
            assert client.get("/api/courses/library/questions/interrupted").json()["status"] == "FAILED"
            assert client.get("/api/courses/library/search", params={"q": "进程通常"}).json() == search_before
            assert client.get(f"/api/documents/{document_id}/file?download=true").content == payload
            assert client.get(f"/api/documents/{document_id}/pages/2").content.startswith(b"\x89PNG")
            print("PASS: real process restart retains answers, evidence, search and original bytes; interrupted QA requires retry")
            (check_root / "result.json").write_text(json.dumps(
                {"status": "PASS", "latest_answer": saved, "work_directory": str(check_root)},
                ensure_ascii=False, indent=2,
            ), encoding="utf-8")
            print(f"Evidence: {check_root}")
        finally:
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    main()
