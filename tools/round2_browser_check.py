"""Run the round-two browser workflow against an isolated legacy-style library."""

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


def main():
    round_name = os.environ.get("ACCEPTANCE_ROUND", "round2")
    check_root = ROOT.parent.parent / "work" / f"{round_name}-extraction-{uuid.uuid4().hex[:8]}"
    fixtures = check_root / "fixtures"
    fixtures.mkdir(parents=True)
    storage = Storage(check_root / "data")
    storage.initialize()
    sample = next((ROOT / "assets").glob("*.pdf")).read_bytes()
    with storage.connect() as db:
        db.execute("INSERT INTO courses(id,name,created_at) VALUES('legacy','已有课程',?)", (utc_now(),))
        db.execute(
            """INSERT INTO documents(id,course_id,name,size_bytes,sha256,status,page_count,
               created_at,updated_at) VALUES('old-document','legacy','原有中文讲义.pdf',?,?,'READY',3,?,?)""",
            (len(sample), hashlib.sha256(sample).hexdigest(), utc_now(), utc_now()),
        )
    storage.file_path("old-document").write_bytes(sample)
    (fixtures / "text.pdf").write_bytes(make_pdf(["PAGE_ONE_PROCESS", "PAGE_TWO_THREAD", "PAGE_THREE_DEADLOCK"]))
    (fixtures / "mixed.pdf").write_bytes(make_pdf(["FIRST_PAGE_HAS_TEXT", None, "__IMAGE_ONLY__"]))
    (fixtures / "scan.pdf").write_bytes(make_pdf(["__IMAGE_ONLY__"]))
    (fixtures / "html.pdf").write_bytes(make_pdf(["<script>window.BAD_SCRIPT=true</script>"]))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment = os.environ.copy()
    environment["COURSE_DATA_DIR"] = str(storage.root)
    environment["TEST_BASE_URL"] = f"http://127.0.0.1:{port}"
    environment["ROUND2_FIXTURES"] = str(fixtures)
    environment["TEST_EVIDENCE_DIR"] = str(ROOT / f"docs/screenshots/{round_name}/extraction")
    process_flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    node = os.environ.get("NODE_BINARY", "node")
    with (check_root / "server.log").open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "run.py", "--port", str(port)],
            cwd=ROOT, env=environment, stdout=log, stderr=log, **process_flags,
        )
        try:
            with httpx.Client(timeout=2) as client:
                deadline = time.monotonic() + 15
                while True:
                    try:
                        if client.get(environment["TEST_BASE_URL"] + "/api/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() > deadline:
                        raise RuntimeError("Test server failed to start")
                    time.sleep(0.1)
            result = subprocess.run(
                [str(node), "tools/browser_check_round2.cjs"],
                cwd=ROOT, env=environment, timeout=120,
                capture_output=True, text=True, encoding="utf-8", **process_flags,
            )
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr)
            if result.returncode:
                raise SystemExit(result.returncode)
            print(f"Evidence: {check_root}")
        finally:
            process.kill()
            process.wait(timeout=5)


if __name__ == "__main__":
    main()

