"""Build an explicitly synthetic 20-document/100-question development fixture."""

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build():
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas
    source = json.loads((ROOT / "benchmark/lessons.json").read_text(encoding="utf-8"))
    destination = ROOT / "benchmark/pdfs"
    destination.mkdir(parents=True, exist_ok=True)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    documents, cases = [], []
    for number, lesson in enumerate(source["lessons"], 1):
        filename = f"lesson-{number:02}.pdf"
        path = destination / filename
        pdf = canvas.Canvas(str(path), pagesize=A4, invariant=1)
        pdf.setTitle(lesson["title"] + " / 开发演示资料")
        for page, (term, quote, question) in enumerate(lesson["facts"], 1):
            pdf.setFont("STSong-Light", 18)
            pdf.drawString(48, 780, f"第{number}章 {lesson['title']}")
            pdf.setFont("STSong-Light", 14)
            pdf.drawString(48, 730, f"{number}.{page} {term}")
            pdf.setFont("STSong-Light", 12)
            for line, start in enumerate(range(0, len(quote), 35)):
                pdf.drawString(48, 680 - 25 * line, quote[start:start + 35])
            pdf.setFont("STSong-Light", 10)
            pdf.drawString(48, 50, f"开发演示资料 / 非真实课程讲义 / 物理页 {page}")
            pdf.showPage()
            cases.append({
                "id": f"answerable-{len(cases) + 1:03}",
                "question": question, "answerable": True,
                "gold": [{"filename": filename, "page_number": page, "quote": quote}],
            })
        pdf.save()
        documents.append({
            "filename": filename, "path": "pdfs/" + filename, "physical_pages": 4,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
    cases.extend({
        "id": f"unanswerable-{index:03}", "question": question,
        "answerable": False, "gold": [],
        "absence_reason": "演示资料中没有课程安排、个人资料或题目要求的具体参数。",
    } for index, question in enumerate(source["unanswerable"], 1))
    manifest = {
        "version": 1, "purpose": source["purpose"],
        "course_name": "混合检索开发演示", "documents": documents, "cases": cases,
        "counts": {"documents": len(documents), "physical_pages": 80,
                   "answerable": 80, "unanswerable": 20},
    }
    (ROOT / "benchmark/suite.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps(manifest["counts"], ensure_ascii=False))


if __name__ == "__main__":
    build()
