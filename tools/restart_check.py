"""Verify an actual process crash/restart, against an isolated local directory."""

import hashlib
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
WORK = ROOT.parent.parent / "work"


def wait_until(callback, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = callback()
            if value:
                return value
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise AssertionError("Service did not reach expected state")


def main():
    check_root = WORK / f"restart-check-{uuid.uuid4().hex[:8]}"
    check_root.mkdir(parents=True)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment = os.environ.copy()
    environment["COURSE_DATA_DIR"] = str(check_root / "data")
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    logs = (check_root / "server.log").open("wb")

    def launch():
        child = subprocess.Popen(
            [sys.executable, "-X", "utf8", "run.py", "--port", str(port)],
            cwd=ROOT, env=environment, stdout=logs, stderr=logs, **kwargs,
        )
        wait_until(lambda: client.get("/api/health").status_code == 200)
        assert child.poll() is None
        return child

    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=15) as client:
        process = None
        try:
            process = launch()
            course = client.post("/api/courses", json={"name": "真实重启验收"}).json()
            source = (ROOT / "assets" / "操作系统导学（示例）.pdf").read_bytes()
            response = client.post(
                f"/api/courses/{course['id']}/documents",
                files={"file": ("restart.pdf", source, "application/pdf")},
            )
            assert response.status_code == 202
            document = response.json()

            def ready():
                documents = client.get(f"/api/courses/{course['id']}/documents").json()["items"]
                return documents and documents[0]["status"] == "READY"

            def text_ready():
                documents = client.get(f"/api/courses/{course['id']}/documents").json()["items"]
                return documents and documents[0]["text_status"] == "COMPLETE"

            wait_until(ready)
            wait_until(text_ready)
            text_url = f"/api/documents/{document['id']}/pages/2/text"
            original_text = client.get(text_url).json()
            assert "进程与线程" in original_text["page"]["text"]
            search_url = f"/api/courses/{course['id']}/search"
            original_search = client.get(search_url, params={"q": "进程通常"}).json()
            assert original_search["items"][0]["page_number"] == 2
            process.kill()
            process.wait(timeout=5)
            process = launch()
            assert client.get(text_url).json() == original_text
            assert client.get(search_url, params={"q": "进程通常"}).json() == original_search
            # Simulate a task interrupted after one committed page.
            with sqlite3.connect(check_root / "data" / "library.sqlite3") as db:
                db.execute(
                    """UPDATE documents SET text_status='PROCESSING',text_processed_pages=1,
                       text_pages=1,text_empty_pages=0,text_failed_pages=0"""
                )
                db.execute("DELETE FROM document_pages WHERE page_number>1")
            process.kill()
            process.wait(timeout=5)
            process = launch()
            wait_until(text_ready)
            recovered = client.get(text_url).json()
            assert recovered["run_id"] != original_text["run_id"]
            assert recovered["page"]["text"] == original_text["page"]["text"]
            assert recovered["processed_pages"] == 3
            recovered_search = client.get(search_url, params={"q": "进程通常"}).json()
            assert recovered_search["items"][0]["run_id"] == recovered["run_id"]
            assert recovered_search["items"][0]["page_number"] == 2
            with sqlite3.connect(check_root / "data" / "library.sqlite3") as db:
                db.execute("UPDATE documents SET status='PROCESSING',page_count=NULL")
            process.kill()
            process.wait(timeout=5)
            process = launch()
            wait_until(ready)
            courses = client.get("/api/courses").json()["items"]
            assert courses[0]["id"] == course["id"]
            documents = client.get(f"/api/courses/{course['id']}/documents").json()["items"]
            assert documents[0]["id"] == document["id"]
            assert documents[0]["page_count"] == 3
            downloaded = client.get(f"/api/documents/{document['id']}/file").content
            assert hashlib.sha256(downloaded).digest() == hashlib.sha256(source).digest()
            print(
                "PASS: actual process restarts retained course/file IDs, PDF bytes and page text; "
                "search results persisted; interrupted inspection and text extraction recovered with a new run ID."
            )
        finally:
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            logs.close()


if __name__ == "__main__":
    main()
