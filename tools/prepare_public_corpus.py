"""Fetch four author-hosted OSTEP Chinese chapters for local evaluation only."""

import argparse
import hashlib
import io
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.learning_evaluation import new_directory

BASE = "https://pages.cs.wisc.edu/~remzi/OSTEP/Chinese/"
SOURCE_PAGE = "https://pages.cs.wisc.edu/~remzi/OSTEP/"
CHAPTERS = (
    ("04", "抽象：进程", 9),
    ("26", "并发：介绍", 12),
    ("28", "锁", 18),
    ("32", "常见并发问题", 12),
)
LIMIT = 50 * 1024 * 1024


def fetch_pdf(client, url, page_count):
    chunks, length = [], 0
    # Fixed author URLs only. A redirect is an error requiring source rechecking.
    with client.stream("GET", url) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("来源未返回完整文件。")
        for chunk in response.iter_bytes():
            length += len(chunk)
            if length > LIMIT:
                raise ValueError("公开 PDF 超过单文件 50 MB 限制。")
            chunks.append(chunk)
    payload = b"".join(chunks)
    if not payload.startswith(b"%PDF-"):
        raise ValueError("下载结果不是 PDF，未作为课程资料使用。")
    reader = PdfReader(io.BytesIO(payload), strict=True)
    if reader.is_encrypted or len(reader.pages) != page_count:
        raise ValueError("来源的页数或加密状态变化，请重新核对。")
    if not any((p.extract_text() or "").strip() for p in reader.pages):
        raise ValueError("文件没有可提取文字，本轮不使用 OCR。")
    return payload


def prepare(output=None):
    directory = new_directory(output, prefix="ostep-public")
    pdfs = directory / "pdfs"
    pdfs.mkdir()
    sources, documents = [], []
    with httpx.Client(timeout=60, follow_redirects=False, trust_env=False) as client:
        for chapter, title, pages in CHAPTERS:
            url = BASE + chapter + ".pdf"
            payload = fetch_pdf(client, url, pages)
            filename = f"OSTEP-{chapter}.pdf"
            (pdfs / filename).write_bytes(payload)
            sources.append({
                "chapter": chapter, "title": title, "url": url,
                "filename": filename, "bytes": len(payload), "physical_pages": pages,
                "sha256": hashlib.sha256(payload).hexdigest(),
            })
            documents.append({"course_name": "操作系统 · OSTEP公开章节",
                              "path": "pdfs/" + filename, "role": "evaluation"})
            print(json.dumps({"downloaded": filename, "physical_pages": pages}, ensure_ascii=False), flush=True)
    attribution = {
        "downloaded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "source_page": SOURCE_PAGE, "source_directory": BASE,
        "authors": ["Remzi H. Arpaci-Dusseau", "Andrea C. Arpaci-Dusseau"],
        "use": "Local personal evaluation copies of publicly author-hosted chapters; no redistribution license assumed.",
        "scale_note": "Four chapter PDFs of one textbook; not four independent books or classroom lecture sets.",
        "documents": sources,
    }
    (directory / "sources.json").write_text(
        json.dumps(attribution, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (directory / "import-manifest.json").write_text(json.dumps({
        "version": 1, "title": "OSTEP 中文公开章节：进程、线程、锁与并发问题",
        "documents": documents,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return directory


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    directory = prepare(args.output)
    print(json.dumps({"download_directory": str(directory),
                      "import_manifest": str(directory / "import-manifest.json")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
