"""Build/reuse specified course indexes through the real API, with bounded retries."""

import argparse
import json
import time
from pathlib import Path

import httpx


def run(base_url, courses, output):
    rows = []
    with httpx.Client(base_url=base_url, timeout=3600, trust_env=False) as client:
        client.headers["X-Library-Generation"] = client.get("/api/backups/status").json()["generation"]
        for course in courses:
            started = time.monotonic()
            for attempt in range(4):
                response = client.post(f"/api/rag/courses/{course}/search", json={
                    "question": "课程主要内容是什么？", "mode": "hybrid", "top_k": 1,
                })
                if response.status_code != 429:
                    break
                time.sleep(2)
            response.raise_for_status()
            body = response.json()
            assert all(source["course_id"] == course for source in body["sources"])
            rows.append({
                "course_id": course, "seconds": round(time.monotonic() - started, 3),
                "coverage": body["coverage"], "chunks": body["diagnostics"]["chunks"],
                "index_cache": body["diagnostics"]["index_cache"],
                "embedding_sha256": body["diagnostics"]["embedding"]["sha256"],
            })
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps({"courses": rows}, indent=2), encoding="utf-8")
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--course", action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.url, args.course, args.output)
