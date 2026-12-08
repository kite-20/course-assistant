"""Verify real HTTP upload, extraction, preview, duplicate and isolation behavior."""

import argparse
import hashlib
import json
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def run(base_url, output):
    payload = next((ROOT / "assets").glob("*.pdf")).read_bytes()
    with httpx.Client(base_url=base_url, timeout=60, trust_env=False) as client:
        health = client.get("/api/health")
        health.raise_for_status()
        assert health.json()["status"] == "ok"
        generation = client.get("/api/backups/status").json()["generation"]
        client.headers["X-Library-Generation"] = generation
        response = client.post("/api/courses", json={"name": "HTTP smoke " + uuid.uuid4().hex[:8]})
        assert response.status_code == 201, response.text
        course = response.json()["id"]
        response = client.post(f"/api/courses/{course}/documents",
                               files={"file": ("sample.pdf", payload, "application/pdf")})
        assert response.status_code == 202, response.text
        document = response.json()["id"]
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            docs = client.get(f"/api/courses/{course}/documents").json()["items"]
            row = next(d for d in docs if d["id"] == document)
            if row["status"] == "READY" and row["text_status"] == "COMPLETE":
                break
            assert row["status"] != "FAILED" and row["text_status"] != "FAILED", row
            time.sleep(0.2)
        else:
            raise TimeoutError("PDF extraction did not complete.")
        assert row["page_count"] == 3 and row["text_failed_pages"] == 0
        text = client.get(f"/api/documents/{document}/pages/2/text")
        assert "进程与线程" in text.json()["page"]["text"]
        preview = client.get(f"/api/documents/{document}/pages/2")
        assert preview.status_code == 200 and preview.content.startswith(b"\x89PNG"), preview.text[:100]
        downloaded = client.get(f"/api/documents/{document}/file")
        assert downloaded.status_code == 200
        assert hashlib.sha256(downloaded.content).digest() == hashlib.sha256(payload).digest()
        duplicate = client.post(f"/api/courses/{course}/documents",
                                files={"file": ("sample.pdf", payload, "application/pdf")})
        assert duplicate.status_code == 409, duplicate.text
        assert len(client.get(f"/api/courses/{course}/documents").json()["items"]) == 1
        invalid = client.post(f"/api/rag/courses/{course}/search",
                              json={"question": "进程是什么？", "top_k": 999})
        assert invalid.status_code == 422
        missing = client.post("/api/rag/courses/missing-course/search",
                              json={"question": "进程是什么？"})
        assert missing.status_code == 404
        report = {
            "status": "PASS", "health": "ok", "pdf_pages": 3,
            "upload_and_extraction": True, "physical_page_preview": True,
            "download_hash_equal": True, "duplicate_rejected": True,
            "invalid_top_k_rejected": True, "missing_course_rejected": True,
            "scope": "Real HTTP and PDF processing; semantic retrieval is tested separately.",
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.url, args.output)
