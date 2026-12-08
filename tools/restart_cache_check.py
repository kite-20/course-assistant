"""Restart this local app and verify real persisted vectors reproduce evidence."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def run(course, output, port):
    base = f"http://127.0.0.1:{port}"

    def search():
        with httpx.Client(base_url=base, timeout=300, trust_env=False) as client:
            client.headers["X-Library-Generation"] = client.get("/api/backups/status").json()["generation"]
            response = client.post(f"/api/rag/courses/{course}/search", json={
                "question": "进程控制块的作用是什么？", "mode": "hybrid", "top_k": 5,
            })
            response.raise_for_status()
            return response.json()

    before = search()
    restarted = subprocess.run(
        [sys.executable, str(ROOT / "tools/restart_local_app.py"), "--port", str(port)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    if restarted.returncode:
        raise RuntimeError("Project restart failed; inspect local server logs.")
    after = search()
    assert after["diagnostics"]["index_cache"] == "database"
    assert before["revision"] == after["revision"]
    assert before["diagnostics"]["embedding"] == after["diagnostics"]["embedding"]
    assert [s["chunk_id"] for s in before["sources"]] == [s["chunk_id"] for s in after["sources"]]
    for left, right in zip(before["sources"], after["sources"]):
        assert left["text_hash"] == right["text_hash"]
        assert left["page_number"] == right["page_number"]
        assert abs(left["score"] - right["score"]) < 1e-6
    report = {
        "status": "PASS", "real_process_restart": True, "post_restart_index_cache": "database",
        "chunks": after["diagnostics"]["chunks"], "sources": len(after["sources"]),
        "embedding_fingerprint_equal": True, "source_revision_equal": True,
        "ranked_chunks_and_pages_equal": True, "ranking_score_tolerance": 1e-6,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--course", required=True)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.course, args.output, args.port)
