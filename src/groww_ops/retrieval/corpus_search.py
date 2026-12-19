"""Tier 2 corpus_search with allowlist enforcement and attempted_docs tracking (Phase 2)."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from groww_ops.domain.models import EvidenceRef, OfficialSource
from groww_ops.domain.ports import EmbedderPort
from groww_ops.domain.text import tokenize_bm25
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.retrieval.hybrid import (
    HybridRetriever,
    ScoredChunk,
    infer_scheme_id,
    infer_topic_hints,
)

# Out-of-corpus AMCs, products, foreign rules, or live-price requests absent from manifest.yaml.
_OUT_OF_CORPUS_MARKERS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(?:sbi\s+(?:small|mid|large|contra|bluechip|magnum)|"
        r"parag\s+parikh|ppfas|nippon\s+india|mirae\s+asset|quant\s+active|"
        r"kotak\s+|icici\s+prudential|axis\s+bluechip|motilal\s+oswal|"
        r"canara\s+robeco|bandhan\s+|edelweiss\s+|tata\s+(?:digital|mid|small|large|elss|flexi)|"
        r"dsp\s+|uti\s+nifty|aditya\s+birla|franklin\s+|invesco\s+|sundaram\s+|"
        r"pgim\s+|zerodha\s+nifty|navi\s+nifty)\b"
    ),
    re.compile(
        r"(?i)\b(?:bitcoin|crypto(?:currency)?|sovereign\s+gold\s+bond|sgb|"
        r"intraday\s+margin|nifty\s+options|f&o|us\s+stocks|vested)\b"
    ),
    re.compile(
        r"(?i)\b(?:united\s+kingdom|uk\s+(?:tax|isa|capital)|united\s+states|"
        r"usa\s+tax|irs|401\(?k\)?|roth\s+ira|singapore\s+tax|canada\s+tax|"
        r"australia\s+tax|another\s+country)\b"
    ),
    re.compile(
        r"(?i)\b(?:today'?s?\s+nav|current\s+nav|live\s+nav|nav\s+today|"
        r"latest\s+nav\s+(?:price|value|figure))\b"
    ),
)


class CorpusSearchResult(BaseModel):
    """Result of Tier 2 corpus search with explicit attempted_docs fallback list."""

    hits: list[ScoredChunk] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    attempted_docs: list[str] = Field(default_factory=list)
    covered: bool = False


def _select_attempted_docs(
    raw_hits: list[ScoredChunk],
    sources: list[OfficialSource],
    *,
    scheme_id: str | None,
    topic_hints: set[str],
    min_docs: int = 3,
    max_docs: int = 5,
) -> list[str]:
    """Return 3-5 inspected document titles by rank, falling back to planned docs (D14, P2-03)."""
    docs: list[str] = []

    def _add(title: str) -> None:
        if title and title not in docs and len(docs) < max_docs:
            docs.append(title)

    for hit in raw_hits:
        _add(hit.source.title)
        if len(docs) >= max_docs:
            return docs

    # Planned scheme / topic docs fallback if raw hits yielded < min_docs unique docs.
    if scheme_id:
        for src in sources:
            if src.scheme_id == scheme_id:
                _add(src.title)
    if topic_hints:
        for src in sources:
            if topic_hints & {t.lower() for t in src.topics}:
                _add(src.title)
    for src in sources:
        if len(docs) >= min_docs:
            break
        _add(src.title)

    return docs[:max_docs]


def _is_out_of_corpus_query(query: str) -> bool:
    return any(p.search(query) for p in _OUT_OF_CORPUS_MARKERS)


_GENERIC_DOMAIN_TOKENS: frozenset[str] = frozenset(
    {
        "mutual",
        "fund",
        "funds",
        "plan",
        "direct",
        "regular",
        "scheme",
        "schemes",
        "hdfc",
        "groww",
        "amfi",
        "sebi",
        "india",
        "investor",
        "investors",
        "investment",
        "investments",
        "according",
        "details",
        "tell",
        "explain",
        "check",
        "get",
        "needed",
        "required",
        "work",
        "works",
        "used",
        "mean",
        "means",
    }
)


def _chunk_term_overlap(
    distinctive: list[str], hit: ScoredChunk, *, query_phrases: list[str]
) -> tuple[int, int]:
    """Return (phrase_matches, distinctive_token_matches) for a single retrieved chunk."""
    haystack = f"{hit.chunk.section_heading} {hit.chunk.text}".lower()
    phrase_hits = sum(1 for ph in query_phrases if ph in haystack)

    chunk_tokens = set(
        hit.chunk.bm25_tokens
        or tokenize_bm25(f"{hit.chunk.section_heading} {hit.chunk.text}")
    )
    chunk_tokens.update(
        tokenize_bm25(f"{hit.chunk.section_heading} {hit.chunk.text}", expand_synonyms=True)
    )
    token_hits = 0
    for q_tok in distinctive:
        if q_tok in chunk_tokens or (
            len(q_tok) >= 5 and any(ct.startswith(q_tok[:5]) for ct in chunk_tokens)
        ):
            token_hits += 1
    return phrase_hits, token_hits


def _extract_asked_phrases(query: str, distinctive: list[str]) -> list[str]:
    """Extract contiguous 2-word asked term phrases from distinctive query tokens."""
    if len(distinctive) < 2:
        return []
    q_low = " ".join(query.lower().split())
    phrases: list[str] = []
    for i in range(len(distinctive) - 1):
        pair = f"{distinctive[i]} {distinctive[i + 1]}"
        if pair in q_low:
            phrases.append(pair)
    return phrases


def _prefer_asked_term_chunks(
    query: str, hits: list[ScoredChunk], *, scheme_id: str | None
) -> list[ScoredChunk]:
    """Re-rank candidate chunks so chunks containing the asked terms/phrases come first."""
    if not hits:
        return hits
    distinctive = [
        t for t in tokenize_bm25(query, expand_synonyms=False) if t not in _GENERIC_DOMAIN_TOKENS
    ]
    if not distinctive:
        return hits
    phrases = _extract_asked_phrases(query, distinctive)

    def _sort_key(hit: ScoredChunk) -> tuple[int, int, int, float, float]:
        scheme_match = 1 if (scheme_id and hit.source.scheme_id == scheme_id) else 0
        phrase_hits, token_hits = _chunk_term_overlap(
            distinctive, hit, query_phrases=phrases
        )
        return (scheme_match, phrase_hits, token_hits, hit.rrf_score, hit.bm25_score)

    return sorted(hits, key=_sort_key, reverse=True)


def _has_sufficient_lexical_match(query: str, top_hits: list[ScoredChunk]) -> bool:
    """Require distinctive non-generic query tokens to match within the same official source."""
    if not top_hits:
        return False
    q_tokens = tokenize_bm25(query, expand_synonyms=False)
    distinctive = [t for t in q_tokens if t not in _GENERIC_DOMAIN_TOKENS]
    if not distinctive:
        return top_hits[0].bm25_score >= 3.0

    # Group candidate chunks by source_id so unrelated sources cannot stitch matches together.
    tokens_by_source: dict[str, set[str]] = {}
    for hit in top_hits:
        bucket = tokens_by_source.setdefault(hit.source.id, set())
        bucket.update(
            hit.chunk.bm25_tokens
            or tokenize_bm25(f"{hit.chunk.section_heading} {hit.chunk.text}")
        )
        bucket.update(
            tokenize_bm25(f"{hit.chunk.section_heading} {hit.chunk.text}", expand_synonyms=True)
        )

    best_ratio = 0.0
    for src_tokens in tokens_by_source.values():
        matched = 0
        for q_tok in distinctive:
            if q_tok in src_tokens or (
                len(q_tok) >= 5 and any(ct.startswith(q_tok[:5]) for ct in src_tokens)
            ):
                matched += 1
        best_ratio = max(best_ratio, matched / len(distinctive))
    return best_ratio >= 0.45


def corpus_search(
    query: str,
    *,
    retriever: HybridRetriever,
    sources: list[OfficialSource],
    embedder: EmbedderPort,
    allowlist: AllowlistRegistry,
    top_k: int = 6,
    scheme_id: str | None = None,
    min_bm25_score: float = 1.5,
) -> CorpusSearchResult:
    """Execute Tier 2 hybrid search, retrieving 6-8 chunks before sufficiency & term preference."""
    resolved_scheme = scheme_id or infer_scheme_id(query)
    topic_hints = infer_topic_hints(query)

    candidate_k = min(max(top_k, 6), 8)
    raw_hits = retriever.search(
        query,
        embedder=embedder,
        top_k=candidate_k,
        scheme_id=resolved_scheme,
    )
    ranked_hits = _prefer_asked_term_chunks(query, raw_hits, scheme_id=resolved_scheme)
    attempted_docs = _select_attempted_docs(
        ranked_hits,
        sources,
        scheme_id=resolved_scheme,
        topic_hints=topic_hints,
    )

    if _is_out_of_corpus_query(query) or not ranked_hits:
        return CorpusSearchResult(
            hits=[],
            evidence=[],
            attempted_docs=attempted_docs,
            covered=False,
        )

    best_bm25 = max(h.bm25_score for h in ranked_hits)
    if best_bm25 < min_bm25_score or not _has_sufficient_lexical_match(query, ranked_hits):
        return CorpusSearchResult(
            hits=[],
            evidence=[],
            attempted_docs=attempted_docs,
            covered=False,
        )

    top_hits = ranked_hits[:top_k]
    evidence: list[EvidenceRef] = []
    for hit in top_hits:
        official_url = allowlist.validate_url(hit.source.url).url
        evidence.append(
            EvidenceRef(
                chunk_id=hit.chunk.id,
                source_id=hit.source.id,
                snippet=hit.chunk.text[:400],
                url=official_url,
            )
        )

    return CorpusSearchResult(
        hits=top_hits,
        evidence=evidence,
        attempted_docs=attempted_docs,
        covered=True,
    )
