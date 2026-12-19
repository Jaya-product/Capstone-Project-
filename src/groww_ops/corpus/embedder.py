"""Deterministic local EmbedderPort implementation for offline indexing/search."""

from __future__ import annotations

import hashlib
import math

from groww_ops.domain.text import tokenize_bm25


class LocalHashingEmbedder:
    """Deterministic normalized n-gram hashing embedder implementing EmbedderPort."""

    def __init__(self, dim: int = 64) -> None:
        self.dim = dim

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = tokenize_bm25(text, expand_synonyms=True) or text.lower().split() or [""]
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:2], "big") % self.dim
            sign = 1.0 if digest[2] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of texts into fixed-length unit vectors."""
        return [self._embed_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query string."""
        return self._embed_one(text)
