"""Run search acceptance with isolated data and a real local browser."""

import hashlib
import os
import socket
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


def main():
    check_root = ROOT.parent.parent / "work" / f"round3-browser-{uuid.uuid4().hex[:8]}"
    fixtures = check_root / "fixtures"
    fixtures.mkdir(parents=True)
    storage = Storage(check_root / "data")
    storage.initialize()
    with storage.connect() as db:
        for course_id, name in [("library", "操作系统"), ("other", "数据库")]:
            db.execute("INSERT INTO courses(id,name,created_at) VALUES(?,?,?)", (course_id, name, utc_now()))
        for document_id, name, status in [
            ("old-document", "待提取讲义.pdf", "NOT_STARTED"),
            ("failed-document", "提取失败讲义.pdf", "FAILED"),
        ]:
            payload = chinese_pdf(document_id)
            storage.file_path(document_id).write_bytes(payload)
            db.execute(
                """INSERT INTO documents(id,course_id,name,size_bytes,sha256,status,
                   page_count,created_at,updated_at,text_status,text_error)
                   VALUES(?,'library',?,?,?,'READY',3,?,?,?,?)""",
                (document_id, name, len(payload), hashlib.sha256(payload).hexdigest(),
                 utc_now(), utc_now(), status, "测试资料：文字解析失败。" if status == "FAILED" else None),
            )
    (fixtures / "supplement.pdf").write_bytes(chinese_pdf("supplement"))
    (fixtures / "scan.pdf").write_bytes(make_pdf(["__IMAGE_ONLY__"]))
    (fixtures / "html.pdf").write_bytes(make_pdf(["<img src=x onerror=window.BAD_SEARCH=true>"]))
    (fixtures / "pages.pdf").write_bytes(make_pdf([f"paginationneedle {i}" for i in range(25)]))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment = os.environ.copy()
    environment.update({
        "COURSE_DATA_DIR": str(storage.root),
        "TEST_BASE_URL": f"http://127.0.0.1:{port}",
        "ROUND3_FIXTURES": str(fixtures),
        "TEST_EVIDENCE_DIR": str(ROOT / "docs/screenshots/round3"),
    })
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    node = os.environ.get("NODE_BINARY", "node")
    with (check_root / "server.log").open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "run.py", "--port", str(port)],
            cwd=ROOT, env=environment, stdout=log, stderr=log, **flags,
        )
        try:
            with httpx.Client(base_url=environment["TEST_BASE_URL"], timeout=5) as client:
                deadline = time.monotonic() + 15
                while True:
                    try:
                        if client.get("/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() > deadline:
                        raise RuntimeError("Isolated server did not start")
                    time.sleep(0.1)
                for course_id in ["library", "other"]:
                    result = client.post(
                        f"/api/courses/{course_id}/documents",
                        files={"file": ("基础讲义.pdf", chinese_pdf("initial"), "application/pdf")},
                    )
                    assert result.status_code == 202, result.text
                deadline = time.monotonic() + 20
                while True:
                    done = all(any(
                        item["text_status"] == "COMPLETE"
                        for item in client.get(f"/api/courses/{course_id}/documents").json()["items"]
                    ) for course_id in ["library", "other"])
                    if done:
                        break
                    if time.monotonic() > deadline:
                        raise RuntimeError("Initial extraction did not finish")
                    time.sleep(0.1)
            result = subprocess.run(
                [str(node), "tools/browser_check_round3.cjs"], cwd=ROOT, env=environment,
                timeout=180, capture_output=True, text=True, encoding="utf-8", **flags,
            )
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                raise SystemExit(result.returncode)
        finally:
            process.kill()
            process.wait(timeout=5)


if __name__ == "__main__":
    main()
