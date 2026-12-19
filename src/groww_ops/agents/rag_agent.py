"""Agentic RAG agent (Tier 2 in Phase 3) with deterministic grounded synthesis & fallback."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from groww_ops.agents.planner import QueryPlan
from groww_ops.agents.prompts import load_prompt
from groww_ops.config import REPLY_MAX_SENTENCES
from groww_ops.domain.errors import DisallowedSourceError
from groww_ops.domain.models import CorpusChunk, EvidenceRef, OfficialSource, RetrievalMode
from groww_ops.domain.ports import ClockPort, EmbedderPort, LLMPort
from groww_ops.domain.text import tokenize_bm25
from groww_ops.guardrails.allowlist import AllowlistRegistry, extract_urls
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.pii import detect_pii, redact_pii
from groww_ops.guardrails.scope import check_draft_scope
from groww_ops.guardrails.sentences import split_sentences
from groww_ops.guardrails.validators import validate_reply_draft
from groww_ops.retrieval.canonical_store import CanonicalMatch, CanonicalStore
from groww_ops.retrieval.corpus_search import CorpusSearchResult, corpus_search
from groww_ops.retrieval.hybrid import HybridRetriever, ScoredChunk


class RAGSynthesisOutput(BaseModel):
    """Structured LLM draft output (model never outputs raw URLs or footers)."""

    draft_sentences: list[str] = Field(default_factory=list)
    selected_chunk_ids: list[str] = Field(default_factory=list)


class RAGDraftResult(BaseModel):
    """Complete RAG output ready for Reviewer inspection."""

    covered: bool
    draft_text: str
    source_id: str | None = None
    citation_url: str | None = None
    footer: str
    routing_note: str
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    evidence_refs: list[EvidenceRef] = Field(default_factory=list)
    attempted_docs: list[str] = Field(default_factory=list)
    retrieval_mode: RetrievalMode = RetrievalMode.TIER_2
    canonical_explainer_id: str | None = None
    reviewer_flags: list[str] = Field(default_factory=list)
    compliance_verdict: str = "PASS"


_TOPIC_TARGET_KEYWORDS: dict[str, tuple[str, ...]] = {
    "expense_ratio": ("total expense ratio", "direct plan", "ter", "expense ratio"),
    "exit_load": ("exit load", "redeemed", "switched-out", "day 1", "nil", "1.00%"),
    "benchmark": ("benchmark", "index", "tri", "crisil", "nifty", "bse"),
    "min_investment": ("minimum", "sip", "lump sum", "lumpsum", "application amount"),
    "riskometer": ("riskometer", "risk"),
    "fund_manager": ("managed by", "manager"),
    "investment_objective": ("objective", "open ended", "scheme", "invest", "exposure"),
    "asset_allocation": ("equity", "debt", "exposure", "predominantly", "asset", "allocation"),
    "lock_in": ("lock-in", "lock in", "3 years", "3-year", "elss"),
    "kyc": ("kyc", "know your customer", "ckyc", "kra", "pan", "aadhaar", "verification"),
    "cas_statement": ("cas", "consolidated account statement", "nsdl", "cdsl"),
    "capital_gains": ("capital gains", "statement", "reports", "tax", "download"),
    "autopay": ("autopay", "otp", "upi", "mandate", "form"),
    "sip": ("sip", "systematic investment plan", "installment", "regular"),
    "redemption": ("redeem", "redemption", "units", "bank", "t+"),
    "withdrawal": ("withdraw", "withdrawal", "groww balance", "bank"),
    "demat_onboarding": ("demat", "onboarding", "account", "mutual fund"),
    "investor_charter": ("charter", "investor", "rights", "sebi"),
    "grievance": ("grievance", "scores", "sebi", "complaint", "redressal", "support"),
    "direct_vs_regular": ("direct", "regular", "commission", "expense ratio", "ter"),
    "customer_support": ("support", "contact", "help", "grievance", "24*7", "email"),
}


def _strip_chunk_prefix(chunk: CorpusChunk) -> str:
    """Strip '<Title> — <Heading>: ' prefix added by chunker if present."""
    text = " ".join(chunk.text.split()).strip()
    marker = f"— {chunk.section_heading}:"
    idx = text.find(marker)
    if idx != -1 and idx < 160:
        remainder = text[idx + len(marker) :].strip()
        if remainder:
            return remainder
    return text


def _clean_sentence(sentence: str) -> str:
    cleaned = sentence.replace("●", "").replace("•", "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    # Strip any embedded URLs so only code-rendered citation_url is ever emitted.
    for url in extract_urls(cleaned):
        cleaned = cleaned.replace(url, "").strip()
    # Ensure ending punctuation for clean sentence splitting.
    if cleaned and cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def _extract_relevant_sentences(
    query: str,
    topic: str,
    chunks: list[CorpusChunk],
    *,
    max_sentences: int = 2,
) -> list[str]:
    """Deterministically select up to max_sentences best-matching grounded sentences."""
    q_tokens = set(tokenize_bm25(query, expand_synonyms=True))
    topic_kws = _TOPIC_TARGET_KEYWORDS.get(topic, ())

    candidates: list[tuple[float, int, str]] = []
    order = 0
    for chunk in chunks:
        body = _strip_chunk_prefix(chunk)
        heading_lower = chunk.section_heading.lower()
        for sent in split_sentences(body):
            s = _clean_sentence(sent)
            if len(s) < 18:
                continue
            # Never emit boilerplate disclaimer sentences as primary answers if avoidable.
            low = s.lower()
            if "click here" in low or low.startswith("disclaimer"):
                continue
            ok_scope, _ = check_draft_scope(s)
            if not ok_scope:
                continue

            s_tokens = set(tokenize_bm25(s, expand_synonyms=True))
            overlap = len(q_tokens & s_tokens)
            kw_bonus = sum(2.0 for kw in topic_kws if kw in low)
            heading_bonus = 1.5 if any(kw in heading_lower for kw in topic_kws) else 0.0
            # Penalize very long run-on sentences (>280 chars) slightly.
            len_penalty = max(0.0, (len(s) - 260) / 150.0)
            score = overlap + kw_bonus + heading_bonus - len_penalty
            candidates.append((score, order, s))
            order += 1

    candidates.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    selected: list[str] = []
    total_chars = 0
    for _, _, sent in candidates:
        if sent in selected:
            continue
        if len(sent) > 340 and selected:
            continue
        if len(sent) > 380:
            # Truncate cleanly at clause boundary only if no other sentence was found.
            if selected:
                continue
            sent = sent[:320].rsplit(" ", 1)[0].rstrip(",;:") + "."
        selected.append(sent)
        total_chars += len(sent)
        if len(selected) >= max_sentences or total_chars >= 420:
            break

    if not selected and chunks:
        fallback_body = _strip_chunk_prefix(chunks[0])
        first = _clean_sentence(split_sentences(fallback_body)[0] if fallback_body else "")
        if len(first) > 340:
            first = first[:320].rsplit(" ", 1)[0].rstrip(",;:") + "."
        if first:
            selected.append(first)
    return selected[:REPLY_MAX_SENTENCES]


def _format_footer(source: OfficialSource | None, clock: ClockPort | None) -> str:
    if source is not None and source.last_checked_at is not None:
        return f"Last updated: {source.last_checked_at.strftime('%Y-%m-%d')}"
    now = clock.now() if clock is not None else datetime.now(UTC)
    return f"Last updated: {now.strftime('%Y-%m-%d')}"


def _select_primary_source_and_chunks(
    plan: QueryPlan,
    hits: list[ScoredChunk],
    all_chunks_by_source: dict[str, list[CorpusChunk]] | None = None,
) -> tuple[OfficialSource, list[CorpusChunk]]:
    """Pick 1 primary official source_id (D4) and its supporting evidence chunks."""
    if plan.scheme_id:
        for hit in hits:
            if hit.source.scheme_id == plan.scheme_id:
                primary_src = hit.source
                break
        else:
            primary_src = hits[0].source
    else:
        primary_src = hits[0].source

    chosen_chunks: list[CorpusChunk] = [
        h.chunk for h in hits if h.source.id == primary_src.id
    ]

    # For specific scheme facts (like min lumpsum FAQ or allocation), include topic-matched chunk
    # from the same official source if it was not already in top-k.
    if all_chunks_by_source and primary_src.id in all_chunks_by_source:
        topic_kws = _TOPIC_TARGET_KEYWORDS.get(plan.topic, ())
        existing_ids = {c.id for c in chosen_chunks}
        for ch in all_chunks_by_source[primary_src.id]:
            if ch.id in existing_ids:
                continue
            low = f"{ch.section_heading} {ch.text}".lower()
            if topic_kws and any(kw in low for kw in topic_kws):
                chosen_chunks.append(ch)
                existing_ids.add(ch.id)
                if len(chosen_chunks) >= 3:
                    break

    return primary_src, chosen_chunks[:3]


class RAGAgent:
    """Agentic RAG pipeline: Tier 1 canonical reuse -> Tier 2 search -> grounded synthesis."""

    def __init__(
        self,
        *,
        retriever: HybridRetriever,
        sources: list[OfficialSource],
        embedder: EmbedderPort,
        allowlist: AllowlistRegistry,
        llm: LLMPort | None = None,
        clock: ClockPort | None = None,
        all_chunks: list[CorpusChunk] | None = None,
        canonical_store: CanonicalStore | None = None,
        canonical_reuse_enabled: bool = True,
    ) -> None:
        self._retriever = retriever
        self._sources = sources
        self._sources_by_id = {s.id: s for s in sources}
        self._embedder = embedder
        self._allowlist = allowlist
        self._llm = llm
        self._clock = clock
        self._system_prompt = load_prompt("rag_v1.txt")
        self._canonical_store = canonical_store
        self._canonical_reuse_enabled = canonical_reuse_enabled
        self._chunks_by_source: dict[str, list[CorpusChunk]] = {}
        for ch in all_chunks or []:
            self._chunks_by_source.setdefault(ch.source_id, []).append(ch)

    def _answer_from_canonical(
        self,
        plan: QueryPlan,
        match: CanonicalMatch,
    ) -> RAGDraftResult | None:
        """Synthesize a single-URL draft from a compatible ACTIVE CanonicalExplainer (D4)."""
        explainer = match.explainer
        q_tokens = set(tokenize_bm25(plan.normalized_question, expand_synonyms=True))

        best_candidate: (
            tuple[float, OfficialSource, list[str], list[EvidenceRef], list[str]] | None
        ) = None
        for sid in explainer.source_ids:
            try:
                src = self._sources_by_id.get(sid) or self._allowlist.resolve_source_id(sid)
                citation_url = self._allowlist.resolve_url(src.id)
            except DisallowedSourceError:
                continue

            src_refs = [ref for ref in explainer.evidence if ref.source_id == src.id]
            chunk_map = {ch.id: ch.text for ch in self._chunks_by_source.get(src.id, [])}
            ev_texts = [
                chunk_map.get(ref.chunk_id, ref.snippet)
                for ref in src_refs
                if chunk_map.get(ref.chunk_id, ref.snippet)
            ]
            if not ev_texts and src.id in self._chunks_by_source:
                fallback_chunks = self._chunks_by_source[src.id][:2]
                ev_texts = [ch.text for ch in fallback_chunks]
                src_refs = [
                    EvidenceRef(
                        chunk_id=ch.id,
                        source_id=src.id,
                        snippet=ch.text[:400],
                        url=citation_url,
                    )
                    for ch in fallback_chunks
                ]

            if not ev_texts or not src_refs:
                continue

            ev_tokens = set(tokenize_bm25(" ".join(ev_texts), expand_synonyms=True))
            scored_bullets: list[tuple[float, str]] = []
            for raw_bullet in explainer.bullets:
                b = _clean_sentence(raw_bullet)
                if not b or detect_pii(b).has_pii:
                    continue
                ok_scope, _ = check_draft_scope(b)
                if not ok_scope:
                    continue
                if not verify_grounding(b, ev_texts).grounded:
                    continue
                b_tokens = set(tokenize_bm25(b, expand_synonyms=True))
                ev_support = (len(b_tokens & ev_tokens) / len(b_tokens)) if b_tokens else 0.0
                if ev_support < 0.35:
                    continue
                q_overlap = float(len(q_tokens & b_tokens))
                scored_bullets.append((q_overlap + ev_support * 2.0, b))

            if not scored_bullets:
                continue

            scored_bullets.sort(key=lambda item: item[0], reverse=True)
            chosen_sents = [b for _, b in scored_bullets[:2]]
            top_score = scored_bullets[0][0] + (len(chosen_sents) * 0.25)
            hydrated_refs = [
                ref.model_copy(update={"url": citation_url}) for ref in src_refs[:3]
            ]
            if best_candidate is None or top_score > best_candidate[0]:
                best_candidate = (top_score, src, chosen_sents, hydrated_refs, ev_texts)

        if best_candidate is None:
            return None

        _, primary_src, chosen_sents, chosen_refs, ev_texts = best_candidate
        citation_url = self._allowlist.resolve_url(primary_src.id)
        draft_text = " ".join(chosen_sents[:REPLY_MAX_SENTENCES]).strip()
        draft_text, _ = redact_pii(draft_text)
        footer = _format_footer(primary_src, self._clock)
        routing_note = (
            f"Routing: FACTUAL ({plan.cluster_key}) via CANONICAL_REUSE "
            f"({explainer.id}) -> {primary_src.id}"
        )

        val = validate_reply_draft(
            draft_text,
            allowlist=self._allowlist,
            footer=footer,
            routing_note=routing_note,
            citation_url=citation_url,
        )
        if not val.valid:
            return None
        if not verify_grounding(draft_text, ev_texts, footer_text=footer).grounded:
            return None

        return RAGDraftResult(
            covered=True,
            draft_text=draft_text,
            source_id=primary_src.id,
            citation_url=citation_url,
            footer=footer,
            routing_note=routing_note,
            evidence_chunk_ids=[ref.chunk_id for ref in chosen_refs],
            evidence_refs=chosen_refs,
            attempted_docs=[primary_src.title],
            retrieval_mode=RetrievalMode.CANONICAL_REUSE,
            canonical_explainer_id=explainer.id,
            reviewer_flags=[],
            compliance_verdict="PASS",
        )

    def _build_not_covered(
        self, plan: QueryPlan, attempted_docs: list[str]
    ) -> RAGDraftResult:
        docs = attempted_docs[:5]
        if len(docs) < 3:
            for src in self._sources:
                if src.title not in docs:
                    docs.append(src.title)
                if len(docs) >= 3:
                    break
        draft_text = (
            "This question is not covered by the verified official mutual fund and Groww "
            "documents currently in our corpus.\n"
            f"Searched: {', '.join(docs[:5])}"
        )
        return RAGDraftResult(
            covered=False,
            draft_text=draft_text,
            source_id=None,
            citation_url=None,
            footer=_format_footer(None, self._clock),
            routing_note=(
                f"Routing: NOT_COVERED ({plan.cluster_key}) — "
                f"inspected {len(docs[:5])} official documents."
            ),
            evidence_chunk_ids=[],
            evidence_refs=[],
            attempted_docs=docs[:5],
            retrieval_mode=RetrievalMode.TIER_2,
            reviewer_flags=["Flagged: Topic not covered in official corpus"],
            compliance_verdict="FLAGGED",
        )

    def _synthesize_sentences(
        self,
        plan: QueryPlan,
        source: OfficialSource,
        evidence_chunks: list[CorpusChunk],
    ) -> tuple[list[str], list[CorpusChunk]]:
        # Policy rule (section 7.2 / SQ-059): factual return queries state no figures.
        if plan.topic == "returns_history":
            return [
                f"Historical trailing return figures for {source.title} are not stated "
                "directly in support replies under our facts-only policy.",
                "Please view the official scheme factsheet and performance disclosures at the "
                "cited source link below.",
            ], evidence_chunks[:1]

        if plan.topic == "nav_history":
            return [
                f"Official Net Asset Value (NAV) disclosures and historical records for "
                f"{source.title} are published on the AMC's scheme page.",
                "Please use the official link below to inspect verified NAV history.",
            ], evidence_chunks[:1]

        if self._llm is not None:
            ev_block = "\n\n".join(
                f"[{ch.id}] ({ch.section_heading}): {ch.text}" for ch in evidence_chunks
            )
            prompt = (
                f"Question: {plan.normalized_question}\n"
                f"Official Source: {source.title}\n"
                f"Evidence Chunks:\n{ev_block}"
            )
            llm_out = self._llm.generate_structured(
                prompt,
                RAGSynthesisOutput,
                system=self._system_prompt,
                temperature=0.0,
            )
            cleaned_llm = [
                _clean_sentence(s)
                for s in llm_out.draft_sentences
                if s and _clean_sentence(s)
            ][:REPLY_MAX_SENTENCES]
            if cleaned_llm:
                joined = " ".join(cleaned_llm)
                grounding = verify_grounding(joined, [c.text for c in evidence_chunks])
                ok_scope, _ = check_draft_scope(joined)
                if grounding.grounded and ok_scope:
                    return cleaned_llm, evidence_chunks

        extracted = _extract_relevant_sentences(
            plan.normalized_question,
            plan.topic,
            evidence_chunks,
            max_sentences=2,
        )
        return extracted, evidence_chunks

    def answer(self, plan: QueryPlan, *, top_k: int = 6) -> RAGDraftResult:
        """Execute Tier 1 canonical reuse (if enabled), else Tier 2 retrieval & synthesis."""
        if self._canonical_reuse_enabled and self._canonical_store is not None:
            match = self._canonical_store.lookup(
                query=plan.normalized_question,
                topic=plan.topic,
                scheme_id=plan.scheme_id,
                entities=plan.entities,
            )
            if match is not None:
                canonical_res = self._answer_from_canonical(plan, match)
                if canonical_res is not None:
                    return canonical_res

        primary_query = plan.sub_queries[0] if plan.sub_queries else plan.normalized_question
        search_res: CorpusSearchResult = corpus_search(
            primary_query,
            retriever=self._retriever,
            sources=self._sources,
            embedder=self._embedder,
            allowlist=self._allowlist,
            top_k=top_k,
            scheme_id=plan.scheme_id,
        )

        # Merge attempted_docs across multi-part sub-queries (P3-03), capped at 5.
        attempted = list(search_res.attempted_docs)
        if len(plan.sub_queries) > 1:
            for sub_q in plan.sub_queries[1:]:
                sub_res = corpus_search(
                    sub_q,
                    retriever=self._retriever,
                    sources=self._sources,
                    embedder=self._embedder,
                    allowlist=self._allowlist,
                    top_k=2,
                )
                for title in sub_res.attempted_docs:
                    if title not in attempted and len(attempted) < 5:
                        attempted.append(title)

        if not search_res.covered or not search_res.hits:
            # Policy rule (section 7.2 / SQ-059 / SQ-060): factual return/NAV queries on a
            # covered registered scheme link directly to the official scheme page without figures.
            if plan.topic in {"returns_history", "nav_history"} and plan.scheme_id:
                scheme_src = next(
                    (s for s in self._sources if s.scheme_id == plan.scheme_id),
                    None,
                )
                scheme_chunks = (
                    self._chunks_by_source.get(scheme_src.id, [])
                    if scheme_src is not None
                    else []
                )
                if scheme_src is not None and scheme_chunks:
                    citation_url = self._allowlist.resolve_url(scheme_src.id)
                    sentences, used_chunks = self._synthesize_sentences(
                        plan, scheme_src, scheme_chunks[:1]
                    )
                    draft_text = " ".join(sentences[:REPLY_MAX_SENTENCES]).strip()
                    footer = _format_footer(scheme_src, self._clock)
                    return RAGDraftResult(
                        covered=True,
                        draft_text=draft_text,
                        source_id=scheme_src.id,
                        citation_url=citation_url,
                        footer=footer,
                        routing_note=(
                            f"Routing: FACTUAL ({plan.cluster_key}) via TIER_2 -> {scheme_src.id}"
                        ),
                        evidence_chunk_ids=[ch.id for ch in used_chunks],
                        evidence_refs=[
                            EvidenceRef(
                                chunk_id=ch.id,
                                source_id=scheme_src.id,
                                snippet=ch.text[:400],
                                url=citation_url,
                            )
                            for ch in used_chunks
                        ],
                        attempted_docs=attempted[:5],
                        retrieval_mode=RetrievalMode.TIER_2,
                        reviewer_flags=[],
                        compliance_verdict="PASS",
                    )
            return self._build_not_covered(plan, attempted)

        primary_src, evidence_chunks = _select_primary_source_and_chunks(
            plan,
            search_res.hits,
            all_chunks_by_source=self._chunks_by_source,
        )
        # Re-resolve through allowlist (throws DisallowedSourceError if invalid).
        citation_url = self._allowlist.resolve_url(primary_src.id)

        sentences, used_chunks = self._synthesize_sentences(plan, primary_src, evidence_chunks)
        if len(plan.sub_queries) > 1 and len(sentences) < REPLY_MAX_SENTENCES:
            sentences.append(
                "Note: This reply cites the single primary official source for the first "
                "question part; please ask any remaining topic separately if needed."
            )

        draft_text = " ".join(sentences[:REPLY_MAX_SENTENCES]).strip()
        draft_text, _ = redact_pii(draft_text)
        footer = _format_footer(primary_src, self._clock)

        evidence_refs = [
            EvidenceRef(
                chunk_id=ch.id,
                source_id=primary_src.id,
                snippet=ch.text[:400],
                url=citation_url,
            )
            for ch in used_chunks
        ]

        return RAGDraftResult(
            covered=True,
            draft_text=draft_text,
            source_id=primary_src.id,
            citation_url=citation_url,
            footer=footer,
            routing_note=(
                f"Routing: FACTUAL ({plan.cluster_key}) via TIER_2 -> {primary_src.id}"
            ),
            evidence_chunk_ids=[ch.id for ch in used_chunks],
            evidence_refs=evidence_refs,
            attempted_docs=attempted[:5],
            retrieval_mode=RetrievalMode.TIER_2,
            reviewer_flags=[],
            compliance_verdict="PASS",
        )

    def repair(
        self,
        plan: QueryPlan,
        prior: RAGDraftResult,
        *,
        issues: list[str],
    ) -> RAGDraftResult:
        """Single automatic repair pass using strictly grounded extractive sentences (P3-04)."""
        if not prior.covered or not prior.source_id:
            return prior

        source = self._sources_by_id.get(prior.source_id)
        if source is None:
            return self._build_not_covered(plan, prior.attempted_docs)

        citation_url = self._allowlist.resolve_url(source.id)
        chunk_lookup = {
            c.id: c for c in self._chunks_by_source.get(source.id, [])
        }
        ev_chunks = [chunk_lookup[cid] for cid in prior.evidence_chunk_ids if cid in chunk_lookup]
        if not ev_chunks:
            ev_chunks = self._chunks_by_source.get(source.id, [])[:2]

        # Re-synthesize conservatively (1-2 clean extractive sentences).
        repaired_sents = _extract_relevant_sentences(
            plan.normalized_question,
            plan.topic,
            ev_chunks,
            max_sentences=2,
        )
        if plan.topic == "returns_history":
            repaired_sents = [
                f"Historical return figures for {source.title} are not quoted in support "
                "replies; please consult the official scheme factsheet link below."
            ]

        repaired_text = " ".join(repaired_sents[:REPLY_MAX_SENTENCES]).strip()
        repaired_text, _ = redact_pii(repaired_text)
        if not repaired_text:
            return self._build_not_covered(plan, prior.attempted_docs)

        return prior.model_copy(
            update={
                "draft_text": repaired_text,
                "citation_url": citation_url,
                "routing_note": f"{prior.routing_note} [repaired after: {'; '.join(issues[:2])}]",
            }
        )
