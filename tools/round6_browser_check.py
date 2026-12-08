"""Run cloze acceptance against an isolated library, including a real restart."""

import argparse
import hashlib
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
from app.storage import Storage, utc_now
from tests.pdf_factory import make_pdf


def wait_until(callback, timeout=20):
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
    app = create_app(data)
    real = app.state.exercises.generate
    failed = False

    def generate(course, document, count, request_id):
        nonlocal failed
        # Transport fault only in this isolated test process. The real app has no switch.
        if count == 19 and not failed:
            from fastapi import HTTPException
            failed = True
            raise HTTPException(503, "验收模拟：资料库暂时繁忙，请重试。")
        return real(course, document, count, request_id)

    app.state.exercises.generate = generate
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main():
    target = ROOT.parent.parent / "work" / f"round6-browser-{uuid.uuid4().hex[:8]}"
    target.mkdir(parents=True)
    storage = Storage(target / "data")
    evidence = ROOT / "docs/screenshots/round6"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    environment = os.environ.copy()
    environment.update(TEST_BASE_URL=url, TEST_EVIDENCE_DIR=str(evidence),
                       ROUND6_BROWSER_RESULT=str(target / "browser-result.json"))
    node = os.environ.get("NODE_BINARY", "node")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (target / "server.log").open("wb") as log, httpx.Client(base_url=url, timeout=20, trust_env=False) as client:
        def launch():
            child = subprocess.Popen(
                [sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                 "--serve", str(storage.root), "--port", str(port)],
                cwd=ROOT, env=environment, stdout=log, stderr=log, **flags,
            )
            wait_until(lambda: client.get("/api/health").status_code == 200)
            return child

        try:
            process = launch()
            course = client.post("/api/demo").json()["id"]

            def ready():
                docs = client.get(f"/api/courses/{course}/documents").json()["items"]
                return docs and docs[0]["text_status"] == "COMPLETE"

            wait_until(ready)
            document = client.get(f"/api/courses/{course}/documents").json()["items"][0]["id"]
            other = client.post("/api/courses", json={"name": "隔离课程"}).json()["id"]
            upload = client.post(f"/api/courses/{course}/documents", files={
                "file": ("扫描资料.pdf", make_pdf(["__IMAGE_ONLY__"]), "application/pdf"),
            })
            scan = upload.json()["id"]
            wait_until(lambda: next(d for d in client.get(f"/api/courses/{course}/documents").json()["items"]
                                    if d["id"] == scan)["text_status"] == "NO_TEXT")
            # Ready text with no definitional statements exercises the material-insufficient state.
            upload = client.post(f"/api/courses/{course}/documents", files={
                "file": ("无适合句子.pdf", make_pdf(["A plain descriptive paragraph."]), "application/pdf"),
            })
            unsuitable = upload.json()["id"]
            wait_until(lambda: next(d for d in client.get(f"/api/courses/{course}/documents").json()["items"]
                                    if d["id"] == unsuitable)["text_status"] == "COMPLETE")
            environment.update(ROUND6_COURSE=course, ROUND6_DOCUMENT=document,
                               ROUND6_OTHER=other, ROUND6_UNSUITABLE=unsuitable)
            result = subprocess.run([str(node), "tools/browser_check_round6.cjs"], cwd=ROOT, env=environment,
                                    capture_output=True, text=True, encoding="utf-8", timeout=200, **flags)
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0, "Round-six browser check failed"
            sets = client.get(f"/api/courses/{course}/exercises").json()["items"]
            saved = [client.get(f"/api/courses/{course}/exercises/{s['id']}").json() for s in sets]
            attempts = []
            for exercise in saved:
                for attempt in exercise["attempts"]:
                    detail = client.get(f"/api/courses/{course}/exercises/{exercise['id']}",
                                        params={"attempt_id": attempt["id"]}).json()
                    attempts.append(detail)
            original = storage.file_path(document).read_bytes()
            process.kill()
            process.wait(timeout=5)
            process = launch()
            for detail in attempts + saved:
                params = {"attempt_id": detail["attempt"]["id"]} if detail["attempt"] else {}
                actual = client.get(f"/api/courses/{course}/exercises/{detail['id']}", params=params).json()
                assert actual == detail, "Restart changed an exercise snapshot or attempt"
            assert client.get(f"/api/documents/{document}/file?download=true").content == original
            assert client.get(f"/api/documents/{document}/pages/2").content.startswith(b"\x89PNG")
            assert client.get(f"/api/courses/{course}/search", params={"q": "进程通常"}).json()["total"]
            # Restart browser in the same persistent storage state to confirm restored UI.
            environment["ROUND6_RESTART_ONLY"] = "1"
            result = subprocess.run([str(node), "tools/browser_check_round6.cjs"], cwd=ROOT, env=environment,
                                    capture_output=True, text=True, encoding="utf-8", timeout=60, **flags)
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0
            output = {"status": "PASS", "sets": len(saved), "attempts": len(attempts),
                      "original_sha256": hashlib.sha256(original).hexdigest(),
                      "directory": str(target)}
            (target / "result.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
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
