"""Import a JSON manifest through the same upload/extraction API as the browser."""

import argparse
import hashlib
import json
import time
from pathlib import Path

import httpx


def import_documents(manifest, base_url, skip_index=False, index_timeout=900):
    specification = json.loads(manifest.read_text(encoding="utf-8"))
    # Preflight all inputs before creating a course or uploading any document.
    paths = []
    for document in specification["documents"]:
        path = (manifest.parent / document["path"]).resolve()
        if not path.is_file() or path.suffix.lower() != ".pdf":
            raise ValueError(f"Missing or unsupported PDF: {path.name}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if document.get("sha256") and document["sha256"] != digest:
            raise ValueError(f"PDF hash changed: {path.name}")
        paths.append((path, digest))
    with httpx.Client(base_url=base_url, timeout=120, trust_env=False) as client:
        health = client.get("/api/backups/status")
        health.raise_for_status()
        client.headers["X-Library-Generation"] = health.json()["generation"]
        response = client.get("/api/courses")
        response.raise_for_status()
        courses = response.json()["items"]
        name = specification["course_name"]
        existing = next((course for course in courses if course["name"] == name), None)
        if existing:
            course_id = existing["id"]
        else:
            response = client.post("/api/courses", json={"name": name})
            response.raise_for_status()
            course_id = response.json()["id"]
        for path, digest in paths:
            with path.open("rb") as stream:
                response = client.post(
                    f"/api/courses/{course_id}/documents",
                    files={"file": (path.name, stream, "application/pdf")},
                )
            if response.status_code == 409:
                existing_documents = client.get(f"/api/courses/{course_id}/documents")
                existing_documents.raise_for_status()
                if (response.headers.get("X-Library-Generation") not in {
                        None, client.headers["X-Library-Generation"]}
                        or not any(d["sha256"] == digest for d in existing_documents.json()["items"])):
                    response.raise_for_status()
            else:
                response.raise_for_status()
            print(path.name, response.status_code, flush=True)
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            response = client.get(f"/api/courses/{course_id}/documents")
            response.raise_for_status()
            documents = response.json()["items"]
            if not any(d["status"] in {"QUEUED", "PROCESSING"}
                       or d["text_status"] in {"QUEUED", "PROCESSING"} for d in documents):
                break
            time.sleep(0.5)
        else:
            raise TimeoutError("资料提取尚未结束；可在页面继续查看，不重复导入。")
        imported = {digest for _, digest in paths}
        failed = [d["name"] for d in documents if d["sha256"] in imported and
                  (d["status"] != "READY" or d["text_status"] not in {"COMPLETE", "PARTIAL"}
                   or d["text_failed_pages"] > 0)]
        if failed:
            raise ValueError("Uploaded PDFs require attention: " + ", ".join(failed))
        if skip_index:
            result = {"course_id": course_id, "documents": len(paths), "index": "deferred"}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return result
        result = client.post(f"/api/rag/courses/{course_id}/index", timeout=index_timeout)
        result.raise_for_status()
        summary = {"course_id": course_id, **result.json()}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:8766")
    parser.add_argument("--skip-index", action="store_true")
    parser.add_argument("--index-timeout", type=float, default=900)
    args = parser.parse_args()
    import_documents(args.manifest.resolve(), args.url, args.skip_index, args.index_timeout)
