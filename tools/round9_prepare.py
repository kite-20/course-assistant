"""Take an online development baseline without changing any business records."""

import hashlib
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.storage import Storage


def main():
    storage = Storage()
    with storage.connect() as db:
        busy = db.execute(
            """SELECT (SELECT COUNT(*) FROM documents WHERE status IN ('QUEUED','PROCESSING')
               OR text_status IN ('QUEUED','PROCESSING')) +
               (SELECT COUNT(*) FROM qa_jobs WHERE status IN ('QUEUED','RETRIEVING','ANSWERING'))"""
        ).fetchone()[0]
        if busy:
            raise RuntimeError("Wait for existing tasks before taking the development baseline.")
    target = ROOT.parent.parent / "work" / f"round9-baseline-{datetime.now():%Y%m%d-%H%M%S}"
    target.mkdir(parents=True)
    with storage.connect() as source, sqlite3.connect(target / "library.sqlite3") as backup:
        source.backup(backup)
    shutil.copytree(storage.uploads, target / "uploads")
    for folder in ("app", "static", "docs", "tests", "tools", "assets"):
        shutil.copytree(ROOT / folder, target / folder, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("README.md", "run.py", "requirements.txt", "requirements-dev.txt"):
        shutil.copy2(ROOT / name, target / name)
    with sqlite3.connect(target / "library.sqlite3") as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        counts = {table: db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in tables}
    manifest = {
        "created_at": datetime.now().isoformat(), "counts": counts,
        "uploads": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in storage.uploads.glob("*.pdf")},
    }
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"backup": str(target), **manifest}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
