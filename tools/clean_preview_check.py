"""Start an isolated empty library, exercise the browser, then stop its process tree."""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]


def run(output):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    data = output / "data"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "COURSE_DATA_DIR": str(data), "COURSE_RETRIEVAL_MODE": "hybrid",
           "RAG_DATABASE_URL": "sqlite:///" + (data / "knowledge.sqlite3").as_posix(),
           "COURSE_API_URL": base, "BROWSER_EVIDENCE": str(output / "browser")}
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (output / "server.log").open("wb") as log:
        try:
            process = subprocess.Popen(
                [sys.executable, "run.py", "--port", str(port)], cwd=ROOT, env=env,
                stdout=log, stderr=log, **flags,
            )
            deadline = time.monotonic() + 60
            with httpx.Client(timeout=2, trust_env=False) as client:
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Isolated app exited before startup.")
                    try:
                        health = client.get(base + "/api/health")
                        if health.is_success:
                            body = health.json()
                            if (Path(body["project_directory"]) == ROOT
                                    and Path(body["data_directory"]) == data):
                                break
                    except httpx.HTTPError:
                        pass
                    time.sleep(.2)
                else:
                    raise TimeoutError("Isolated app did not start.")
                assert client.get(base + "/api/courses").json()["items"] == []
            subprocess.run(
                ["node", "tools/browser_check_release.cjs"], cwd=ROOT, env=env, check=True,
            )
            report = json.loads((output / "browser/report.json").read_text(encoding="utf-8"))
            assert report["status"] == "PASS"
            (output / "report.json").write_text(json.dumps({
                "status": "PASS", "initial_library_empty": True,
                "isolated_sqlite": True, "browser": report,
            }, indent=2), encoding="utf-8")
            print("Clean empty-library browser workflow: PASS", flush=True)
        finally:
            if process is not None:
                try:
                    parent = psutil.Process(process.pid)
                    descendants = parent.children(recursive=True)
                    for child in reversed(descendants):
                        try:
                            child.terminate()
                        except psutil.NoSuchProcess:
                            pass
                    parent.terminate()
                    _, alive = psutil.wait_procs([*descendants, parent], timeout=10)
                    for child in alive:
                        child.kill()
                except psutil.NoSuchProcess:
                    pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.output)
