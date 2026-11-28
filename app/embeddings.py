"""向量化与向量索引：OpenAI 兼容 / Ollama / 内置哈希向量。"""
from __future__ import annotations

import hashlib
import math
import threading
import time
from collections import Counter
from typing import Any

import httpx
import numpy as np

from . import config, db
from .text import tokenize


class EmbeddingError(RuntimeError):
    pass


def _normalize(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm <= 0:
        return vec.astype(np.float32)
    return (vec / norm).astype(np.float32)


def hash_embedding(text: str, dim: int = 512) -> np.ndarray:
    """带符号特征哈希：词/二元组/三元组，L2 归一化。零依赖、确定性。

    单字权重刻意压低：中文单字（的、图、像……）几乎在任何文本里都出现，
    若与二元组同权重，会把无关文本的余弦相似度整体抬到 0.2 以上，导致
    “置信度”失去区分度（实测“红烧肉”比真正相关的问题分还高）。
    """
    vec = np.zeros(dim, dtype=np.float32)
    counts = Counter(tokenize(text or ""))
    if not counts:
        return vec
    for token, tf in counts.items():
        if not token:
            continue
        n = len(token)
        if n == 1:
            weight = 0.18
        elif n == 2:
            weight = 1.0
        else:
            weight = 1.35
        if token.isascii():
            weight *= 1.2
        raw = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(raw, "little")
        idx = h % dim
        sign = 1.0 if (h >> 63) & 1 else -1.0
        vec[idx] += sign * weight * (1.0 + math.log(tf))
    return _normalize(vec)


class EmbeddingService:
    def __init__(self, settings: dict[str, Any] | None = None):
        self.s = settings or config.get_settings()
        self.cfg = config.resolve_embedding_config(self.s)
        self.provider = self.cfg["provider"]
        self.model = self.cfg["model"]
        self.dim = int(self.cfg.get("dim") or 0)
        self.base_url = self.cfg["base_url"]
        self.api_key = self.cfg.get("api_key") or ""
        if self.provider == "openai" and not self.api_key:
            self.api_key = (self.s.get("llm.api_key") or "").strip()

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/embeddings"):
            return self.base_url
        return self.base_url.rstrip("/") + "/embeddings"

    @property
    def is_hash(self) -> bool:
        return self.provider == "hash"

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_texts([text])[0]

    def embed_texts(self, texts: list[str]) -> list[np.ndarray]:
        if not texts:
            return []
        if self.is_hash:
            return [hash_embedding(t, self.dim) for t in texts]
        out: list[np.ndarray] = []
        batch = 32
        for i in range(0, len(texts), batch):
            part = [t[:8000] for t in texts[i : i + batch]]
            out.extend(self._remote_embed(part))
        return out

    def _remote_embed(self, texts: list[str]) -> list[np.ndarray]:
        payload = {"model": self.model, "input": texts, "encoding_format": "float"}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        last: Exception | None = None
        for attempt in range(3):
            try:
                with httpx.Client(timeout=httpx.Timeout(90, connect=20)) as client:
                    resp = client.post(self.endpoint, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                if resp.status_code >= 400:
                    raise EmbeddingError(f"向量接口 HTTP {resp.status_code}：{resp.text[:400]}")
                data = resp.json().get("data") or []
                if len(data) != len(texts):
                    raise EmbeddingError("向量接口返回数量与输入不一致")
                data.sort(key=lambda x: x.get("index", 0))
                vecs = [np.asarray(item.get("embedding") or [], dtype=np.float32) for item in data]
                if any(v.ndim != 1 or not v.size or not np.isfinite(v).all() for v in vecs):
                    raise EmbeddingError("向量接口返回无效向量")
                dims = {v.size for v in vecs}
                if len(dims) > 1 or (self.dim and self.dim not in dims):
                    raise EmbeddingError("向量维度不一致")
                if not self.dim:
                    self.dim = vecs[0].size
                return [_normalize(v) for v in vecs]
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last = exc
                if attempt < 2:
                    time.sleep(1.2 * (attempt + 1))
                    continue
        raise EmbeddingError(f"向量接口连接失败：{last}")

    def test(self) -> dict[str, Any]:
        started = time.time()
        try:
            vec = self.embed_query("医学影像知识库检索测试")
            return {
                "ok": True,
                "provider": self.provider,
                "model": self.model,
                "dim": int(vec.size),
                "latency_ms": int((time.time() - started) * 1000),
                "message": f"向量服务可用，维度 {vec.size}",
            }
        except Exception as exc:
            return {"ok": False, "provider": self.provider, "model": self.model, "dim": self.dim, "latency_ms": int((time.time() - started) * 1000), "message": str(exc)}


class VectorIndex:
    """按模型和维度缓存向量矩阵，数据变更后惰性重建。"""

    def __init__(self, sql: str) -> None:
        self._sql = sql
        self._lock = threading.Lock()
        self._groups: dict[tuple[str, int], tuple[tuple[str, ...], tuple[str, ...], np.ndarray]] | None = None

    def invalidate(self) -> None:
        with self._lock:
            self._groups = None

    def _snapshot(self):
        with self._lock:
            if self._groups is None:
                grouped: dict[tuple[str, int], list] = {}
                for row in db.query(self._sql):
                    if not row["embedding"] or len(row["embedding"]) != row["dim"] * 4:
                        continue
                    key = (row["model"], row["dim"])
                    grouped.setdefault(key, []).append(
                        (row["id"], row["doc_id"], np.frombuffer(row["embedding"], dtype=np.float32))
                    )
                self._groups = {}
                for key, rows in grouped.items():
                    ids, doc_ids, vectors = zip(*rows)
                    self._groups[key] = (ids, doc_ids, np.stack(vectors))
            return self._groups

    def search(
        self, query_vec: np.ndarray, *, model: str,
        allowed_doc_ids: set[str] | None = None, top_k: int = 80,
    ) -> list[tuple[str, float]]:
        group = self._snapshot().get((model, query_vec.size))
        if group is None or top_k <= 0:
            return []
        ids, doc_ids, mat = group
        if allowed_doc_ids is None:
            indices = np.arange(len(ids))
            scores = mat @ query_vec
        else:
            indices = np.flatnonzero(np.fromiter(
                (doc_id in allowed_doc_ids for doc_id in doc_ids), dtype=bool, count=len(doc_ids),
            ))
            if not indices.size:
                return []
            scores = mat @ query_vec if indices.size == len(ids) else mat[indices] @ query_vec
        best = np.argpartition(-scores, top_k - 1)[:top_k] if top_k < len(scores) else np.arange(len(scores))
        best = best[np.argsort(-scores[best], kind="stable")]
        return [(ids[indices[i]], float(scores[i])) for i in best if scores[i] >= -0.5]

    @property
    def size(self) -> int:
        return sum(len(ids) for ids, _, _ in self._snapshot().values())


class SummaryIndex(VectorIndex):
    """文献摘要向量索引，用于相关文献推荐。"""

    def __init__(self) -> None:
        super().__init__("SELECT doc_id AS id, doc_id, model, embedding, dim FROM doc_vectors WHERE embedding IS NOT NULL")

    def similar_to_doc(
        self, doc_id: str, *, allowed_doc_ids: set[str], top_k: int = 8,
    ) -> list[tuple[str, float]]:
        row = db.query_one("SELECT model, embedding, dim FROM doc_vectors WHERE doc_id=?", (doc_id,))
        if not row or not row["embedding"] or len(row["embedding"]) != row["dim"] * 4:
            return []
        vec = np.frombuffer(row["embedding"], dtype=np.float32)
        return self.search(vec, model=row["model"], allowed_doc_ids=allowed_doc_ids - {doc_id}, top_k=top_k)


chunk_index = VectorIndex(
    "SELECT c.id,c.doc_id,c.embedding,c.dim,d.embedding_model AS model FROM chunks c "
    "JOIN documents d ON d.id=c.doc_id WHERE c.embedding IS NOT NULL"
)
summary_index = SummaryIndex()


def pack_vector(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def unpack_vector(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    return np.frombuffer(blob, dtype=np.float32)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    if a.size == 0 or b.size == 0 or a.size != b.size:
        return 0.0
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 0 or nb <= 0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))
