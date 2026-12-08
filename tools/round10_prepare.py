"""Offline baseline before final acceptance. Does not initialize or migrate the library."""

import argparse
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.backups import digest
from app.maintenance import single_library_process
from app.storage import Storage


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="round10", choices=["round10", "round11", "round12", "round13", "round14", "round15", "round16", "round17", "round18", "round19"])
    args = parser.parse_args()
    storage = Storage()
    target = ROOT.parent.parent / "work" / f"{args.label}-baseline-{datetime.now():%Y%m%d-%H%M%S}"
    with single_library_process(storage.root):
        if (storage.root / ".restore-transaction").exists():
            raise RuntimeError("An interrupted restore needs recovery before taking this baseline.")
        target.mkdir(parents=True)
        with storage.connect() as source, closing(sqlite3.connect(target / "library.sqlite3")) as backup:
            source.backup(backup)
        shutil.copytree(storage.uploads, target / "uploads")
        for name in ("backups",):
            if (storage.root / name).exists():
                shutil.copytree(storage.root / name, target / name)
        if (storage.root / "generation.txt").exists():
            shutil.copy2(storage.root / "generation.txt", target / "generation.txt")
    for folder in ("app", "static", "docs", "tests", "tools", "assets"):
        shutil.copytree(ROOT / folder, target / folder, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("README.md", "run.py", "start.cmd", "stop.cmd", "start.ps1", "requirements.txt", "requirements-dev.txt"):
        shutil.copy2(ROOT / name, target / name)
    with closing(sqlite3.connect(target / "library.sqlite3")) as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        counts = {name: db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in tables}
    manifest = {"created_at": datetime.now().isoformat(), "counts": counts,
                "uploads": {p.name: digest(p) for p in (target / "uploads").glob("*.pdf")},
                "existing_backups": {p.name: digest(p) for p in (target / "backups").glob("*.zip")}}
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"baseline": str(target), **manifest}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
