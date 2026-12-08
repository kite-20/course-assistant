import hashlib
import re

from llama_index.core.node_parser import SentenceSplitter

HEADING = re.compile(
    r"^(?:第[一二三四五六七八九十百\d]+[章节]\s*.+|"
    r"\d+(?:\.\d+){1,3}\s+\S.+|Chapter\s+\d+.*|#{1,4}\s+.+)$", re.I,
)


def split_pages(rows, chunk_size=560, overlap=60):
    # Character counting keeps Chinese passages below the existing quote limit.
    splitter = SentenceSplitter(
        chunk_size=chunk_size, chunk_overlap=overlap, tokenizer=list,
        paragraph_separator="\n\n",
    )
    result, headings = [], {}
    for row in rows:
        page = row["text"]
        document_id = row["document_id"]
        current = headings.get(document_id, "")
        boundaries = [(0, current)]
        position = 0
        for line in page.splitlines(keepends=True):
            stripped = line.strip()
            if len(stripped) <= 100 and HEADING.match(stripped):
                current = stripped.lstrip("#").strip()
                if position == 0:
                    boundaries[0] = (0, current)
                else:
                    boundaries.append((position, current))
            position += len(line)
        headings[document_id] = current
        for index, (start, title) in enumerate(boundaries):
            end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(page)
            section = page[start:end]
            lines = [line.strip() for line in section.splitlines() if line.strip()]
            if lines and all(HEADING.fullmatch(line) for line in lines):
                continue
            previous_offset = -1
            for text in splitter.split_text(section):
                text = text.strip()
                if not text:
                    continue
                # The splitter returns contiguous substrings. Refuse offsets if
                # a future parser version starts normalizing source characters.
                offset = section.find(text, previous_offset + 1)
                if offset < 0:
                    raise ValueError("分块无法对应原文，已停止建立索引。")
                previous_offset = offset
                absolute = start + offset
                key = "\0".join(str(value) for value in (
                    row["course_id"], document_id, row["run_id"],
                    row["page_number"], absolute, text,
                ))
                result.append({
                    **{key: row[key] for key in (
                        "course_id", "document_id", "filename", "page_count",
                        "page_number", "run_id", "text_hash",
                    )},
                    "chunk_id": hashlib.sha256(key.encode("utf-8")).hexdigest(),
                    "offset": absolute, "text": text, "context": title,
                    "section": title,
                })
    return result
