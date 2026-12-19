"""Canonical Explainer agent: <=6 grounded bullets + 2 official sources + NO_COVERAGE."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from groww_ops.agents.prompts import load_prompt
from groww_ops.config import EXPLAINER_MAX_BULLETS
from groww_ops.domain.models import (
    CanonicalExplainer,
    CorpusChunk,
    EvidenceRef,
    OfficialSource,
    Theme,
)
from groww_ops.domain.ports import EmbedderPort, LLMPort
from groww_ops.domain.states import ExplainerStatus
from groww_ops.domain.text import generate_safe_id, tokenize_bm25
from groww_ops.guardrails.allowlist import AllowlistRegistry, extract_urls
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.scope import check_draft_scope
from groww_ops.guardrails.sentences import split_sentences
from groww_ops.guardrails.validators import validate_explainer
from groww_ops.retrieval.hybrid import HybridRetriever

# Controlled topic aliases per anchored theme for source qualification.
_THEME_TOPIC_ALIASES: dict[str, frozenset[str]] = {
    "onboarding": frozenset({"onboarding", "demat", "account_handoff"}),
    "kyc": frozenset({"kyc"}),
    "payments": frozenset({"payments", "autopay"}),
    "statements": frozenset({"statements", "cas"}),
    "withdrawals": frozenset({"withdrawals", "redemption"}),
}

_GENERIC_SUMMARY_TOKENS: frozenset[str] = frozenset(
    {
        "about",
        "across",
        "after",
        "app",
        "around",
        "avg",
        "before",
        "being",
        "block",
        "blocking",
        "cause",
        "causing",
        "cluster",
        "clustered",
        "complain",
        "complaining",
        "complaint",
        "complaints",
        "concentrated",
        "confused",
        "confusing",
        "contains",
        "data",
        "delay",
        "delayed",
        "delays",
        "distrust",
        "during",
        "encounter",
        "error",
        "errors",
        "excessive",
        "experience",
        "face",
        "facing",
        "fail",
        "failed",
        "failing",
        "failure",
        "failures",
        "find",
        "frequent",
        "frustrated",
        "frustration",
        "get",
        "getting",
        "glitches",
        "hidden",
        "high",
        "hinder",
        "inaccurate",
        "issue",
        "issues",
        "just",
        "limited",
        "low",
        "make",
        "making",
        "mandatory",
        "many",
        "more",
        "most",
        "non",
        "onboarding",
        "only",
        "payment",
        "payments",
        "platform",
        "prevent",
        "problem",
        "problems",
        "process",
        "processes",
        "prone",
        "rating",
        "reliable",
        "report",
        "reported",
        "requests",
        "review",
        "reviews",
        "slow",
        "some",
        "star",
        "statement",
        "statements",
        "still",
        "struggle",
        "such",
        "technical",
        "timely",
        "turnaround",
        "unable",
        "unclear",
        "under",
        "unexpected",
        "unresponsive",
        "user",
        "users",
        "very",
        "while",
        "withdrawal",
        "withdrawals",
        "without",
    }
)

_THEME_QUERY_HINTS: dict[str, str] = {
    "onboarding": "mutual fund account opening demat onboarding login customer support",
    "kyc": "mutual fund KYC verification PAN Aadhaar CKYC KRA status",
    "payments": "SIP AutoPay OTP UPI bank mandate payment mutual fund",
    "statements": "Consolidated Account Statement CAS capital gains tax statement report",
    "withdrawals": "mutual fund redemption withdrawal payout Groww balance exit load",
}


class ExplainerSynthesisOutput(BaseModel):
    """Structured LLM output for canonical explainer bullets."""

    bullets: list[str] = Field(default_factory=list)


class ExplainerRunResult(BaseModel):
    """Result of trying ranked themes until >=2 official sources qualify or NO_COVERAGE."""

    covered: bool
    explainer: CanonicalExplainer | None = None
    tried_themes: list[str] = Field(default_factory=list)
    reason: str = ""


def _strip_prefix(chunk: CorpusChunk) -> str:
    text = " ".join(chunk.text.split()).strip()
    marker = f"— {chunk.section_heading}:"
    idx = text.find(marker)
    if idx != -1 and idx < 160:
        remainder = text[idx + len(marker) :].strip()
        if remainder:
            return remainder
    return text


def _clean_bullet(raw: str) -> str:
    cleaned = raw.replace("●", "").replace("•", "").lstrip("-* ").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    for url in extract_urls(cleaned):
        cleaned = cleaned.replace(url, "").strip()
    if cleaned and cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


def _extract_grounded_bullets(
    theme_name: str,
    chunks_by_source: list[tuple[OfficialSource, list[CorpusChunk]]],
    *,
    max_bullets: int = EXPLAINER_MAX_BULLETS,
) -> list[str]:
    """Deterministically extract up to max_bullets grounded sentences across both sources."""
    query = _THEME_QUERY_HINTS.get(theme_name.lower(), theme_name)
    q_tokens = set(tokenize_bm25(query, expand_synonyms=True))

    per_source_candidates: list[list[tuple[float, str]]] = []
    for _src, chs in chunks_by_source:
        cands: list[tuple[float, str]] = []
        for ch in chs:
            body = _strip_prefix(ch)
            for sent in split_sentences(body):
                bullet = _clean_bullet(sent)
                if len(bullet) < 22 or len(bullet) > 260:
                    continue
                low = bullet.lower()
                if "click here" in low or low.startswith("disclaimer"):
                    continue
                if detect_pii(bullet).has_pii:
                    continue
                ok_scope, _ = check_draft_scope(bullet)
                if not ok_scope:
                    continue
                s_tokens = set(tokenize_bm25(bullet, expand_synonyms=True))
                overlap = float(len(q_tokens & s_tokens))
                cands.append((overlap, bullet))
        cands.sort(key=lambda item: item[0], reverse=True)
        per_source_candidates.append(cands)

    bullets: list[str] = []
    seen: set[str] = set()
    # Interleave from both official sources so both sources contribute facts.
    max_len = max((len(c) for c in per_source_candidates), default=0)
    for i in range(max_len):
        for cands in per_source_candidates:
            if i >= len(cands):
                continue
            b = cands[i][1]
            if b not in seen:
                seen.add(b)
                bullets.append(b)
                if len(bullets) >= max_bullets:
                    return bullets

    if not bullets:
        for _src, chs in chunks_by_source:
            if chs:
                body = _strip_prefix(chs[0])
                first = _clean_bullet(split_sentences(body)[0] if body else chs[0].section_heading)
                if first and first not in seen and not detect_pii(first).has_pii:
                    seen.add(first)
                    bullets.append(first[:220])
    return bullets[:max_bullets]


class ExplainerAgent:
    """Builds <=6-bullet grounded canonical explainers backed by >=2 official sources."""

    def __init__(
        self,
        *,
        sources: list[OfficialSource],
        chunks: list[CorpusChunk],
        allowlist: AllowlistRegistry,
        embedder: EmbedderPort,
        llm: LLMPort | None = None,
    ) -> None:
        self._sources = sources
        self._sources_by_id = {s.id: s for s in sources}
        self._allowlist = allowlist
        self._embedder = embedder
        self._llm = llm
        self._system_prompt = load_prompt("explainer_v1.txt")

        self._chunks_by_source: dict[str, list[CorpusChunk]] = {}
        for ch in chunks:
            self._chunks_by_source.setdefault(ch.source_id, []).append(ch)

        indexed_sources = [s for s in sources if s.id in self._chunks_by_source]
        indexed_chunks = [ch for ch in chunks if ch.source_id in self._sources_by_id]
        self._retriever = (
            HybridRetriever(indexed_chunks, indexed_sources, allowlist=allowlist)
            if indexed_chunks and indexed_sources
            else None
        )

    def _qualifying_sources_for_theme(
        self,
        theme: Theme,
    ) -> list[tuple[OfficialSource, list[CorpusChunk]]]:
        """Return qualifying official sources (each with chunks) matching `theme` & confusion."""
        aliases = _THEME_TOPIC_ALIASES.get(
            theme.theme_name.lower(),
            frozenset({theme.theme_name.lower()}),
        )

        # Extract specific confusion concepts so unrelated guides (e.g. AutoPay for brokerage
        # complaints) do not qualify solely on a broad theme label.
        summary_tokens = {
            tok
            for tok in tokenize_bm25(theme.confusion_summary or "", expand_synonyms=False)
            if tok not in _GENERIC_SUMMARY_TOKENS and not tok.isdigit()
        }

        # Rank chunks using HybridRetriever so best chunks per source come first.
        ranked_chunks_by_src: dict[str, list[CorpusChunk]] = {}
        if self._retriever is not None:
            query = (
                f"{_THEME_QUERY_HINTS.get(theme.theme_name.lower(), theme.theme_name)} "
                f"{theme.confusion_summary}"
            )
            hits = self._retriever.search(
                query,
                embedder=self._embedder,
                top_k=max(12, len(self._sources) * 2),
            )
            for hit in hits:
                ranked_chunks_by_src.setdefault(hit.source.id, []).append(hit.chunk)

        qualified: list[tuple[int, OfficialSource, list[CorpusChunk]]] = []
        for src in self._sources:
            if not self._allowlist.is_allowlisted_url(src.url):
                continue
            src_chunks = self._chunks_by_source.get(src.id)
            if not src_chunks:
                continue

            src_topics = {t.lower() for t in src.topics}
            if not (src_topics & aliases):
                continue

            ordered_chunks = ranked_chunks_by_src.get(src.id) or src_chunks
            chosen = ordered_chunks[:2]

            if summary_tokens:
                chunk_tokens: set[str] = set()
                for ch in chosen:
                    chunk_tokens.update(
                        tokenize_bm25(
                            f"{src.title} {ch.section_heading} {ch.text}",
                            expand_synonyms=True,
                        )
                    )
                overlap_count = len(summary_tokens & chunk_tokens)
                if overlap_count < 2:
                    continue
            else:
                overlap_count = 0

            # Prefer stronger confusion alignment, non-scheme guides, and direct theme tag match.
            direct_tag = 1 if theme.theme_name.lower() in src_topics else 0
            guide_pref = 1 if src.scheme_id is None else 0
            score = overlap_count * 4 + direct_tag * 2 + guide_pref
            qualified.append((score, src, chosen))

        qualified.sort(key=lambda item: (-item[0], item[1].id))
        return [(src, chs) for _, src, chs in qualified]

    def _synthesize_for_theme(
        self,
        *,
        run_id: str,
        theme: Theme,
        qualified: list[tuple[OfficialSource, list[CorpusChunk]]],
    ) -> CanonicalExplainer | None:
        top_two = qualified[:2]
        source_ids = [src.id for src, _ in top_two]
        evidence_chunks = [ch for _, chs in top_two for ch in chs]
        evidence_texts = [ch.text for ch in evidence_chunks]

        evidence_refs: list[EvidenceRef] = []
        for src, chs in top_two:
            url = self._allowlist.resolve_url(src.id)
            for ch in chs:
                evidence_refs.append(
                    EvidenceRef(
                        chunk_id=ch.id,
                        source_id=src.id,
                        snippet=ch.text[:400],
                        url=url,
                    )
                )

        bullets: list[str] = []
        if self._llm is not None:
            ev_block = "\n".join(
                f"[{ch.source_id} | {ch.section_heading}] {ch.text[:500]}"
                for ch in evidence_chunks
            )
            prompt = (
                f"Theme: {theme.theme_name}\n"
                f"User confusion: {theme.confusion_summary}\n"
                f"Official sources: {', '.join(source_ids)}\n"
                f"Evidence chunks:\n{ev_block}\n\n"
                "Generate up to 6 concise grounded bullets."
            )
            llm_out = self._llm.generate_structured(
                prompt,
                ExplainerSynthesisOutput,
                system=self._system_prompt,
                temperature=0.0,
            )
            candidate = [_clean_bullet(b) for b in llm_out.bullets if b and b.strip()]
            if candidate and self._passes_all_gates(candidate, source_ids, evidence_texts):
                bullets = candidate[:EXPLAINER_MAX_BULLETS]
            elif candidate and self._llm is not None:
                # 1 automatic repair attempt before falling back to extractive bullets
                repair_prompt = (
                    f"{prompt}\n\nPrevious bullets failed strict grounding/scope/cap checks. "
                    "Use ONLY numbers/dates present verbatim in Evidence chunks and <= 6 bullets."
                )
                repaired = self._llm.generate_structured(
                    repair_prompt,
                    ExplainerSynthesisOutput,
                    system=self._system_prompt,
                    temperature=0.0,
                )
                rep_cand = [_clean_bullet(b) for b in repaired.bullets if b and b.strip()]
                if rep_cand and self._passes_all_gates(rep_cand, source_ids, evidence_texts):
                    bullets = rep_cand[:EXPLAINER_MAX_BULLETS]

        if not bullets:
            bullets = _extract_grounded_bullets(theme.theme_name, top_two)

        if not self._passes_all_gates(bullets, source_ids, evidence_texts):
            return None

        return CanonicalExplainer(
            id=generate_safe_id("CE"),
            run_id=run_id,
            topic=theme.theme_name,
            entities=[theme.theme_name],
            bullets=bullets,
            source_ids=source_ids,
            evidence=evidence_refs,
            status=ExplainerStatus.STAGED,
            approved_at=None,
            reuse_count=0,
        )

    def _passes_all_gates(
        self,
        bullets: list[str],
        source_ids: list[str],
        evidence_texts: list[str],
    ) -> bool:
        val = validate_explainer(bullets, source_ids, allowlist=self._allowlist)
        if not val.valid:
            return False
        scope_ok, _ = check_draft_scope("\n".join(bullets))
        if not scope_ok:
            return False
        gr = verify_grounding(bullets, evidence_texts)
        return gr.grounded

    def generate(
        self,
        *,
        run_id: str,
        ranked_themes: list[Theme],
    ) -> ExplainerRunResult:
        """Iterate ranked themes until one has >=2 official sources, else return NO_COVERAGE."""
        tried: list[str] = []
        for theme in ranked_themes:
            tried.append(theme.theme_name)
            qualified = self._qualifying_sources_for_theme(theme)
            if len(qualified) < 2:
                continue
            explainer = self._synthesize_for_theme(
                run_id=run_id,
                theme=theme,
                qualified=qualified,
            )
            if explainer is not None:
                return ExplainerRunResult(
                    covered=True,
                    explainer=explainer,
                    tried_themes=tried,
                    reason=f"Covered '{theme.theme_name}' via {', '.join(explainer.source_ids)}",
                )

        return ExplainerRunResult(
            covered=False,
            explainer=None,
            tried_themes=tried,
            reason=(
                "NO_COVERAGE: No ranked theme had >= 2 qualifying official sources in corpus."
            ),
        )
