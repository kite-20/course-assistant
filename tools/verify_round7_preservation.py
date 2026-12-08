"""Read-only verification of all original records and uploaded PDF bytes."""

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.storage import Storage


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    storage = Storage()
    report = {"backup": str(args.backup.resolve()), "tables": {}, "uploads": {}}
    tables = ("courses", "documents", "document_pages", "qa_jobs", "exercise_sets", "exercise_attempts")
    with sqlite3.connect(args.backup / "library.sqlite3") as old, storage.connect() as current:
        for table in tables:
            columns = ",".join(f'"{row[1]}"' for row in old.execute(f"PRAGMA table_info({table})"))
            query = f"SELECT {columns} FROM {table} ORDER BY rowid"
            before, after = old.execute(query).fetchall(), [tuple(row) for row in current.execute(query)]
            assert after == before, f"Existing {table} rows changed"
            report["tables"][table] = {"rows": len(before), "all_fields_unchanged": True}
        for table in ("review_items", "review_sessions", "review_answers"):
            count = current.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert count == 0, f"No prior exercises; acceptance must not create production {table}"
            report["tables"][table] = {"rows": count}
        report["schema"] = current.execute("PRAGMA user_version").fetchone()[0]
        assert report["schema"] == 6
    for pdf in (args.backup / "uploads").glob("*.pdf"):
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        assert hashlib.sha256((storage.uploads / pdf.name).read_bytes()).hexdigest() == digest
        report["uploads"][pdf.name] = digest
    with httpx.Client(base_url="http://127.0.0.1:8765", timeout=30, trust_env=False) as client:
        report["health"] = client.get("/api/health").json()
        assert report["health"]["version"] == "0.7.0"
        for document in storage.query("SELECT id,course_id FROM documents WHERE status='READY'"):
            assert client.get(f"/api/documents/{document['id']}/file?download=true").content == storage.file_path(document["id"]).read_bytes()
            assert client.get(f"/api/documents/{document['id']}/pages/2").content.startswith(b"\x89PNG")
            assert client.get(f"/api/courses/{document['course_id']}/search", params={"q": "进程通常"}).json()["total"]
            options = client.get(f"/api/courses/{document['course_id']}/exercise-options").json()["items"]
            assert any(d["id"] == document["id"] and d["eligible"] for d in options)
            assert client.get(f"/api/courses/{document['course_id']}/review-items").json()["items"] == []
        report["production_read_only_checks"] = "PASS"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
