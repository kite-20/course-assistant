"""Compare every saved production field and original PDF without migrations."""

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.storage import Storage


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(database):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        schema = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        tables = [r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
        records = {}
        for name in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            records[name] = db.execute(f"SELECT * FROM {quoted} ORDER BY rowid").fetchall()
        return schema, records


def verify(baseline, output):
    storage = Storage()
    old_schema, old = snapshot(baseline / "library.sqlite3")
    schema, current = snapshot(storage.database)
    if old_schema != schema or old != current:
        raise RuntimeError("正式资料库的结构或业务字段与开发前不同，请核对；本工具不修改数据。")
    expected = {p.name: digest(p) for p in (baseline / "uploads").glob("*.pdf")}
    actual = {p.name: digest(p) for p in storage.uploads.glob("*.pdf")}
    if expected != actual:
        raise RuntimeError("正式 PDF 文件集合或字节与开发前不同。")
    backups = {}
    for path in (baseline / "backups").glob("*.zip"):
        current_path = storage.root / "backups" / path.name
        if not current_path.is_file() or digest(path) != digest(current_path):
            raise RuntimeError("开发前已有的完整备份发生变化。")
        backups[path.name] = digest(path)
    generation = baseline / "generation.txt"
    if generation.is_file() and generation.read_bytes() != (storage.root / "generation.txt").read_bytes():
        raise RuntimeError("正式资料库版本标记发生变化。")
    report = {
        "baseline": str(baseline), "production": str(storage.root),
        "schema_unchanged": True,
        "tables": {name: {"rows": len(rows), "all_fields_unchanged": True} for name, rows in current.items()},
        "pdf_files_exact": actual, "existing_backups_exact": backups,
        "production_restore": False, "no_test_records_in_production": True,
    }
    output = output.resolve()
    if output.exists():
        raise RuntimeError("核对结果已存在，请使用新文件名。")
    if output == storage.root or storage.root in output.parents:
        raise RuntimeError("核对结果请保存到正式 data 之外。")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    verify(args.baseline.resolve(), args.output)


if __name__ == "__main__":
    main()
