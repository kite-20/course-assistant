"""Create a reviewed public source snapshot without local/private artifacts."""

import argparse
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = {
    ".gitignore", ".dockerignore", ".env.example", "README.md", "THIRD_PARTY.md",
    "requirements.txt", "requirements-dev.txt", "Dockerfile", "compose.yaml",
    "run.py", "run_mcp.py", "setup.ps1", "start.ps1", "start.cmd", "stop.cmd",
    "mcp-client.example.json", "package.json", "package-lock.json",
}
DOC_FILES = {
    "architecture.md", "interview-guide.md", "release-verification.md", "testing.md",
    "plan-round15.md", "plan-round16.md", "evaluations/round15/frozen/questions.json",
    "evaluations/round15/frozen/ostep-round15-spec.json",
    "evaluations/round15/frozen/freeze.json",
    "images/retrieval-desktop.png", "images/citation-mobile.png",
    "qa-improvement.md", "independent-review.md", "github-release.md",
    "public-version.md", "evaluations/new-document-2026-12-07.md",
}
PUBLIC_REPORTS = {
    "local-real-summary.json", "release-checks.json", "dependencies-final.json",
    "qa-development-summary.json", "qa-revision-checks.json",
    "qa-development-v2-summary.json", "qa-api-smoke-v3.json",
    "qa-v3-evidence-http.json", "docker-qa-v3-smoke.json",
    "public-version-checks.json",
}
FORBIDDEN_PARTS = {".venv", ".venv-release", "data", "work", ".git", "node_modules",
                   "__pycache__", ".pytest_cache", "course_materials", ".env"}
PRIVATE_PATTERNS = [
    re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+(?!absolute\b)[^\\/\s\"']+", re.I),
    re.compile(r"/home/[A-Za-z0-9_.-]+/"),
    re.compile(r"(?:sk-proj-|sk-ant-)[A-Za-z0-9_-]{10,}"),
]


def selected_paths():
    paths = [ROOT / name for name in ROOT_FILES if (ROOT / name).is_file()]
    for directory, suffixes in (
        ("app", {".py"}), ("static", None), ("assets", {".pdf"}),
        ("tests", {".py", ".json"}), ("tools", {".py"}),
        ("benchmark", {".json", ".pdf"}), ("evaluation", {".json"}),
        (".github", {".yml", ".yaml"}),
    ):
        for path in (ROOT / directory).rglob("*"):
            if (path.is_file() and not FORBIDDEN_PARTS.intersection(path.relative_to(ROOT).parts)
                    and (suffixes is None or path.suffix in suffixes)):
                paths.append(path)
    paths.append(ROOT / "tools/browser_check_release.cjs")
    paths.extend(ROOT / "docs" / name for name in DOC_FILES if (ROOT / "docs" / name).is_file())
    paths.extend(ROOT / "docs/validation" / name for name in PUBLIC_REPORTS
                 if (ROOT / "docs/validation" / name).is_file())
    return sorted(set(paths))


def verify_public_files(paths):
    for path in paths:
        if path.is_symlink() or FORBIDDEN_PARTS.intersection(path.relative_to(ROOT).parts):
            raise ValueError(f"Private or linked file selected: {path.name}")
        if path.suffix in {".py", ".js", ".cjs", ".json", ".md", ".txt", ".yml", ".yaml", ".ps1"}:
            text = path.read_text(encoding="utf-8")
            if any(pattern.search(text) for pattern in PRIVATE_PATTERNS):
                raise ValueError(f"Private absolute path or credential pattern in {path.relative_to(ROOT)}")


def package(destination):
    destination = destination.resolve()
    archive_path = destination.with_suffix(".zip")
    if destination.exists() or archive_path.exists():
        raise ValueError("Choose a new snapshot path; existing releases are preserved.")
    if destination.is_relative_to(ROOT):
        raise ValueError("Public snapshot must be outside the working project.")
    paths = selected_paths()
    required = {ROOT / name for name in ROOT_FILES}
    required.update(ROOT / "docs" / name for name in DOC_FILES)
    required.update(ROOT / "docs/validation" / name for name in PUBLIC_REPORTS)
    missing = required - set(paths)
    if missing:
        raise ValueError("Required release files missing: " +
                         ", ".join(sorted(str(p.relative_to(ROOT)) for p in missing)))
    verify_public_files(paths)
    destination.mkdir(parents=True)
    manifest = []
    for source in paths:
        relative = source.relative_to(ROOT)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError("Source snapshot copy failed integrity verification.")
        manifest.append({"path": relative.as_posix(), "sha256": digest})
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(destination.rglob("*")):
            if path.is_file():
                archive.write(path, "course-assistant/" + path.relative_to(destination).as_posix())
    with zipfile.ZipFile(archive_path) as archive:
        if archive.testzip() is not None:
            raise ValueError("Archive CRC validation failed.")
    report = {
        "files": len(manifest), "archive_bytes": archive_path.stat().st_size,
        "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        "private_materials_included": False, "source_environment_included": False,
        "paths_and_credentials_scan": "PASS", "file_hashes": manifest,
        "excluded": sorted(FORBIDDEN_PARTS),
    }
    archive_path.with_suffix(".manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(json.dumps({key: value for key, value in report.items() if key != "file_hashes"}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    package(args.destination)
