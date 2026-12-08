"""Round-five isolated browser acceptance; fault injection never enters the app."""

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

from app.local_model import ModelError
from app.main import create_app
from app.storage import utc_now
from tools.evaluate_round5 import corpus


def serve(root, port):
    import uvicorn

    app = create_app(root)
    real_generate = app.state.qa.generator
    next_fault = []

    @app.post("/_acceptance/fault/{kind}")
    def inject_fault(kind: str):
        if kind not in {"service", "validation"}:
            raise ValueError("Unknown acceptance fault")
        next_fault[:] = [kind]
        return {"queued": kind}

    def generate(question, sources):
        # Exercise the actual worker, persistence and UI using two local faults.
        # These branches only exist in this separate acceptance process.
        fault = next_fault.pop() if next_fault else None
        if fault == "service":
            raise ModelError("验收模拟：无法连接本机 Ollama，请恢复后重试。")
        if fault == "validation":
            return {"insufficient": False, "claims": [{"source_id": 1, "text": "线程不共享任何资源。"}]}
        started = time.monotonic()
        result = real_generate(question, sources)
        with (root.parent / "real-model.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"question": question, "sources": sources, "raw_result": result,
                                     "seconds": round(time.monotonic() - started, 3),
                                     "real_local_inference": True}, ensure_ascii=False) + "\n")
        return result

    app.state.qa.generator = generate
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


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


def main(label="round5"):
    check_root = ROOT.parent.parent / "work" / f"{label}-browser-{uuid.uuid4().hex[:8]}"
    storage = corpus(check_root / "data")
    with storage.connect() as db:
        db.execute("INSERT INTO courses(id,name,created_at) VALUES('empty','空课程',?)", (utc_now(),))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    environment = os.environ.copy()
    environment.update(
        TEST_BASE_URL=url, TEST_EVIDENCE_DIR=str(ROOT / f"docs/screenshots/{label}"),
        ROUND5_BROWSER_RESULT=str(check_root / "browser-result.json"),
    )
    node = os.environ.get("NODE_BINARY", "node")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (check_root / "server.log").open("wb") as log, httpx.Client(base_url=url, timeout=10, trust_env=False) as client:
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
            result = subprocess.run(
                [str(node), "tools/browser_check_round5.cjs"], cwd=ROOT, env=environment,
                capture_output=True, text=True, encoding="utf-8", timeout=240, **flags,
            )
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0, "Round-five browser check failed"
            jobs = client.get("/api/courses/evaluation/questions").json()["items"]
            saved = [client.get(f"/api/courses/evaluation/questions/{j['id']}").json() for j in jobs]
            original = storage.file_path("foundation").read_bytes()
            process.kill()
            process.wait(timeout=5)
            process = launch()
            for job in saved:
                assert client.get(f"/api/courses/evaluation/questions/{job['id']}").json() == job
            assert client.get("/api/documents/foundation/file?download=true").content == original
            assert client.get("/api/documents/foundation/pages/2").content.startswith(b"\x89PNG")
            search = client.get("/api/courses/evaluation/search", params={"q": "进程通常"}).json()
            assert search["items"] and search["items"][0]["page_number"] == 2
            (check_root / "result.json").write_text(json.dumps(
                {"status": "PASS", "records": len(saved), "work_directory": str(check_root)},
                ensure_ascii=False, indent=2,
            ), encoding="utf-8")
            if label != "round5":
                report = ROOT / f"docs/evaluations/{label}/browser.json"
                report.parent.mkdir(parents=True, exist_ok=True)
                report.write_text((check_root / "result.json").read_text(encoding="utf-8"), encoding="utf-8")
            print("PASS: restart preserves all answer states, diagnostics, stale checks and original bytes; preview and search")
            print(f"Evidence: {check_root}")
        finally:
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--label", choices=["round5", "round12", "round12-final", "round13"], default="round5")
    arguments = parser.parse_args()
    if arguments.serve:
        serve(arguments.serve, arguments.port)
    else:
        main(arguments.label)
