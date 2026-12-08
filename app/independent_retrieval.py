"""Experimental independent lexical recall; the formal QA default is unchanged."""

import re
import time
from contextlib import contextmanager

from .lexical_ranking import BM25Statistics, reciprocal_rank_fusion
from .retrieval import (
    FILLERS, MAX_CHARACTERS, MAX_PAGES, MAX_PASSAGE, MAX_SCANNED_CHARACTERS,
    MAX_SOURCES, missing_concepts, passage_spans, question_concepts, retrieve,
)
from .search import REVISION_FIELDS

RECALL_DEPTH = 20
MAX_POOL_PASSAGES = 20_000
RETRIEVAL_SECONDS = 8


class _SnapshotStorage:
    """Let the existing branch reuse this transaction without closing it."""

    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def connect(self):
        yield self.connection


def identity(source):
    return (
        source["document_id"], source["page_number"], source["run_id"],
        source["text_hash"], source["offset"], len(source["text"]),
    )


def _check_deadline(deadline):
    if time.monotonic() > deadline:
        raise ValueError("本次独立召回超时，请缩小课程资料范围后重试；本次未返回截断结果。")


def _select(ranked, deadline):
    sources, pages, characters = [], set(), 0
    for candidate in ranked:
        _check_deadline(deadline)
        page = candidate["document_id"], candidate["page_number"]
        if ((page not in pages and len(pages) >= MAX_PAGES)
                or characters + len(candidate["text"]) > MAX_CHARACTERS):
            continue
        source = {k: v for k, v in candidate.items() if not k.startswith("_")}
        source["source_id"] = len(sources) + 1
        sources.append(source)
        pages.add(page)
        characters += len(source["text"])
        if len(sources) == MAX_SOURCES:
            break
    return sources


def retrieve_independent(storage, course_id, question, mode="bm25"):
    if mode not in {"bm25", "rrf"}:
        raise ValueError("未知独立召回模式。")
    deadline = time.monotonic() + RETRIEVAL_SECONDS
    query = question
    for filler in sorted(set(FILLERS), key=len, reverse=True):
        query = query.replace(filler, " ")
    statistics = BM25Statistics(query)
    with storage.connect() as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
        documents = [dict(row) for row in db.execute(
            """SELECT d.* FROM documents d JOIN courses c ON c.id=d.course_id
               WHERE c.id=? AND c.owner_id='local' ORDER BY d.id""", (course_id,),
        )]
        revision = [[d[field] for field in REVISION_FIELDS] for d in documents]
        coverage = {
            "documents": len(documents),
            "not_started": sum(d["status"] == "READY" and d["text_status"] == "NOT_STARTED"
                               for d in documents),
            "processing": sum(d["status"] in {"QUEUED", "PROCESSING"}
                              or d["text_status"] in {"QUEUED", "PROCESSING"} for d in documents),
            "failed": sum(d["status"] == "FAILED" or d["text_status"] == "FAILED"
                          or d["text_failed_pages"] > 0 for d in documents),
            "no_text": sum(d["text_status"] == "NO_TEXT" for d in documents),
            "empty_pages": sum(d["text_empty_pages"] for d in documents),
            "searchable_pages": 0,
        }
        legacy = retrieve(_SnapshotStorage(db), course_id, question) if mode == "rrf" else None
        _check_deadline(deadline)
        db.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
        if legacy is not None and legacy["revision"] != revision:
            raise ValueError("两路召回的资料版本不一致，本次未合并。")
        rows = db.execute(
            """SELECT d.id AS document_id,d.name AS filename,d.page_count,p.page_number,
               p.run_id,p.text_hash,p.text
               FROM document_pages p JOIN documents d ON d.id=p.document_id AND d.text_run_id=p.run_id
               JOIN courses c ON c.id=d.course_id
               WHERE c.id=? AND c.owner_id='local' AND d.status='READY'
                 AND d.text_status IN ('COMPLETE','PARTIAL') AND p.status='TEXT'
               ORDER BY d.id,p.page_number""", (course_id,),
        )
        pool, references = [], set()
        scanned = oversized = reference_pages = 0
        for row in rows:
            _check_deadline(deadline)
            coverage["searchable_pages"] += 1
            scanned += len(row["text"])
            if scanned > MAX_SCANNED_CHARACTERS:
                raise ValueError("课程文字量超过独立召回预算，请拆分课程后重试；本次未截断资料。")
            # Structural eligibility matches the old branch; query-specific
            # subject, definition, algorithm and numeric filters are absent.
            if row["document_id"] in references:
                if re.search(
                    r"(?m)^\s*(?:第\s*[一二两三四五六七八九十\d]+\s*章|"
                    r"第第\s*\d+\s*章章|\d+\.\d+\s+[\u3400-\u9fff])", row["text"],
                ):
                    references.remove(row["document_id"])
                else:
                    reference_pages += 1
                    continue
            if re.search(r"(?m)^\s*参考(?:资料|文献)\s*$", row["text"]):
                references.add(row["document_id"])
            for passage in passage_spans(row["text"]):
                _check_deadline(deadline)
                if len(passage["text"]) > MAX_PASSAGE:
                    oversized += 1
                    continue
                counts = statistics.add(passage["text"])
                source = {key: row[key] for key in (
                    "document_id", "filename", "page_count", "page_number", "run_id", "text_hash",
                )}
                source.update(passage, _counts=counts)
                pool.append(source)
                if len(pool) > MAX_POOL_PASSAGES:
                    raise ValueError("课程正文段落超过独立召回预算，请拆分课程后重试；本次未截断。")
        positive = []
        for source in pool:
            _check_deadline(deadline)
            source["_score"] = statistics.score(source.pop("_counts"))
            if source["_score"] > 0:
                positive.append(source)
        positive.sort(key=lambda s: (-s["_score"], identity(s)))
        lane = positive[:RECALL_DEPTH]
        bm25_ranks = {identity(s): i for i, s in enumerate(lane, 1)}
        baseline_sources = legacy["sources"] if legacy else []
        baseline_ranks = {identity(s): i for i, s in enumerate(baseline_sources, 1)}
        fused = reciprocal_rank_fusion([list(baseline_ranks), list(bm25_ranks)])
        union = {}
        for source in baseline_sources + lane:
            key = identity(source)
            if key in union and union[key]["text"] != source["text"]:
                raise ValueError("同一出处的原文不一致，本次未合并。")
            union[key] = source.copy()
        for key, source in union.items():
            source["ranking"] = {
                "baseline_rank": baseline_ranks.get(key), "bm25_rank": bm25_ranks.get(key),
                "bm25_score": source.get("_score"), "rrf_score": fused[key],
                "from_baseline": key in baseline_ranks, "from_bm25": key in bm25_ranks,
            }
        ranked = (sorted(union.values(), key=lambda s: (-fused[identity(s)], identity(s)))
                  if mode == "rrf" else list(union.values()))
        sources = _select(ranked, deadline)
        _check_deadline(deadline)
        return {
            "sources": sources, "coverage": coverage, "revision": revision,
            "diagnostics": {
                "retriever": "independent-bm25-v1" if mode == "bm25"
                else "baseline-independent-bm25-rrf-v1",
                "experimental": True, "concepts": sorted(question_concepts(question)),
                "missing_concepts": missing_concepts(
                    question, [s["text"] + s.get("context", "") for s in sources]),
                "oversized_passages": oversized, "reference_tail_pages_excluded": reference_pages,
                "eligible_passages": len(pool), "positive_bm25_passages": len(positive),
                "bm25_recall_depth": RECALL_DEPTH, "bm25_recalled": len(lane),
                "baseline_recalled": len(baseline_sources), "union_passages": len(union),
                "bm25_only_passages": len(set(bm25_ranks) - set(baseline_ranks)),
                "passages": len(sources),
                "pages": len({(s["document_id"], s["page_number"]) for s in sources}),
            },
        }
