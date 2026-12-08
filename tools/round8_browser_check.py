"""Isolated overview browser acceptance with exact counts and actual restart."""

import argparse
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.storage import Storage, utc_now
from app.retrieval import retrieve
from tools.round7_browser_check import wait_until, serve
from tests.pdf_factory import make_pdf


def main():
    round_name = os.environ.get("ACCEPTANCE_ROUND", "round8")
    target = ROOT.parent.parent / "work" / f"{round_name}-overview-{uuid.uuid4().hex[:8]}"
    target.mkdir(parents=True)
    storage = Storage(target / "data")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update(TEST_BASE_URL=url, TEST_EVIDENCE_DIR=str(ROOT / f"docs/screenshots/{round_name}/overview"),
               ROUND8_BROWSER_RESULT=str(target / "browser-result.json"))
    node = os.environ.get("NODE_BINARY", "node")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    process = None
    with (target / "server.log").open("wb") as log, httpx.Client(base_url=url, timeout=25, trust_env=False) as client:
        def launch():
            child = subprocess.Popen(
                [sys.executable, "-X", "utf8", str(Path(__file__).resolve()),
                 "--serve", str(storage.root), "--port", str(port)],
                cwd=ROOT, env=env, stdout=log, stderr=log, **flags,
            )
            wait_until(lambda: client.get("/api/health").status_code == 200)
            return child

        def browser():
            result = subprocess.run([str(node), "tools/browser_check_round8.cjs"], cwd=ROOT, env=env,
                                    capture_output=True, text=True, encoding="utf-8", timeout=200, **flags)
            print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, file=sys.stderr, end="")
            assert result.returncode == 0

        try:
            process = launch()
            course = client.post("/api/demo").json()["id"]
            api = f"/api/courses/{course}"
            wait_until(lambda: client.get(api + "/documents").json()["items"]
                       and client.get(api + "/documents").json()["items"][0]["text_status"] == "COMPLETE")
            document = client.get(api + "/documents").json()["items"][0]["id"]
            other = client.post("/api/courses", json={"name": "空课程（概览隔离）"}).json()["id"]
            scan = client.post(api + "/documents", files={
                "file": ("扫描讲义.pdf", make_pdf(["__IMAGE_ONLY__"]), "application/pdf"),
            }).json()["id"]
            wait_until(lambda: next(d for d in client.get(api + "/documents").json()["items"]
                                    if d["id"] == scan)["text_status"] == "NO_TEXT")
            exercise = client.post(api + "/exercises", json={
                "document_id": document, "count": 3, "request_id": uuid.uuid4().hex,
            }).json()
            exercise_path = api + "/exercises/" + exercise["id"]
            attempt = exercise["attempt"]["id"]
            client.post(exercise_path + f"/attempts/{attempt}/submit", json={"answers": {}}).raise_for_status()
            draft = client.post(exercise_path + "/attempts").json()
            client.put(exercise_path + f"/attempts/{draft['attempt']['id']}", json={
                "answers": {draft["questions"][0]["id"]: "原练习草稿"},
            }).raise_for_status()
            items = client.get(api + "/review-items").json()["items"]
            session = client.post(api + "/review-sessions", json={
                "item_ids": [r["id"] for r in items], "request_id": uuid.uuid4().hex,
            }).json()
            client.post(api + f"/review-sessions/{session['id']}/submit", json={"answers": {}}).raise_for_status()
            client.patch(api + f"/review-items/{items[0]['id']}", json={"status": "MASTERED"}).raise_for_status()
            client.patch(api + f"/review-items/{items[1]['id']}", json={"status": "REMOVED"}).raise_for_status()
            review_draft = client.post(api + "/review-sessions", json={
                "item_ids": [items[0]["id"], items[2]["id"]], "request_id": uuid.uuid4().hex,
            }).json()
            client.put(api + f"/review-sessions/{review_draft['id']}", json={
                "answers": {review_draft["questions"][0]["id"]: "复习草稿"},
            }).raise_for_status()
            # A fixture of an existing completed answer, not a call to inference.
            sources = retrieve(storage, course, "进程是什么？")["sources"]
            source = next(s for s in sources if "进程通常是" in s["text"])
            now = utc_now()
            with storage.connect() as db:
                db.execute(
                    """INSERT INTO qa_jobs(id,course_id,question,model,status,sources_json,claims_json,
                       created_at,updated_at) VALUES('saved-qa',?,'进程是什么？','qwen2:1.5b','COMPLETE',?,?,?,?)""",
                    (course, json.dumps([source], ensure_ascii=False),
                     json.dumps([{"source_id": source["source_id"], "text": source["text"], "quote": source["text"]}],
                                ensure_ascii=False), now, now),
                )
            env["ROUND8_FIXTURE"] = json.dumps({
                "course": course, "document": document, "scan": scan, "other": other,
                "exercise": exercise["id"], "attempt": attempt, "exerciseDraft": draft["attempt"]["id"],
                "session": session["id"], "reviewDraft": review_draft["id"],
                "mastered": items[0]["id"], "removed": items[1]["id"], "pending": items[2]["id"],
            })
            browser()
            expected = client.get(api + "/overview").json()
            tables = [r["name"] for r in storage.query("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            rows = {t: storage.query(f'SELECT * FROM "{t}" ORDER BY rowid') for t in tables}
            process.kill()
            process.wait(timeout=5)
            process = launch()
            assert client.get(api + "/overview").json() == expected
            assert {t: storage.query(f'SELECT * FROM "{t}" ORDER BY rowid') for t in tables} == rows
            assert client.get(f"/api/documents/{document}/file?download=true").content == storage.file_path(document).read_bytes()
            assert client.get(f"/api/documents/{document}/pages/2").content.startswith(b"\x89PNG")
            assert client.get(api + "/search", params={"q": "进程通常"}).json()["total"]
            env["ROUND8_RESTART_ONLY"] = "1"
            browser()
            output = {"status": "PASS", "directory": str(target), "overview": expected,
                      "all_tables_unchanged_after_restart": True, "inference_calls": 0}
            output_path = ROOT / f"docs/evaluations/{round_name}/overview-browser.json"
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"status": "PASS", "directory": str(target),
                              "practice": expected["practice"], "review": expected["review"]}, ensure_ascii=False))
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
