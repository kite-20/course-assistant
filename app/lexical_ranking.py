"""Inspectable lexical scoring; no model, index files or external services."""

import math
import re
from collections import Counter

BM25_K1 = 1.2
BM25_B = 0.75
RRF_K = 60


def tokenize(text):
    # Chinese layout whitespace is removed inside a run. English identifiers
    # stay whole; Chinese unigrams and bigrams need no dictionary download.
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text.lower())
    tokens = []
    for match in re.finditer(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_+-]*", text):
        value = match.group()
        if re.fullmatch(r"[\u3400-\u9fff]+", value):
            tokens.extend(value)
            tokens.extend(value[i:i + 2] for i in range(len(value) - 1))
        else:
            tokens.append(value)
    return tokens


class BM25Statistics:
    """Statistics cover every eligible passage, including nonmatching ones."""

    def __init__(self, query):
        self.query = set(tokenize(query))
        self.population = 0
        self.total_length = 0
        self.frequencies = Counter()

    def add(self, text):
        counts = Counter(tokenize(text))
        self.population += 1
        self.total_length += counts.total()
        self.frequencies.update(self.query & counts.keys())
        return counts

    def score(self, counts):
        if not self.population or not self.total_length:
            return 0.0
        length = counts.total()
        average_length = self.total_length / self.population
        score = 0.0
        for term in sorted(self.query & counts.keys()):
            frequency = self.frequencies[term]
            idf = math.log(1 + (self.population - frequency + 0.5) / (frequency + 0.5))
            count = counts[term]
            norm = BM25_K1 * (1 - BM25_B + BM25_B * length / average_length)
            score += idf * count * (BM25_K1 + 1) / (count + norm)
        return score


def reciprocal_rank_fusion(rankings, k=RRF_K):
    if k <= 0:
        raise ValueError("RRF k must be positive.")
    scores = {}
    for ranking in rankings:
        seen = set()
        for rank, key in enumerate(ranking, 1):
            if key in seen:
                raise ValueError("A ranking cannot contain duplicate passages.")
            seen.add(key)
            scores[key] = scores.get(key, 0) + 1 / (k + rank)
    return scores


def rank_candidates(candidates, statistics, mode):
    """Rank the same prefiltered candidates; preserve both input rankings."""
    key = lambda c: (c["document_id"], c["page_number"], c["offset"])
    baseline = sorted(candidates, key=lambda c: (-c["score"], key(c)))
    for candidate in candidates:
        candidate["bm25_score"] = statistics.score(candidate.pop("bm25_counts"))
    bm25 = sorted((c for c in candidates if c["bm25_score"] > 0),
                  key=lambda c: (-c["bm25_score"], key(c)))
    baseline_ranks = {key(c): i for i, c in enumerate(baseline, 1)}
    bm25_ranks = {key(c): i for i, c in enumerate(bm25, 1)}
    fused = reciprocal_rank_fusion(
        [[key(c) for c in baseline], [key(c) for c in bm25]],
    )
    for candidate in candidates:
        identity = key(candidate)
        candidate["ranking"] = {
            "baseline_score": candidate["score"], "baseline_rank": baseline_ranks[identity],
            "bm25_score": candidate["bm25_score"], "bm25_rank": bm25_ranks.get(identity),
            "rrf_score": fused[identity],
        }
        bm25_score = candidate.pop("bm25_score")
        if mode == "bm25":
            candidate["score"] = bm25_score
        elif mode == "hybrid":
            candidate["score"] = fused[identity]
    if mode == "bm25":
        candidates = [c for c in candidates if c["score"] > 0]
    return sorted(candidates, key=lambda c: (-c["score"], key(c)))
