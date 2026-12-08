"""Query PyPI's published advisories for explicitly pinned and selected runtime packages."""

import argparse
import concurrent.futures
import importlib.metadata
import json
import sys
from pathlib import Path

import httpx
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_EXTRAS = ("starlette", "pydantic", "torch", "transformers", "tokenizers",
                  "Pillow", "requests", "urllib3")


def inventory():
    packages = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        requirement = Requirement(line)
        versions = [specifier.version for specifier in requirement.specifier if specifier.operator == "=="]
        if len(versions) != 1:
            raise ValueError("The advisory audit requires explicitly pinned direct dependencies.")
        packages[requirement.name] = versions[0]
    for name in RUNTIME_EXTRAS:
        try:
            packages.setdefault(name, importlib.metadata.version(name))
        except importlib.metadata.PackageNotFoundError:
            continue
    return packages


def audit_one(item):
    name, version = item
    try:
        with httpx.Client(timeout=20, follow_redirects=True, trust_env=False) as client:
            response = client.get(f"https://pypi.org/pypi/{name}/{version.split('+')[0]}/json")
            response.raise_for_status()
            body = response.json()
        return {"name": name, "version": version, "checked": True,
                "advisories": body.get("vulnerabilities", [])}
    except (httpx.HTTPError, ValueError) as error:
        return {"name": name, "version": version, "checked": False,
                "error": type(error).__name__, "advisories": []}


def run(output):
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        packages = list(pool.map(audit_one, sorted(inventory().items())))
    report = {
        "source": "PyPI package-version JSON published vulnerability advisories",
        "scope": "All direct pins and selected installed runtime dependencies; not the complete transitive closure.",
        "network_errors": sum(not package["checked"] for package in packages),
        "affected_packages": sum(bool(package["advisories"]) for package in packages),
        "packages": packages,
        "limitation": "No published advisory is not proof of absence of vulnerabilities.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "packages"}, indent=2))
    for package in packages:
        if package["advisories"]:
            print(package["name"], package["version"], len(package["advisories"]),
                  [entry["id"] for entry in package["advisories"][:3]], flush=True)
    return 1 if report["network_errors"] or report["affected_packages"] else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.exit(run(args.output.resolve()))
