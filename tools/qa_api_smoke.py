"""Actual HTTP QA smoke for the local OS course, including citation integrity."""

import argparse
import json
import time
from pathlib import Path

import httpx


def run(base, course, output):
    checks = []
    with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
        generation = client.get("/api/backups/status").json()["generation"]
        client.headers["X-Library-Generation"] = generation
        for name, question, expected in (
            ("formula", "这门操作系统课程的总成绩如何计算？", "COMPLETE"),
            ("absent", "本课程如何制作草莓蛋糕？", "INSUFFICIENT"),
        ):
            response = client.post(f"/api/courses/{course}/questions", json={"question": question})
            response.raise_for_status()
            identity = response.json()["id"]
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                response = client.get(f"/api/courses/{course}/questions/{identity}")
                response.raise_for_status()
                job = response.json()
                if job["status"] not in {"QUEUED", "RETRIEVING", "ANSWERING"}:
                    break
                time.sleep(.3)
            else:
                raise TimeoutError("Actual model QA did not complete.")
            if job["status"] != expected or job["stale"]:
                raise ValueError(f"{name}: unexpected status {job['status']}: {job.get('message')}")
            if expected == "COMPLETE":
                candidates = set(job["diagnostics"]["model_candidate_ids"])
                sources = {s["source_id"]: s for s in job["sources"]}
                assert job["claims"] and set(c["source_id"] for c in job["claims"]) <= candidates
                assert any("总成绩" in c["text"] and "50%" in c["text"] for c in job["claims"])
                for claim in job["claims"]:
                    source = sources[claim["source_id"]]
                    page_response = client.get(
                        f"/api/documents/{source['document_id']}/pages/{source['page_number']}/text")
                    page_response.raise_for_status()
                    page = page_response.json()
                    assert page["run_id"] == source["run_id"]
                    assert page["page"]["text_hash"] == source["text_hash"]
                    text = page["page"]["text"]
                    assert text[source["offset"]:source["offset"] + len(source["text"])] == claim["text"]
            else:
                assert not job["claims"]
            checks.append({"case": name, "status": job["status"],
                           "outcome": job["diagnostics"]["outcome"],
                           "claims": len(job["claims"]), "stale": job["stale"]})
    report = {"status": "PASS", "transport": "actual HTTP",
              "actual_model": "qwen2:1.5b", "checks": checks,
              "citation_offsets_and_source_versions": "PASS",
              "scope": "Two known-course smoke questions, not an accuracy benchmark."}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8766")
    parser.add_argument("--course", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.base, args.course, args.output)
