import hashlib
import importlib.metadata
import os
import threading
from pathlib import Path

import numpy as np


def configure_cpu_threads():
    import torch
    threads = int(os.getenv("RAG_CPU_THREADS", "4"))
    if not 1 <= threads <= 32:
        raise ValueError("RAG_CPU_THREADS must be between 1 and 32.")
    torch.set_num_threads(threads)


class SentenceEmbedding:
    def __init__(self, config):
        self.config = config
        self.lock = threading.Lock()
        self.model = None
        self._fingerprint = None

    def _load(self):
        if self.model is None:
            configure_cpu_threads()
            from sentence_transformers import SentenceTransformer
            self.model = SentenceTransformer(
                self.config.embedding_model, revision=self.config.embedding_revision,
                local_files_only=self.config.local_files_only, device="cpu",
            )
            self.model.max_seq_length = 512
            # Hash actual weights and tokenizer, not just the mutable model name.
            root = Path(self.model[0].auto_model.config._name_or_path)
            if not root.is_dir():
                from huggingface_hub import snapshot_download
                root = Path(snapshot_download(
                    self.config.embedding_model, revision=self.config.embedding_revision,
                    local_files_only=True,
                ))
            digest = hashlib.sha256()
            paths = set()
            for pattern in ("*.json", "*.safetensors", "pytorch_model*.bin", "*.model", "vocab.txt"):
                paths.update(root.rglob(pattern))
            weights = [path for path in paths if path.suffix in {".safetensors", ".bin"}]
            if not weights:
                raise RuntimeError("无法计算模型权重指纹，请使用包含完整权重的模型目录。")
            for path in sorted(paths):
                if path.is_file():
                    digest.update(path.relative_to(root).as_posix().encode())
                    with path.open("rb") as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(block)
            self._fingerprint = {
                "name": self.config.embedding_model,
                "revision": self.config.embedding_revision,
                "sha256": digest.hexdigest(),
                "dimension": self.model.get_embedding_dimension(),
                "max_seq_length": self.model.max_seq_length,
                "normalization": "l2", "query_prefix": "为这个句子生成表示以用于检索相关文章：",
                "runtime": {name: importlib.metadata.version(name) for name in
                            ("torch", "transformers", "sentence-transformers", "numpy")},
            }

    @property
    def fingerprint(self):
        with self.lock:
            self._load()
            return dict(self._fingerprint)

    def encode(self, texts, query=False):
        with self.lock:
            self._load()
            if query:
                texts = ["为这个句子生成表示以用于检索相关文章：" + text for text in texts]
            return np.asarray(self.model.encode(
                texts, normalize_embeddings=True, batch_size=16,
                show_progress_bar=False, convert_to_numpy=True,
            ), dtype="float32")


class CrossEncoderReranker:
    def __init__(self, model_name, local_files_only=False):
        self.model_name = model_name
        self.local_files_only = local_files_only
        self.model = None
        self.lock = threading.Lock()

    def score(self, question, sources):
        with self.lock:
            if self.model is None:
                configure_cpu_threads()
                from sentence_transformers import CrossEncoder
                self.model = CrossEncoder(
                    self.model_name, device="cpu",
                    local_files_only=self.local_files_only, max_length=512,
                )
            return self.model.predict(
                [(question, source["text"]) for source in sources],
                show_progress_bar=False,
            ).tolist()
