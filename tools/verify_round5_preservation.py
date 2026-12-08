"""Read-only comparison of all pre-existing rows and PDF bytes after upgrade."""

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
    result = {"tables": {}, "uploads": {}, "backup": str(args.backup.resolve())}
    with sqlite3.connect(args.backup / "library.sqlite3") as old, storage.connect() as current:
        for table in ("courses", "documents", "document_pages", "qa_jobs"):
            columns = ",".join(f'"{row[1]}"' for row in old.execute(f"PRAGMA table_info({table})"))
            query = f"SELECT {columns} FROM {table} ORDER BY rowid"
            before = old.execute(query).fetchall()
            after = [tuple(row) for row in current.execute(query)]
            assert after == before, f"Existing {table} rows changed"
            result["tables"][table] = {"rows": len(before), "unchanged": True}
        result["schema"] = current.execute("PRAGMA user_version").fetchone()[0]
        assert result["schema"] == 4
    for old_pdf in (args.backup / "uploads").glob("*.pdf"):
        target = storage.uploads / old_pdf.name
        old_digest = hashlib.sha256(old_pdf.read_bytes()).hexdigest()
        assert hashlib.sha256(target.read_bytes()).hexdigest() == old_digest
        result["uploads"][old_pdf.name] = old_digest
    with httpx.Client(base_url="http://127.0.0.1:8765", timeout=30, trust_env=False) as client:
        result["health"] = client.get("/api/health").json()
        assert result["health"]["version"] == "0.5.0"
        result["model"] = client.get("/api/qa/config").json()
        assert result["model"]["available"]
        documents = storage.query("SELECT id,course_id FROM documents WHERE status='READY'")
        for document in documents:
            original = storage.file_path(document["id"]).read_bytes()
            assert client.get(f"/api/documents/{document['id']}/file?download=true").content == original
            assert client.get(f"/api/documents/{document['id']}/pages/2").content.startswith(b"\x89PNG")
            search = client.get(f"/api/courses/{document['course_id']}/search", params={"q": "进程通常"}).json()
            assert any(item["document_id"] == document["id"] and item["page_number"] == 2
                       for item in search["items"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
