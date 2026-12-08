"""Full workflow from an empty isolated library, with audited local inference."""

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
from app.local_model import ModelError
from app.storage import Storage
from tests.test_backups import rows
from tools.round7_browser_check import wait_until


def serve(data, port):
    import uvicorn
    app = create_app(data)
    real = app.state.qa.generator
    failed = set()

    def generate(question, sources):
        if "服务故障验收" in question and question not in failed:
            failed.add(question)
            raise ModelError("验收模拟：无法连接本机 Ollama，请恢复后重试。")
        if "回答核对验收" in question:
            return {"insufficient": False, "claims": [{"source_id": 1, "text": "线程不共享任何资源。"}]}
        started = time.monotonic()
        result = real(question.split("？")[0] + "？", sources)
        entry = {"question": question, "elapsed_seconds": round(time.monotonic() - started, 2),
                 "model": "qwen2:1.5b", "real_local_inference": True,
                 "sources": sources, "raw_result": result}
        with (data.parent / "real-model.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return result

    app.state.qa.generator = generate
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main():
    round_name = os.environ.get("ACCEPTANCE_ROUND", "round10")
    if round_name not in {"round10", "round19"}:
        raise ValueError("Unsupported acceptance round.")
    output = ROOT / f"docs/evaluations/{round_name}/workflow.json"
    if round_name != "round10" and output.exists():
        raise FileExistsError("Do not replace previous acceptance evidence.")
    target = ROOT.parent.parent / "work" / f"{round_name}-workflow-{uuid.uuid4().hex[:8]}"
    target.mkdir(parents=True)
    data = target / "data"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    environment = os.environ.copy()
    environment.update(TEST_BASE_URL=url, TEST_EVIDENCE_DIR=str(ROOT / f"docs/screenshots/{round_name}/workflow"),
                       ROUND10_RESULT=str(target / "browser-result.json"))
    node = os.environ.get("NODE_BINARY", "node")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (target / "server.log").open("ab") as log, httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        def launch():
            child = subprocess.Popen([sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                                      "--serve", str(data), "--port", str(port)],
                                     cwd=ROOT, env=environment, stdout=log, stderr=log, **flags)
            wait_until(lambda: client.get("/api/health").status_code == 200)
            return child

        def browser():
            result = subprocess.run([str(node), "tools/browser_check_round10.cjs"], cwd=ROOT, env=environment,
                                    capture_output=True, text=True, encoding="utf-8", timeout=420, **flags)
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0, "Round ten workflow failed"

        try:
            process = launch()
            with httpx.Client(trust_env=False) as local:
                tags = local.get("http://127.0.0.1:11434/api/tags").json()
            browser()
            expected = rows(Storage(data))
            saved = json.loads((target / "browser-result.json").read_text(encoding="utf-8"))
            course, document = saved["course"], saved["document"]
            overview = client.get(f"/api/courses/{course}/overview").json()
            pdf = client.get(f"/api/documents/{document}/file?download=true").content
            process.terminate()
            process.wait(timeout=15)
            process = launch()
            assert rows(Storage(data)) == expected
            assert client.get(f"/api/courses/{course}/overview").json() == overview
            assert client.get(f"/api/documents/{document}/file?download=true").content == pdf
            environment["ROUND10_RESTART_ONLY"] = "1"
            browser()
            calls = [json.loads(line) for line in (target / "real-model.jsonl").read_text(encoding="utf-8").splitlines()]
            report = {**saved, "directory": str(target), "status": "PASS",
                      "all_ten_tables_exact_after_restart": True, "overview_exact_after_restart": True,
                      "original_pdf_sha256": hashlib.sha256(pdf).hexdigest(),
                      "installed_model": next(m for m in tags["models"] if m["name"] == "qwen2:1.5b"),
                      "real_model_calls": calls, "saved_qa_fixtures": 0}
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"status": "PASS", "directory": str(target),
                              "real_model_calls": len(calls), "all_tables_preserved": True}, ensure_ascii=False))
        finally:
            if process and process.poll() is None:
                process.terminate()
                process.wait(timeout=15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=Path)
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.serve:
        serve(args.serve, args.port)
    else:
        main()
