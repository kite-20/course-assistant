"""Read-only comparison of production records; export/check/cancel only."""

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
    baseline = ROOT.parent.parent / "work/round10-baseline-20261110-205559"
    storage = Storage()
    report = {"baseline": str(baseline), "tables": {}, "production_restore": False}
    with closing(sqlite3.connect(baseline / "library.sqlite3")) as old, storage.connect() as db:
        for table, current in rows(storage).items():
            expected = old.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            assert [tuple(r.values()) for r in current] == expected, table
            report["tables"][table] = {"rows": len(current), "all_fields_unchanged": True}
        assert old.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall() == [
            tuple(r) for r in db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name")
        ]
        report["schema_unchanged"] = True
    expected_pdfs = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (baseline / "uploads").glob("*.pdf")}
    assert expected_pdfs == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in storage.uploads.glob("*.pdf")}
    report["pdf_files_exact"] = expected_pdfs
    for p in (baseline / "backups").glob("*.zip"):
        assert (storage.root / "backups" / p.name).read_bytes() == p.read_bytes()
    before = rows(storage)
    with httpx.Client(base_url="http://127.0.0.1:8765", timeout=40, trust_env=False) as client:
        health = client.get("/api/health").json()
        assert health["version"] == "0.10.0" and health["data_directory"] == str(storage.root)
        report["health"] = health
        for doc in storage.query("SELECT id,course_id FROM documents WHERE status='READY'"):
            assert client.get(f"/api/documents/{doc['id']}/file?download=true").content == storage.file_path(doc["id"]).read_bytes()
            assert client.get(f"/api/documents/{doc['id']}/pages/2").content.startswith(b"\x89PNG")
            assert client.get(f"/api/courses/{doc['course_id']}/search?q=进程通常").json()["total"]
        result = client.post("/api/backups")
        result.raise_for_status()
        meta = result.json()
        payload = client.get(meta["download_url"]).content
        assert hashlib.sha256(payload).hexdigest() == meta["sha256"]
        checked = client.post("/api/backups/check", files={"file": (meta["filename"], payload)})
        checked.raise_for_status()
        assert checked.json()["counts"] == meta["counts"]
        client.delete("/api/backups/checks/" + checked.json()["token"]).raise_for_status()
        report["formal_export_check_cancel"] = "PASS"
        report["complete_backup"] = meta
    assert rows(storage) == before
    report["no_test_records_in_production"] = True
    output = ROOT / "docs/evaluations/round10/preservation.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
