"""Review acceptance on an isolated library, followed by a real server restart."""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.main import create_app
from app.storage import Storage


def wait_until(callback, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = callback()
            if value:
                return value
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise AssertionError("Acceptance condition timed out")


def serve(data, port):
    import uvicorn
    uvicorn.run(create_app(data), host="127.0.0.1", port=port, log_level="warning")


def main():
    round_name = os.environ.get("ACCEPTANCE_ROUND", "round7")
    target = ROOT.parent.parent / "work" / f"{round_name}-review-{uuid.uuid4().hex[:8]}"
    target.mkdir(parents=True)
    storage = Storage(target / "data")
    evidence = ROOT / f"docs/screenshots/{round_name}/review"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    environment = os.environ.copy()
    environment.update(TEST_BASE_URL=url, TEST_EVIDENCE_DIR=str(evidence),
                       ROUND7_BROWSER_RESULT=str(target / "browser-result.json"))
    node = os.environ.get("NODE_BINARY", "node")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (target / "server.log").open("wb") as log, httpx.Client(base_url=url, timeout=25, trust_env=False) as client:
        def launch():
            child = subprocess.Popen(
                [sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                 "--serve", str(storage.root), "--port", str(port)],
                cwd=ROOT, env=environment, stdout=log, stderr=log, **flags,
            )
            wait_until(lambda: client.get("/api/health").status_code == 200)
            return child

        def browser():
            result = subprocess.run([str(node), "tools/browser_check_round7.cjs"], cwd=ROOT, env=environment,
                                    capture_output=True, text=True, encoding="utf-8", timeout=240, **flags)
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0, "Round-seven browser check failed"

        try:
            process = launch()
            course = client.post("/api/demo").json()["id"]
            wait_until(lambda: client.get(f"/api/courses/{course}/documents").json()["items"]
                       and client.get(f"/api/courses/{course}/documents").json()["items"][0]["text_status"] == "COMPLETE")
            document = client.get(f"/api/courses/{course}/documents").json()["items"][0]["id"]
            other = client.post("/api/courses", json={"name": "复习隔离课程"}).json()["id"]
            environment.update(ROUND7_COURSE=course, ROUND7_DOCUMENT=document, ROUND7_OTHER=other)
            browser()
            selected = client.get(f"/api/courses/{course}/review-items", params={"status": "ALL"}).json()
            details = [client.get(f"/api/courses/{course}/review-items/{i['id']}").json() for i in selected["items"]]
            sessions = [client.get(f"/api/courses/{course}/review-sessions/{s['id']}").json()
                        for s in client.get(f"/api/courses/{course}/review-sessions").json()["items"]]
            tables = ("courses", "documents", "document_pages", "qa_jobs", "exercise_sets",
                      "exercise_attempts", "review_items", "review_sessions", "review_answers")
            rows = {t: storage.query(f"SELECT * FROM {t} ORDER BY rowid") for t in tables}
            original = storage.file_path(document).read_bytes()
            process.kill()
            process.wait(timeout=5)
            process = launch()
            for t in tables:
                assert storage.query(f"SELECT * FROM {t} ORDER BY rowid") == rows[t], f"Restart changed {t}"
            assert client.get(f"/api/courses/{course}/review-items", params={"status": "ALL"}).json() == selected
            for item in details:
                assert client.get(f"/api/courses/{course}/review-items/{item['id']}").json() == item
            for session in sessions:
                assert client.get(f"/api/courses/{course}/review-sessions/{session['id']}").json() == session
            assert client.get(f"/api/documents/{document}/file?download=true").content == original
            assert client.get(f"/api/documents/{document}/pages/2").content.startswith(b"\x89PNG")
            assert client.get(f"/api/courses/{course}/search", params={"q": "进程通常"}).json()["total"]
            environment["ROUND7_RESTART_ONLY"] = "1"
            browser()
            output = {"status": "PASS", "items": len(details), "sessions": len(sessions),
                      "tables": {t: len(rows[t]) for t in tables}, "directory": str(target)}
            output_path = ROOT / f"docs/evaluations/{round_name}/review-browser.json"
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(output, ensure_ascii=False))
        finally:
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=Path)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.serve:
        serve(args.serve, args.port)
    else:
        main()
