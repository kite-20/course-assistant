"""Small warm-index concurrency probe, not a production throughput benchmark."""

import argparse
import asyncio
import json
import time
from pathlib import Path

import httpx
import numpy as np


async def run(base, course, output, requests=24, concurrency=8):
    if not 1 <= concurrency <= 16 or not 1 <= requests <= 100:
        raise ValueError("Keep the local smoke probe bounded.")
    async with httpx.AsyncClient(base_url=base, timeout=180, trust_env=False) as client:
        generation = (await client.get("/api/backups/status")).json()["generation"]
        client.headers["X-Library-Generation"] = generation
        path = f"/api/rag/courses/{course}/search"
        warm = await client.post(path, json={"question": "进程是什么？", "mode": "hybrid"})
        warm.raise_for_status()
        semaphore = asyncio.Semaphore(concurrency)

        async def query(index):
            async with semaphore:
                started = time.perf_counter()
                response = await client.post(path, json={
                    "question": ["进程是什么？", "线程是什么？", "死锁有哪些必要条件？"][index % 3],
                    "mode": "hybrid", "top_k": 5,
                })
                data = response.json()
                if response.status_code == 200:
                    if any(source["course_id"] != course for source in data["sources"]):
                        raise AssertionError("Cross-course evidence leak.")
                elif response.status_code != 429:
                    raise AssertionError(f"Unexpected HTTP {response.status_code}: {data}")
                return {"http": response.status_code,
                        "ms": round((time.perf_counter() - started) * 1000, 3)}

        rows = await asyncio.gather(*(query(index) for index in range(requests)))
        report = {
            "status": "PASS", "requests": requests, "client_concurrency": concurrency,
            "http_counts": {str(code): sum(row["http"] == code for row in rows) for code in (200, 429)},
            "p50_ms": float(np.percentile([row["ms"] for row in rows], 50)),
            "p95_ms": float(np.percentile([row["ms"] for row in rows], 95)),
            "cross_course_leaks": 0, "unexpected_http": 0, "results": rows,
            "scope": "24 local warm-index requests; bounded rejection is expected. Not a capacity claim.",
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({key: value for key, value in report.items() if key != "results"}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--course", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.url, args.course, args.output))
