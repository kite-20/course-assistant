"""Verify real Windows entry points against an isolated data directory."""

import json
import os
import socket
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.storage import Storage
from tests.test_backups import rows
from tools.round7_browser_check import wait_until


def main():
    round_name = os.environ.get("ACCEPTANCE_ROUND", "round10")
    if round_name not in {"round10", "round19"}:
        raise ValueError("Unsupported acceptance round.")
    output = ROOT / f"docs/evaluations/{round_name}/startup.json"
    if round_name != "round10" and output.exists():
        raise FileExistsError("Do not replace previous acceptance evidence.")
    target = ROOT.parent.parent / "work" / f"{round_name}-startup-{uuid.uuid4().hex[:8]}"
    target.mkdir(parents=True)
    data = target / "data"
    env = os.environ.copy()
    env["COURSE_DATA_DIR"] = str(data)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW}
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "start.ps1"), "-Port", str(port)]
    url = f"http://127.0.0.1:{port}"
    env["TEST_BASE_URL"] = url
    env["TEST_EVIDENCE_DIR"] = str(ROOT / f"docs/screenshots/{round_name}/startup")

    def run(arguments, environment=env):
        result = subprocess.run(arguments, cwd=ROOT, env=environment, capture_output=True, timeout=35, **flags)
        return result.returncode, (result.stdout + result.stderr).decode("utf-8", errors="replace")

    def pids():
        found = []
        for p in psutil.process_iter(["cmdline", "cwd"]):
            try:
                args = p.info["cmdline"] or []
                if p.info["cwd"] == str(ROOT) and "run.py" in args and "--port" in args and args[args.index("--port") + 1] == str(port):
                    found.append(p.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, IndexError):
                pass
        return found

    foreground = None
    with (target / "server.log").open("ab") as log, httpx.Client(base_url=url, trust_env=False, timeout=3) as client:
        try:
            foreground = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=log, **flags)
            wait_until(lambda: client.get("/api/health").status_code == 200)
            assert client.get("/api/health").json()["data_directory"] == str(data)
            assert client.post("/api/courses", json={"name": "启动保存检查"}).status_code == 201
            expected = rows(Storage(data))
            before = pids()
            assert len(before) == 1, before
            code, text = run(command)
            assert code == 0 and "Already running:" in text, text
            assert pids() == before
            wrong_env = {**env, "COURSE_DATA_DIR": str(target / "other-data")}
            code, text = run(command, wrong_env)
            assert code != 0 and "occupied" in text, text
            assert not (target / "other-data/library.sqlite3").exists()
            # An unknown service on a port must not be mistaken for this library.
            with socket.socket() as occupied:
                occupied.bind(("127.0.0.1", 0))
                occupied.listen()
                code, text = run(command[:-1] + [str(occupied.getsockname()[1])])
                assert code != 0 and "occupied" in text, text
            class BusyService(BaseHTTPRequestHandler):
                def do_GET(self):
                    body = ({"app": "zhiye-course-library", "project_directory": str(ROOT),
                             "data_directory": str(data)} if self.path == "/api/health"
                            else {"phase": "restoring"})
                    payload = json.dumps(body).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)

                def log_message(self, *args):
                    pass

            with ThreadingHTTPServer(("127.0.0.1", 0), BusyService) as busy:
                busy_thread = threading.Thread(target=busy.serve_forever, daemon=True)
                busy_thread.start()
                try:
                    code, text = run([sys.executable, "-X", "utf8", "tools/restart_local_app.py",
                                      "--port", str(busy.server_port), "--stop-only"])
                    assert code != 0 and "备份、检查或恢复仍在进行" in text, text
                finally:
                    busy.shutdown()
                    busy_thread.join(timeout=2)
            assert pids() == before
            # Another port still cannot open the same data directory.
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                second = listener.getsockname()[1]
            code, text = run(command[:-1] + [str(second)])
            assert code != 0 and "RuntimeError" in text, text
            assert pids() == before
            node = os.environ.get("NODE_BINARY", "node")
            code, text = run([str(node), "tools/browser_check_round10_startup.cjs"])
            assert code == 0, text
            print(text)
            expected = rows(Storage(data))
            code, text = run(command + ["-Stop"])
            assert code == 0 and "stopped_pids" in text, text
            foreground.wait(timeout=10)
            assert not pids()
            code, text = run(command + ["-Stop"])
            assert code == 0 and "already_stopped" in text, text
            restart = [sys.executable, "-X", "utf8", "tools/restart_local_app.py", "--port", str(port)]
            code, text = run(restart)
            assert code == 0, text
            first = pids()
            assert len(first) == 1
            code, text = run(restart)
            assert code == 0 and pids() != first and len(pids()) == 1, text
            assert rows(Storage(data)) == expected
            report = {"status": "PASS", "directory": str(target), "first_start": True,
                      "duplicate_start_single_pid": True, "wrong_library_rejected": True,
                      "unknown_port_rejected": True, "same_library_second_port_rejected": True,
                      "stop_and_repeated_stop": True, "background_restart": True,
                      "all_rows_preserved": True, "chinese_network_error_and_retry": True,
                      "maintenance_stop_rejected_simulated_status": True}
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False))
        finally:
            run(command + ["-Stop"])
            if foreground and foreground.poll() is None:
                foreground.terminate()
                foreground.wait(timeout=5)


if __name__ == "__main__":
    main()
