"""Bind prewritten page quotations to the selected OSTEP snapshot, before scoring."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.learning_evaluation import Suite, canonical, load_bundle, read_json, validate_suite


def exact_page_quote(text, authored):
    positions = [index for index, character in enumerate(text) if not character.isspace()]
    compact_text = "".join(text[index] for index in positions)
    compact_quote = re.sub(r"\s+", "", authored)
    start = compact_text.find(compact_quote)
    if not compact_quote or start < 0 or compact_text.find(compact_quote, start + 1) >= 0:
        raise ValueError("预先标注的原句缺失或不唯一，请核对PDF；不能自动换成检索命中的句子。")
    return text[positions[start]:positions[start + len(compact_quote) - 1] + 1]


def build(bundle_path, source_directory):
    bundle, _, corpus = load_bundle(bundle_path)
    output = bundle / "questions.json"
    if output.exists():
        raise ValueError("已冻结题集，不能覆盖；新资料版本应创建新目录。")
    attribution = read_json(source_directory / "sources.json")
    expected = {s["filename"]: s for s in attribution["documents"]}
    docs = {d["name"]: d for d in corpus["documents"]}
    if len(docs) != len(corpus["documents"]) or set(docs) != set(expected):
        raise ValueError("评测库必须是来源清单中的四个章节，没有其他课程或额外文件。")
    for name, doc in docs.items():
        if (doc["sha256"] != expected[name]["sha256"]
                or doc["page_count"] != expected[name]["physical_pages"]
                or doc["role"] != "evaluation" or doc["text_status"] != "COMPLETE"):
            raise ValueError("来源、页数、文字提取状态或文件摘要不一致。")
    courses = {d["course_id"] for d in docs.values()}
    if len(courses) != 1:
        raise ValueError("四章必须属于同一课程。")
    course_id = courses.pop()
    pages = {(p["document_id"], p["page_number"]): p["text"] for p in corpus["pages"]}
    spec = read_json(ROOT / "evaluation/ostep-starter-cases.json")
    cases = []
    for authored in spec["cases"]:
        facts = []
        for chapter, number, quote in authored["facts"]:
            doc = docs[f"OSTEP-{chapter}.pdf"]
            exact = exact_page_quote(pages[(doc["id"], number)], quote)
            facts.append({"document_id": doc["id"], "page_number": number, "quote": exact})
        cases.append({
            "id": authored["id"], "course_id": course_id,
            "question": authored["question"], "category": authored["category"],
            "split": "development", "answerable": bool(facts), "facts": facts,
            "review_status": "verified",
            "review_note": "2026-11-16开发代理按原文标注并核对物理页；未经独立人工盲评。"
                           "问题和证据在首次检索前固定；文本绑定只忽略排版空白。",
            "absence_reason": authored.get("absence_reason", ""),
            "reviewed_document_ids": [] if facts else sorted(d["id"] for d in docs.values()),
        })
    suite = {
        "version": 1, "title": spec["title"], "purpose": spec["purpose"],
        "corpus_sha256": hashlib.sha256(canonical(corpus)).hexdigest(), "cases": cases,
    }
    validate_suite(Suite.model_validate(suite), corpus)
    output.write_text(json.dumps(suite, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Provenance does not participate in the corpus fingerprint, but must retain source hashes.
    provenance = read_json(bundle / "provenance.json")
    provenance["public_source"] = attribution
    provenance["question_spec_sha256"] = hashlib.sha256(
        (ROOT / "evaluation/ostep-starter-cases.json").read_bytes()).hexdigest()
    (bundle / "provenance.json").write_text(
        json.dumps(provenance, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"suite": str(output), "questions": len(cases),
                      "answerable": sum(c["answerable"] for c in cases)}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--source-directory", type=Path, required=True)
    args = parser.parse_args()
    build(args.bundle, args.source_directory)


if __name__ == "__main__":
    main()
