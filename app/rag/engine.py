import hashlib
import json
import threading
import time

import faiss
import numpy as np

from .chunking import split_pages
from .config import RagConfig
from .embedding import CrossEncoderReranker, SentenceEmbedding
from .ranking import (
    expand_query, feature_rerank, reciprocal_rank_fusion, SparseIndex, tokenize,
)
from .repository import KnowledgeRepository
from ..retrieval import missing_concepts


class RagBusy(ValueError):
    pass


class HybridEngine:
    def __init__(self, storage, config=None, embedding=None):
        self.storage = storage
        self.config = config or RagConfig.from_env(storage.root)
        self.embedding = embedding or SentenceEmbedding(self.config)
        self.repository = KnowledgeRepository(self.config.database_url)
        self.cache = {}
        self.lock = threading.RLock()
        self.slots = threading.BoundedSemaphore(2)
        self.reranker = (
            CrossEncoderReranker(self.config.reranker_model, self.config.local_files_only)
            if self.config.reranker_model else None
        )

    def initialize(self):
        self.repository.initialize()

    def read_pages(self, course_id):
        if not self.storage.get_course(course_id):
            raise LookupError("课程不存在。")
        with self.storage.connect() as db:
            db.execute("BEGIN")
            documents = [dict(row) for row in db.execute(
                "SELECT * FROM documents WHERE course_id=? ORDER BY id", (course_id,),
            )]
            rows = [dict(row) for row in db.execute(
                """SELECT d.course_id,d.id AS document_id,d.name AS filename,d.page_count,
                   p.page_number,p.run_id,p.text_hash,p.text FROM document_pages p
                   JOIN documents d ON d.id=p.document_id AND d.text_run_id=p.run_id
                   WHERE d.course_id=? AND d.status='READY'
                   AND d.text_status IN ('COMPLETE','PARTIAL') AND p.status='TEXT'
                   ORDER BY d.id,p.page_number""", (course_id,),
            )]
        available = {d["id"] for d in documents if self.storage.file_path(d["id"]).is_file()}
        rows = [row for row in rows if row["document_id"] in available]
        if sum(len(row["text"]) for row in rows) > 12_000_000:
            raise ValueError("课程文字量超过 1200 万字符，请拆分课程。")
        revision = hashlib.sha256(json.dumps({
            "documents": [[d["id"], d["status"], d["text_status"], d["text_run_id"],
                           d["id"] in available] for d in documents],
            "pages": [[r["document_id"], r["page_number"], r["text_hash"]] for r in rows],
            "chunker": ["llamaindex-page-section-v2", self.config.chunk_size,
                        self.config.chunk_overlap],
        }, sort_keys=True).encode()).hexdigest()
        coverage = {
            "documents": len(documents), "searchable_pages": len(rows),
            "not_started": sum(d["text_status"] == "NOT_STARTED" for d in documents),
            "processing": sum(d["status"] in {"QUEUED", "PROCESSING"}
                              or d["text_status"] in {"QUEUED", "PROCESSING"} for d in documents),
            "failed": sum(d["status"] == "FAILED" or d["text_status"] == "FAILED"
                          or d["text_failed_pages"] > 0 for d in documents),
            "no_text": sum(d["text_status"] == "NO_TEXT" for d in documents),
            "empty_pages": sum(d["text_empty_pages"] for d in documents),
        }
        return revision, rows, coverage

    def ensure_index(self, course_id, force=False):
        if not self.lock.acquire(timeout=5):
            raise RagBusy("知识索引正在构建，请稍后重试。")
        try:
            revision, pages, coverage = self.read_pages(course_id)
            cached = self.cache.get(course_id)
            if cached and cached["revision"] == revision and not force:
                return cached, coverage
            # Empty courses need no download or model load.
            fingerprint = self.embedding.fingerprint if pages else {"name": "empty"}
            stored = self.repository.load(course_id)
            if (not force and stored and stored[0]["revision"] == revision
                    and stored[0]["embedding"] == fingerprint):
                loaded_from = "database"
                sources = [row["payload"] for row in stored[1]]
                vectors = np.asarray([row["vector"] for row in stored[1]], dtype="float32")
            else:
                loaded_from = "rebuilt"
                sources = split_pages(pages, self.config.chunk_size, self.config.chunk_overlap)
                if len(sources) > self.config.max_chunks:
                    raise ValueError("知识分块超过 20000 条，请拆分课程。")
                vectors = (self.embedding.encode([
                    source["context"] + "\n" + source["text"] for source in sources
                ]) if sources else np.empty((0, 0), dtype="float32"))
                # Never commit a snapshot assembled from an obsolete extraction.
                if self.read_pages(course_id)[0] != revision:
                    raise ValueError("建立索引期间资料发生变化，请完成提取后重试。")
                self.repository.replace(
                    course_id, revision, fingerprint, sources, vectors.tolist(),
                )
            dimension = int(vectors.shape[1]) if len(vectors) else 0
            index = faiss.IndexFlatIP(dimension) if dimension else None
            if index is not None:
                index.add(np.ascontiguousarray(vectors))
            state = {
                "revision": revision, "embedding": fingerprint, "sources": sources,
                "vectors": vectors, "index": index,
                "sparse": SparseIndex(sources),
                "loaded_from": loaded_from,
            }
            self.cache[course_id] = state
            return state, coverage
        finally:
            self.lock.release()

    def search(self, course_id, question, mode="hybrid", top_k=5, record=True):
        if mode not in {"vector", "bm25", "rrf", "hybrid"}:
            raise ValueError("检索模式必须为 vector、bm25、rrf 或 hybrid。")
        if not 1 <= top_k <= 20 or not 2 <= len(question.strip()) <= 300:
            raise ValueError("问题应为 2-300 字，top_k 应为 1-20。")
        if not self.slots.acquire(blocking=False):
            raise RagBusy("检索并发已满，请稍后重试。")
        started = time.monotonic()
        try:
            before = self.cache.get(course_id)
            state, coverage = self.ensure_index(course_id)
            indexed = time.monotonic()
            sources = state["sources"]
            selected, scores, dense_by_index = [], {}, {}
            dense_ranks, sparse_ranks, fusion_by_index = {}, {}, {}
            timings = {"index": indexed - started}
            expanded = expand_query(question)
            if sources:
                # The pure-vector baseline uses the original query, with the
                # exact same vectors, corpus and embedding as the hybrid run.
                query = self.embedding.encode([question], query=True)
                encoded = time.monotonic()
                similarities = state["vectors"] @ query[0]
                dense_by_index = {i: float(score) for i, score in enumerate(similarities)}
                _, dense_ids = state["index"].search(query, min(self.config.recall_k, len(sources)))
                dense = [int(index) for index in dense_ids[0] if index >= 0]
                dense_ranks = {index: rank for rank, index in enumerate(dense, 1)}
                dense_finished = time.monotonic()
                sparse = state["sparse"].rank(expanded, self.config.recall_k)
                sparse_ranks = {index: rank for rank, index in enumerate(sparse, 1)}
                sparse_finished = time.monotonic()
                if mode == "vector":
                    selected = dense
                    scores = dense_by_index
                elif mode == "bm25":
                    selected = sparse
                    scores = {index: 1.0 / (rank + 1) for rank, index in enumerate(sparse)}
                else:
                    fused, fused_scores = reciprocal_rank_fusion(
                        [[sources[index]["chunk_id"] for index in ranking]
                         for ranking in (dense, sparse)], self.config.rrf_k,
                    )
                    positions = {source["chunk_id"]: i for i, source in enumerate(sources)}
                    pool = [positions[identity] for identity in fused]
                    fusion_by_index = {positions[key]: value for key, value in fused_scores.items()}
                    rerank_sources = [sources[index] for index in pool]
                    rerank_scores = (
                        [fused_scores[source["chunk_id"]] for source in rerank_sources]
                        if mode == "rrf" else
                        self.reranker.score(question, rerank_sources) if self.reranker else
                        feature_rerank(
                            question, rerank_sources, [dense_by_index[i] for i in pool],
                            fused_scores, self.config.rrf_k,
                        )
                    )
                    scores = {index: float(score) for index, score in zip(pool, rerank_scores)}
                    selected = sorted(pool, key=lambda index: (-scores[index], sources[index]["chunk_id"]))
                timings.update({
                    "query_embedding": encoded - indexed,
                    "dense": dense_finished - encoded,
                    "bm25": sparse_finished - dense_finished,
                    "fusion_rerank": time.monotonic() - sparse_finished,
                })
            hits = [{
                **sources[index], "source_id": position,
                "score": scores[index], "dense_score": dense_by_index.get(index, 0.0),
                "ranking": {
                    "dense_rank": dense_ranks.get(index), "bm25_rank": sparse_ranks.get(index),
                    "rrf_score": fusion_by_index.get(index),
                },
                "url": f"/api/documents/{sources[index]['document_id']}/file#page={sources[index]['page_number']}",
            } for position, index in enumerate(selected[:top_k], 1)]
            result = {
                "sources": hits, "coverage": coverage, "revision": state["revision"],
                "diagnostics": {
                    "retriever": "faiss-bm25-rrf-v1" if mode == "hybrid" else mode,
                    "mode": mode, "embedding": state["embedding"],
                    "reranker": (self.config.reranker_model or "weighted-evidence-features-v1")
                    if mode == "hybrid" else None,
                    "index_cache": "memory" if state is before else state["loaded_from"],
                    "stage_ms": {key: round(value * 1000, 3) for key, value in timings.items()},
                    "expanded_query": expanded, "chunks": len(sources),
                    "passages": len(hits),
                    "pages": len({(s["document_id"], s["page_number"]) for s in hits}),
                    "missing_concepts": missing_concepts(
                        question, [s["text"] + s["context"] for s in hits]),
                    "seconds": round(time.monotonic() - started, 4),
                },
            }
            if record:
                result["trace_id"] = self.repository.record(
                    course_id, question, mode, result, time.monotonic() - started,
                )
            return result
        finally:
            self.slots.release()

    def retrieve_for_qa(self, storage, course_id, question):
        from ..answer_evidence import (
            ANNOTATION, annotation_anchors, heading_passage, outline_passage,
        )

        result = self.search(course_id, question, top_k=20)
        query_words = set(tokenize(question))
        rescued, outlines, unrelated_annotations = [], [], []
        anchors = set(annotation_anchors(question))
        def eligible(source):
            if outline_passage(question, source["text"]) or heading_passage(source["text"]):
                outlines.append(source["source_id"])
                return False
            if anchors and not anchors.intersection(ANNOTATION.findall(source["text"])):
                unrelated_annotations.append(source["source_id"])
                return False
            if source["dense_score"] >= self.config.min_similarity:
                return True
            # A lexical route must retain its own strong candidates. This
            # admits candidates for validation, never declares them answers.
            matched = query_words & set(tokenize(source["text"]))
            rank = source["ranking"].get("bm25_rank")
            keep = (
                rank is not None and rank <= 3
                and source["dense_score"] >= max(0, self.config.min_similarity - 0.12)
                and len(matched) >= 3
                and len(matched) / max(1, len(query_words)) >= 0.45
            )
            if keep:
                rescued.append(source["source_id"])
            return keep

        result["sources"] = [
            {**source, "qa_recall_tier": 0 if position < 6 else 1}
            for position, source in enumerate(result["sources"]) if eligible(source)
        ][:6]
        retained = {source["source_id"] for source in result["sources"]}
        result["diagnostics"]["qa_lexical_rescued_ids"] = [
            identity for identity in rescued if identity in retained
        ]
        result["diagnostics"]["qa_outline_filtered_ids"] = outlines
        result["diagnostics"]["qa_annotation_filtered_ids"] = unrelated_annotations
        result["diagnostics"]["qa_candidate_limit"] = 6
        result["diagnostics"]["qa_passages_after_gate"] = len(result["sources"])
        result["diagnostics"]["missing_concepts"] = missing_concepts(
            question, [s["text"] + s["context"] for s in result["sources"]],
        )
        return result

    def close(self):
        self.repository.close()
