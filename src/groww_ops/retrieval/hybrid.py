"""Hybrid BM25 + dense vector retrieval with Reciprocal Rank Fusion (Phase 2)."""

from __future__ import annotations

import math
import re
from collections import Counter

from pydantic import BaseModel

from groww_ops.domain.models import CorpusChunk, OfficialSource
from groww_ops.domain.ports import EmbedderPort
from groww_ops.domain.text import tokenize_bm25
from groww_ops.guardrails.allowlist import AllowlistRegistry


class ScoredChunk(BaseModel):
    """Retrieved corpus chunk with component and fused RRF scores."""

    chunk: CorpusChunk
    source: OfficialSource
    bm25_score: float
    dense_score: float
    rrf_score: float


# Aliases mapping query phrases to manifest scheme_id (P2-02).
_SCHEME_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bhdfc\s+mid[\s-]*cap\b"), "hdfc_mid_cap"),
    (re.compile(r"(?i)\bhdfc\s+flexi[\s-]*cap\b"), "hdfc_flexi_cap"),
    (re.compile(r"(?i)\bhdfc\s+large\s+and\s+mid[\s-]*cap\b"), "hdfc_large_and_mid_cap"),
    (re.compile(r"(?i)\bhdfc\s+large[\s-]*cap\b"), "hdfc_large_cap"),
    (re.compile(r"(?i)\bhdfc\s+small[\s-]*cap\b"), "hdfc_small_cap"),
    (re.compile(r"(?i)\bhdfc\s+balanced\s+advantage\b"), "hdfc_balanced_advantage"),
    (re.compile(r"(?i)\bhdfc\s+elss\b|\bhdfc\s+tax\s+saver\b"), "hdfc_elss_tax_saver"),
    (re.compile(r"(?i)\bhdfc\s+liquid\b"), "hdfc_liquid"),
    (re.compile(r"(?i)\bhdfc\s+(?:bse\s+)?sensex\b"), "hdfc_bse_sensex_index"),
    (re.compile(r"(?i)\bhdfc\s+focused\b"), "hdfc_focused"),
    (re.compile(r"(?i)\bhdfc\s+arbitrage\b"), "hdfc_arbitrage"),
    (re.compile(r"(?i)\bhdfc\s+short\s+term\b"), "hdfc_short_term"),
    (re.compile(r"(?i)\bhdfc\s+multi[\s-]*asset\b"), "hdfc_multi_asset"),
    (re.compile(r"(?i)\bhdfc\s+equity\s+savings\b"), "hdfc_equity_savings"),
    (re.compile(r"(?i)\bhdfc\s+corporate\s+bond\b"), "hdfc_corporate_bond"),
)

_TOPIC_CUES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"(?i)\b(?:expense\s+ratio|ter)\b"), ("expense_ratio", "ter")),
    (re.compile(r"(?i)\bexit\s+load\b"), ("exit_load",)),
    (
        re.compile(r"(?i)\b(?:minimum\s+sip|min\s+sip|minimum\s+investment|minimum\s+lumpsum)\b"),
        ("minimum_investment", "min_sip"),
    ),
    (re.compile(r"(?i)\b(?:riskometer|risk\s+level|risk\s+rating)\b"), ("riskometer",)),
    (re.compile(r"(?i)\bbenchmark\b"), ("benchmark",)),
    (re.compile(r"(?i)\block[\s-]*in\b"), ("lock_in", "elss")),
    (re.compile(r"(?i)\bkyc\b"), ("kyc",)),
    (re.compile(r"(?i)\b(?:cas|consolidated\s+account\s+statement)\b"), ("statements", "cas")),
    (re.compile(r"(?i)\bcapital\s+gains\b"), ("statements", "tax")),
    (re.compile(r"(?i)\bautopay\b"), ("payments", "sip", "autopay")),
    (re.compile(r"(?i)\b(?:redeem|redemption|withdraw|withdrawal)\b"), ("withdrawals",)),
)


def infer_scheme_id(query: str) -> str | None:
    """Infer a registered scheme_id from query text if explicitly named."""
    for pattern, sid in _SCHEME_PATTERNS:
        if pattern.search(query):
            return sid
    return None


def infer_topic_hints(query: str) -> set[str]:
    """Infer topic tags from query text."""
    hints: set[str] = set()
    for pattern, tags in _TOPIC_CUES:
        if pattern.search(query):
            hints.update(tags)
    return hints


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two dense vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


_cosine_similarity = cosine_similarity


class HybridRetriever:
    """In-memory Okapi BM25 + dense cosine + Reciprocal Rank Fusion retriever."""

    def __init__(
        self,
        chunks: list[CorpusChunk],
        sources: list[OfficialSource],
        *,
        allowlist: AllowlistRegistry | None = None,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        self._sources_by_id: dict[str, OfficialSource] = {s.id: s for s in sources}
        self._allowlist = allowlist
        self._k1 = k1
        self._b = b

        # Validate every source against allowlist on construction if provided.
        if self._allowlist is not None:
            for src in sources:
                self._allowlist.validate_url(src.url)

        self._chunks: list[CorpusChunk] = []
        self._doc_tf: list[Counter[str]] = []
        self._doc_len: list[int] = []
        df: Counter[str] = Counter()

        for ch in chunks:
            if ch.source_id not in self._sources_by_id:
                continue
            tokens = ch.bm25_tokens or tokenize_bm25(
                f"{ch.section_heading} {ch.text}", expand_synonyms=False
            )
            tf = Counter(tokens)
            self._chunks.append(ch)
            self._doc_tf.append(tf)
            self._doc_len.append(len(tokens))
            for term in tf:
                df[term] += 1

        self._num_docs = len(self._chunks)
        self._avg_dl = (sum(self._doc_len) / self._num_docs) if self._num_docs else 1.0
        self._idf: dict[str, float] = {
            term: math.log((self._num_docs - freq + 0.5) / (freq + 0.5) + 1.0)
            for term, freq in df.items()
        }

    def _bm25_score(self, query_tokens: list[str], idx: int) -> float:
        tf = self._doc_tf[idx]
        dl = self._doc_len[idx] or 1
        score = 0.0
        for term in query_tokens:
            freq = tf.get(term, 0)
            if freq == 0:
                continue
            idf = self._idf.get(term, 0.0)
            denom = freq + self._k1 * (1.0 - self._b + self._b * (dl / self._avg_dl))
            score += idf * ((freq * (self._k1 + 1.0)) / denom)
        return score

    def search(
        self,
        query: str,
        *,
        embedder: EmbedderPort,
        top_k: int = 5,
        scheme_id: str | None = None,
        rrf_k: int = 60,
    ) -> list[ScoredChunk]:
        """Search chunks using BM25 + dense cosine fused with RRF and scheme/topic boost."""
        if not self._chunks or top_k <= 0:
            return []

        target_scheme = scheme_id or infer_scheme_id(query)
        topic_hints = infer_topic_hints(query)
        q_tokens = tokenize_bm25(query, expand_synonyms=True)
        q_vec = embedder.embed_query(query)

        bm25_scores = [self._bm25_score(q_tokens, i) for i in range(self._num_docs)]
        dense_scores = [_cosine_similarity(q_vec, ch.embedding) for ch in self._chunks]

        bm25_order = sorted(range(self._num_docs), key=lambda i: bm25_scores[i], reverse=True)
        dense_order = sorted(range(self._num_docs), key=lambda i: dense_scores[i], reverse=True)

        bm25_ranks = {idx: rank for rank, idx in enumerate(bm25_order, start=1)}
        dense_ranks = {idx: rank for rank, idx in enumerate(dense_order, start=1)}

        scored: list[ScoredChunk] = []
        for idx, ch in enumerate(self._chunks):
            src = self._sources_by_id[ch.source_id]
            if self._allowlist is not None:
                self._allowlist.validate_url(src.url)

            bm25 = bm25_scores[idx]
            dense = dense_scores[idx]
            # Weight BM25 slightly higher than hashed dense similarity for exact fund names/terms.
            rrf = (1.3 / (rrf_k + bm25_ranks[idx])) + (0.7 / (rrf_k + dense_ranks[idx]))

            if target_scheme and src.scheme_id == target_scheme:
                rrf += 0.035

            if topic_hints:
                src_topics = {t.lower() for t in src.topics}
                heading_lower = ch.section_heading.lower()
                if topic_hints & src_topics:
                    rrf += 0.008
                if any(tag.replace("_", " ") in heading_lower for tag in topic_hints):
                    rrf += 0.015

            # Prefer non-scheme regulatory/Groww guides for general non-scheme queries.
            if not target_scheme and src.scheme_id is None:
                rrf += 0.006

            scored.append(
                ScoredChunk(
                    chunk=ch,
                    source=src,
                    bm25_score=bm25,
                    dense_score=dense,
                    rrf_score=rrf,
                )
            )

        scored.sort(key=lambda item: (item.rrf_score, item.bm25_score), reverse=True)
        return scored[:top_k]
