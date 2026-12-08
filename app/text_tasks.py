"""Extract embedded PDF text page by page; no OCR and no network calls."""

import hashlib
import json
import sys
import unicodedata
from collections import Counter

import pypdf
from pypdf import PdfReader

from .storage import Storage, utc_now

MAX_PAGE_CHARACTERS = 500_000
MAX_DOCUMENT_CHARACTERS = 10_000_000
PARSER_POLICY = f"pypdf/{pypdf.__version__};clean/1;adaptive-layout/1"


def clean_text(raw):
    # Preserve line structure and visible source text without compatibility rewriting.
    return "".join(
        character
        for character in raw.replace("\r\n", "\n").replace("\r", "\n")
        if character in "\n\t" or unicodedata.category(character) not in {"Cc", "Cf"}
    ).strip()


def extract_page_text(page):
    raw = page.extract_text() or ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    fragmented = len(lines) >= 40 and sum(len(line) == 1 for line in lines) / len(lines) > 0.65
    if fragmented:
        try:
            layout = page.extract_text(
                extraction_mode="layout", layout_mode_space_vertically=False,
            ) or ""
            # Layout may reorder columns, but must not silently lose or invent
            # any non-whitespace glyph before it replaces the plain extraction.
            glyphs = lambda value: Counter(char for char in value if not char.isspace())
            layout_lines = [line.strip() for line in layout.splitlines() if line.strip()]
            if (layout_lines and glyphs(raw) == glyphs(layout)
                    and len(layout_lines) < len(lines) / 2):
                raw = layout
        except Exception:
            pass
    return clean_text(raw)


def extract_document(storage, document_id, run_id):
    document = storage.get_document(document_id)
    if not document or document["text_run_id"] != run_id:
        return {"ok": False, "error": "文字提取任务已过期。"}
    path = storage.file_path(document_id)
    if not path.is_file():
        return {"ok": False, "error": "找不到原始 PDF，请重新上传后再提取。"}
    try:
        reader = PdfReader(path, strict=True)
        if reader.is_encrypted:
            return {"ok": False, "error": "PDF 已加密，请解除密码保护后重新上传。"}
        if len(reader.pages) != document["page_count"]:
            return {"ok": False, "error": "PDF 页数已变化，请重新上传原文件。"}
        characters = 0
        for number, page in enumerate(reader.pages, start=1):
            page_error = None
            try:
                text = extract_page_text(page)
                if len(text) > MAX_PAGE_CHARACTERS:
                    raise ValueError("PAGE_TOO_LARGE")
                if characters + len(text) > MAX_DOCUMENT_CHARACTERS:
                    return {"ok": False, "error": "提取文字总量超出本版限制，请拆分 PDF 后重试。"}
                characters += len(text)
                page_status = "TEXT" if text else "EMPTY"
            except Exception as error:
                text = ""
                page_status = "FAILED"
                page_error = (
                    "此页文字量超出本版限制，请拆分或重新导出 PDF。"
                    if str(error) == "PAGE_TOO_LARGE"
                    else "此页文字解析失败，可能含不支持的编码或内容；可查看原文并重新提取。"
                )
            with storage.connect() as db:
                current = db.execute(
                    """SELECT 1 FROM documents WHERE id=? AND text_run_id=?
                       AND text_status='PROCESSING' AND status='READY'""",
                    (document_id, run_id),
                ).fetchone()
                if not current:
                    return {"ok": False, "error": "文字提取任务已取消或被替换。"}
                now = utc_now()
                db.execute(
                    """INSERT OR REPLACE INTO document_pages
                       (document_id,page_number,run_id,status,text,text_hash,error,extracted_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    (
                        document_id, number, run_id, page_status, text,
                        hashlib.sha256(text.encode("utf-8")).hexdigest(), page_error, now,
                    ),
                )
                db.execute(
                    """UPDATE documents SET text_processed_pages=text_processed_pages+1,
                       text_pages=text_pages+?,text_empty_pages=text_empty_pages+?,
                       text_failed_pages=text_failed_pages+?,text_updated_at=?,
                       text_parser_version=? WHERE id=? AND text_run_id=?""",
                    (
                        int(page_status == "TEXT"), int(page_status == "EMPTY"),
                        int(page_status == "FAILED"), now, PARSER_POLICY,
                        document_id, run_id,
                    ),
                )
        return {"ok": True}
    except Exception:
        return {"ok": False, "error": "无法提取此 PDF 的文字，请重新导出文件后重试。"}


if __name__ == "__main__":
    print(json.dumps(
        extract_document(Storage(sys.argv[1]), sys.argv[2], sys.argv[3]), ensure_ascii=True
    ))
