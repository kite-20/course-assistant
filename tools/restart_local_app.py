"""Restart only this project's local service, without changing its data."""

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--stop-only", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        raise RuntimeError("端口必须是 1 到 65535 之间的整数。")
    from app.storage import Storage
    storage = Storage()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{args.port}"
    try:
        with opener.open(url + "/api/health", timeout=2) as response:
            health = json.load(response)
    except (OSError, ValueError):
        health = None
    if health and (health.get("app") != "zhiye-course-library"
                   or Path(health.get("project_directory", "")) != ROOT
                   or Path(health.get("data_directory", "")) != storage.root):
        raise RuntimeError("这个端口属于其他服务、其他资料库或旧版本，请先核对，未停止任何服务。")
    if health:
        try:
            with opener.open(url + "/api/backups/status", timeout=2) as response:
                maintenance = json.load(response)
        except (OSError, ValueError):
            raise RuntimeError("暂时无法确认资料库操作状态，未停止服务。请稍后重试。") from None
        if maintenance.get("phase") in {"backing_up", "checking", "restoring"}:
            raise RuntimeError("备份、检查或恢复仍在进行，请等待完成后再停止或重启。")
    if storage.database.exists():
        with storage.connect() as db:
            if db.execute(
                """SELECT (SELECT COUNT(*) FROM documents WHERE status IN ('QUEUED','PROCESSING')
                   OR text_status IN ('QUEUED','PROCESSING')) +
                   (SELECT COUNT(*) FROM qa_jobs WHERE status IN ('QUEUED','RETRIEVING','ANSWERING'))"""
            ).fetchone()[0]:
                raise RuntimeError("资料处理或问答仍在进行，请等待任务结束后再重启。")
    stopped = []
    for process in psutil.process_iter(["pid", "name", "cmdline", "cwd"]):
        try:
            arguments = process.info["cmdline"] or []
            if (
                process.pid != psutil.Process().pid
                and process.info["cwd"] and Path(process.info["cwd"]).resolve() == ROOT
                and "run.py" in arguments and "--port" in arguments
                and arguments[arguments.index("--port") + 1] == str(args.port)
                and process.info["name"] in {"python.exe", "pythonw.exe"}
            ):
                process.terminate()
                process.wait(timeout=10)
                stopped.append(process.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, IndexError):
            continue
    if health and not stopped:
        raise RuntimeError("服务正在运行，但无法确认其启动进程，未强行停止。请使用原启动窗口的 Ctrl+C。")
    if args.stop_only:
        print(json.dumps({"stopped_pids": stopped, "status": "stopped" if stopped else "already_stopped"},
                         ensure_ascii=False))
        return
    logs = ROOT / "data/logs"
    logs.mkdir(parents=True, exist_ok=True)
    logfile = logs / f"server-{datetime.now():%Y%m%d-%H%M%S}.log"
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    executable = str(pythonw) if pythonw.is_file() else sys.executable
    flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if sys.platform == "win32" else 0
    with logfile.open("ab") as log:
        process = subprocess.Popen(
            [executable, "-X", "utf8", "run.py", "--port", str(args.port)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            creationflags=flags, close_fds=True,
        )
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            with opener.open(url + "/api/health", timeout=2) as response:
                health = json.load(response)
            if (health.get("version") == "1.0.0" and health.get("data_directory") == str(storage.root)
                    and process.poll() is None):
                print(json.dumps(
                    {"stopped_pids": stopped, "pid": process.pid, "health": health,
                     "url": url, "log": str(logfile)},
                    ensure_ascii=False,
                ))
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    raise RuntimeError(f"Service did not start; inspect {logfile}")


if __name__ == "__main__":
    main()
