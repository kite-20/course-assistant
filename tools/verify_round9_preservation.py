"""Read-only production checks and a real export/check, never production restore."""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.storage import Storage
from tests.test_backups import rows


def main():
    baseline = ROOT.parent.parent / "work/round9-baseline-20261110-001215"
    storage = Storage()
    report = {"baseline": str(baseline), "tables": {}, "uploads": {}, "production_restore": False}
    with closing(sqlite3.connect(baseline / "library.sqlite3")) as old, storage.connect() as db:
        for name, current in rows(storage).items():
            expected = old.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall()
            assert [tuple(r.values()) for r in current] == expected, name
            report["tables"][name] = {"rows": len(expected), "all_fields_unchanged": True}
        assert old.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall() == [
            tuple(r) for r in db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name")
        ]
        report["schema_unchanged"] = True
    for path in (baseline / "uploads").glob("*.pdf"):
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        assert hashlib.sha256((storage.uploads / path.name).read_bytes()).hexdigest() == checksum
        report["uploads"][path.name] = checksum
    before = rows(storage)
    with httpx.Client(base_url="http://127.0.0.1:8765", timeout=40, trust_env=False) as client:
        assert client.get("/api/health").json()["version"] == "0.9.0"
        for course in client.get("/api/courses").json()["items"]:
            assert client.get(f"/api/courses/{course['id']}/overview").status_code == 200
        for doc in storage.query("SELECT id,course_id FROM documents WHERE status='READY'"):
            assert client.get(f"/api/documents/{doc['id']}/file?download=true").content == storage.file_path(doc["id"]).read_bytes()
            assert client.get(f"/api/documents/{doc['id']}/pages/2").content.startswith(b"\x89PNG")
            assert client.get(f"/api/courses/{doc['course_id']}/search", params={"q": "进程通常"}).json()["total"]
        export = client.post("/api/backups")
        export.raise_for_status()
        meta = export.json()
        payload = client.get(meta["download_url"]).content
        assert hashlib.sha256(payload).hexdigest() == meta["sha256"]
        checked = client.post("/api/backups/check", files={"file": (meta["filename"], payload)})
        checked.raise_for_status()
        assert checked.json()["counts"] == meta["counts"]
        assert client.delete("/api/backups/checks/" + checked.json()["token"]).status_code == 200
        report["formal_backup"] = meta
        report["formal_export_check_cancel"] = "PASS"
    assert rows(storage) == before
    report["business_records_unchanged"] = True
    output = ROOT / "docs/evaluations/round9/preservation.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
