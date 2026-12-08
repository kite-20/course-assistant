import re
import unicodedata

import jieba
from rank_bm25 import BM25Okapi

ALIASES = (
    ("CPU", "中央处理器", "central processing unit"),
    ("PCB", "进程控制块", "process control block"),
    ("TLB", "快表", "地址转换后备缓冲", "translation lookaside buffer"),
    ("LRU", "最近最少使用", "least recently used"),
    ("FIFO", "先进先出", "first in first out"),
    ("RR", "时间片轮转", "round robin"),
    ("SJF", "短作业优先", "shortest job first"),
    ("FCFS", "先来先服务", "first come first served"),
    ("TCP", "传输控制协议", "transmission control protocol"),
    ("UDP", "用户数据报协议", "user datagram protocol"),
    ("RTT", "往返时间", "round trip time"),
    ("HTTP", "超文本传输协议", "hypertext transfer protocol"),
    ("DNS", "域名系统", "domain name system"),
    ("SQL", "结构化查询语言", "structured query language"),
    ("ACID", "原子性", "一致性", "隔离性", "持久性"),
    ("TF-IDF", "词频逆文档频率", "term frequency inverse document frequency"),
    ("BM25", "最佳匹配25", "best matching 25"),
    ("RRF", "倒数排名融合", "reciprocal rank fusion"),
    ("FAISS", "向量相似度检索", "facebook ai similarity search"),
    ("MCP", "模型上下文协议", "model context protocol"),
    ("E=mc²", "E=mc^2", "质能方程", "质能关系"),
    ("贝叶斯公式", "贝叶斯定理", "Bayes theorem", "P(A|B)"),
    ("欧拉公式", "Euler formula", "e^(ix)", "e^{ix}"),
    ("勾股定理", "Pythagorean theorem", "a²+b²=c²"),
    ("香农公式", "Shannon capacity", "C=Blog2(1+S/N)"),
)
STOP = {"的", "了", "是", "在", "和", "与", "请", "什么", "如何", "哪些", "为什么",
        "中", "the", "is", "a", "an", "what", "how", "of", "and"}


def normalized(text):
    return unicodedata.normalize("NFKC", text).lower()


def contains_alias(text, alias):
    value, alias = normalized(text), normalized(alias)
    if re.fullmatch(r"[a-z0-9-]+", alias):
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", value))
    return alias in value


def expand_query(question):
    additions = []
    for group in ALIASES:
        if any(contains_alias(question, alias) for alias in group):
            additions.extend(group)
    return question + (" " + " ".join(dict.fromkeys(additions)) if additions else "")


def tokenize(text):
    value = normalized(text)
    words = [word.strip() for word in jieba.lcut(value)
             if word.strip() and word not in STOP and re.search(r"[\w\u3400-\u9fff]", word)]
    # Character bigrams cover unknown Chinese course terminology.
    for segment in re.findall(r"[\u3400-\u9fff]{2,}", value):
        words.extend(segment[i:i + 2] for i in range(len(segment) - 1))
    return words


class SparseIndex:
    def __init__(self, sources):
        self.identities = [source["chunk_id"] for source in sources]
        corpus = [tokenize(source["context"] + "\n" + source["text"]) for source in sources]
        self.words = [set(tokens) for tokens in corpus]
        self.bm25 = BM25Okapi(corpus, epsilon=0.25) if corpus else None

    def rank(self, query, depth):
        if self.bm25 is None:
            return []
        tokens = tokenize(query)
        scores = self.bm25.get_scores(tokens)
        wanted = set(tokens)
        eligible = [index for index, words in enumerate(self.words) if wanted.intersection(words)]
        return sorted(eligible, key=lambda index: (-float(scores[index]), self.identities[index]))[:depth]


def sparse_rank(sources, query, depth):
    return SparseIndex(sources).rank(query, depth)


def reciprocal_rank_fusion(rankings, constant=60):
    scores = {}
    for ranking in rankings:
        for rank, identity in enumerate(ranking, 1):
            scores[identity] = scores.get(identity, 0.0) + 1 / (constant + rank)
    return sorted(scores, key=lambda identity: (-scores[identity], identity)), scores


def feature_rerank(question, sources, dense_scores, fused_scores, constant=60):
    words = set(tokenize(expand_query(question)))
    scores = []
    for source, dense in zip(sources, dense_scores):
        tokens = set(tokenize(source["text"]))
        heading = set(tokenize(source["context"]))
        overlap = len(words & tokens) / max(1, len(words))
        heading_overlap = len(words & heading) / max(1, len(words))
        scores.append(
            0.45 * fused_scores[source["chunk_id"]] * (constant + 1) / 2
            + 0.35 * max(0.0, dense) + 0.15 * overlap + 0.05 * heading_overlap
        )
    return scores
