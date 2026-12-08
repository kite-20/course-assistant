"""Run deterministic tests in a fresh project-owned temporary directory."""

import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    run = ROOT / "work" / ("check-" + uuid.uuid4().hex[:10])
    run.mkdir(parents=True)
    env = dict(os.environ)
    env["COURSE_RETRIEVAL_MODE"] = "legacy"
    env.pop("RAG_DATABASE_URL", None)
    # Original regression tests intentionally verify legacy behavior; the new
    # backend suites explicitly enable hybrid and cover every ablation mode.
    # Keep nested backup staging below Windows MAX_PATH even in deep checkouts.
    # A unique directory also avoids shared pytest-root ownership conflicts.
    with tempfile.TemporaryDirectory(prefix="ca-test-") as temporary:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "tests", "-q",
             "--basetemp", temporary, "--junitxml", str(run / "tests.xml")],
            cwd=ROOT, env=env,
        )
    print(f"Test report: {run / 'tests.xml'}", flush=True)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
