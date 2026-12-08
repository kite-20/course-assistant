"""Exercise the real backup UI, abrupt restore interruption, and actual restart."""

import argparse
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.main import create_app
from app.storage import Storage
from tests.test_backups import rich, rows
from tests.pdf_factory import make_pdf
from tools.round7_browser_check import wait_until


def serve(data, port, crash_stage=None):
    import uvicorn
    app = create_app(data)
    app.state.qa.generator = lambda *args: (_ for _ in ()).throw(RuntimeError("Inference forbidden in acceptance"))
    if crash_stage:
        def crash(stage):
            if stage == crash_stage:
                os._exit(73)
        app.state.backups.checkpoint = crash
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main():
    round_name = os.environ.get("ACCEPTANCE_ROUND", "round9")
    target = ROOT.parent.parent / "work" / f"{round_name}-backup-{uuid.uuid4().hex[:8]}"
    target.mkdir(parents=True)
    data = target / "data"
    app = create_app(data)
    with TestClient(app) as client:
        course, document, exercise, _ = rich(client, app)
        expected = rows(app.state.storage)
        expected_overview = client.get(f"/api/courses/{course}/overview").json()
    storage = Storage(data)
    original = storage.file_path(document).read_bytes()
    upload = target / "new-upload.pdf"
    upload.write_bytes(make_pdf(["A process is an execution of a program."]))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    environment = os.environ.copy()
    environment.update(TEST_BASE_URL=url, TEST_EVIDENCE_DIR=str(ROOT / f"docs/screenshots/{round_name}/backup"),
                       ROUND9_EXPORTED=str(target / "exported.zip"),
                       ROUND9_UPLOAD_PDF=str(upload),
                       ROUND9_FIXTURE=json.dumps({"course": course, "document": document, "exercise": exercise["id"]}),
                       ROUND9_BROWSER_RESULT=str(target / "browser-result.json"))
    node = os.environ.get("NODE_BINARY", "node")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (target / "server.log").open("ab") as log, httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        def launch(crash=None):
            arguments = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                         "--serve", str(data), "--port", str(port)]
            if crash:
                arguments += ["--crash-stage", crash]
            child = subprocess.Popen(arguments, cwd=ROOT, env=environment, stdout=log, stderr=log, **flags)
            wait_until(lambda: client.get("/api/health").status_code == 200)
            return child

        def browser():
            result = subprocess.run([str(node), "tools/browser_check_round9.cjs"], cwd=ROOT,
                                    env=environment, capture_output=True, text=True, encoding="utf-8",
                                    timeout=240, **flags)
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0, "Round nine browser acceptance failed"

        try:
            process = launch()
            browser()
            assert rows(storage) == expected
            assert storage.file_path(document).read_bytes() == original
            assert client.get(f"/api/courses/{course}/overview").json() == expected_overview
            process.kill()
            process.wait(timeout=5)
            process = launch()
            assert rows(storage) == expected
            assert client.get(f"/api/courses/{course}/overview").json() == expected_overview
            environment["ROUND9_RESTART_ONLY"] = "1"
            browser()
            generation = client.get("/api/backups/status").json()["generation"]
            client.headers["X-Library-Generation"] = generation
            client.post("/api/courses", json={"name": "中断恢复必须保留此课程"}).raise_for_status()
            before_crash = rows(storage)
            process.kill()
            process.wait(timeout=5)
            process = launch("installed:uploads")
            checked = client.post("/api/backups/check", files={
                "file": ("backup.zip", (target / "exported.zip").read_bytes()),
            }).json()
            try:
                client.post(f"/api/backups/checks/{checked['token']}/restore", json={
                    "confirmed": True, "generation": generation,
                })
                raise AssertionError("The isolated restore process should have died")
            except (httpx.RemoteProtocolError, httpx.ReadError):
                pass
            process.wait(timeout=5)
            assert process.returncode == 73
            assert (data / ".restore-transaction").exists()
            process = launch()
            assert rows(storage) == before_crash
            assert storage.file_path(document).read_bytes() == original
            assert client.get(f"/api/courses/{course}/overview").json() == expected_overview
            assert not (data / ".restore-transaction").exists()
            # Restore to the frozen snapshot again, then restart and compare all ten tables.
            checked = client.post("/api/backups/check", files={
                "file": ("backup.zip", (target / "exported.zip").read_bytes()),
            }).json()
            result = client.post(f"/api/backups/checks/{checked['token']}/restore", json={
                "confirmed": True, "generation": generation,
            })
            result.raise_for_status()
            assert rows(storage) == expected
            process.kill()
            process.wait(timeout=5)
            process = launch()
            assert rows(storage) == expected
            report = json.loads((target / "browser-result.json").read_text())
            report.update(directory=str(target), all_ten_tables_exact=True, pdf_bytes_exact=True,
                          overview_exact=True, actual_restart=True, abrupt_restore_exit=73,
                          interrupted_restore_rolled_back=True, final_rows={k: len(v) for k, v in expected.items()})
            report_path = ROOT / f"docs/evaluations/{round_name}/backup-browser.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--crash-stage")
    args = parser.parse_args()
    if args.serve:
        serve(args.serve, args.port, args.crash_stage)
    else:
        main()
