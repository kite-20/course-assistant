"""Snapshot current data and code before any round-five implementation changes."""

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
    target = ROOT.parent.parent / "work" / f"round5-baseline-{datetime.now():%Y%m%d-%H%M%S}"
    target.mkdir(parents=True)
    storage = Storage()
    with storage.connect() as source, sqlite3.connect(target / "library.sqlite3") as backup:
        source.backup(backup)
    for folder in ("app", "static", "docs", "tests", "tools", "assets"):
        shutil.copytree(ROOT / folder, target / folder, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(storage.uploads, target / "uploads")
    for name in ("README.md", "run.py", "requirements.txt", "requirements-dev.txt"):
        shutil.copy2(ROOT / name, target / name)
    manifest = {
        "created_at": datetime.now().isoformat(),
        "counts": {
            table: storage.query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
            for table in ("courses", "documents", "document_pages", "qa_jobs")
        },
        "uploads": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in storage.uploads.glob("*.pdf")
        },
        "code": {
            str(path.relative_to(target)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (target / "app").glob("*.py")
        },
    }
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"backup": str(target), **manifest}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
