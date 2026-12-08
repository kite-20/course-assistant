"""Create a portable source archive without local environments or learning data."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {".venv", ".pytest_cache", "__pycache__", ".git", "data", "work", ".env"}


def package(destination):
    paths = [
        path for path in ROOT.rglob("*")
        if path.is_file() and not EXCLUDED.intersection(path.relative_to(ROOT).parts)
        and path.suffix not in {".pyc", ".zip"}
    ]
    with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(paths):
            archive.write(path, "course-assistant/" + path.relative_to(ROOT).as_posix())
    with ZipFile(destination) as archive:
        if archive.testzip() is not None:
            raise ValueError("Archive verification failed")
        names = set(archive.namelist())
        required = {
            "course-assistant/README.md", "course-assistant/run.py",
            "course-assistant/requirements.txt", "course-assistant/benchmark/suite.json",
            "course-assistant/app/rag/engine.py", "course-assistant/run_mcp.py",
        }
        if not required.issubset(names):
            raise ValueError("Release files missing")
    summary = {
        "archive": destination.name, "files": len(paths),
        "bytes": destination.stat().st_size,
        "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "excluded": sorted(EXCLUDED),
    }
    destination.with_suffix(".manifest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    package(args.output.resolve())
