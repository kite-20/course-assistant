"""Compare every existing table and original PDF with the round-eight backup."""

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
    with sqlite3.connect(args.backup / "library.sqlite3") as old, storage.connect() as current:
        tables = [r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for table in tables:
            query = f'SELECT * FROM "{table}" ORDER BY rowid'
            before, after = old.execute(query).fetchall(), [tuple(row) for row in current.execute(query)]
            assert after == before, f"Existing {table} rows changed"
            report["tables"][table] = {"rows": len(before), "all_fields_unchanged": True}
        old_schema = old.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        new_schema = [tuple(r) for r in current.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name")]
        assert old_schema == new_schema
        assert old.execute("PRAGMA user_version").fetchone()[0] == current.execute("PRAGMA user_version").fetchone()[0] == 6
        report["schema_unchanged"] = True
    for pdf in (args.backup / "uploads").glob("*.pdf"):
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        assert hashlib.sha256((storage.uploads / pdf.name).read_bytes()).hexdigest() == digest
        report["uploads"][pdf.name] = digest
    with httpx.Client(base_url="http://127.0.0.1:8765", timeout=30, trust_env=False) as client:
        report["health"] = client.get("/api/health").json()
        assert report["health"]["version"] == "0.8.0"
        for course in client.get("/api/courses").json()["items"]:
            response = client.get(f"/api/courses/{course['id']}/overview")
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            assert response.json()["documents"]["total"] == course["document_count"]
        for doc in storage.query("SELECT id,course_id FROM documents WHERE status='READY'"):
            assert client.get(f"/api/documents/{doc['id']}/file?download=true").content == storage.file_path(doc["id"]).read_bytes()
            assert client.get(f"/api/documents/{doc['id']}/pages/2").content.startswith(b"\x89PNG")
            assert client.get(f"/api/courses/{doc['course_id']}/search", params={"q": "进程通常"}).json()["total"]
        report["production_read_only_checks"] = "PASS"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
