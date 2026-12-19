"""Tier 1 Canonical Explainer Store enforcing topic + entity compatibility (Phase 5)."""

from __future__ import annotations

from pydantic import BaseModel

from groww_ops.domain.models import CanonicalExplainer
from groww_ops.domain.ports import EmbedderPort
from groww_ops.domain.states import ExplainerStatus
from groww_ops.domain.text import tokenize_bm25
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.retrieval.hybrid import cosine_similarity

# Maps weekly-theme / canonical explainer topics to compatible PlannerAgent sub-topics.
_TOPIC_FAMILIES: dict[str, frozenset[str]] = {
    "onboarding": frozenset({"onboarding", "demat_onboarding", "customer_support"}),
    "kyc": frozenset({"kyc"}),
    "payments": frozenset({"payments", "autopay", "sip"}),
    "statements": frozenset({"statements", "cas_statement", "capital_gains"}),
    "withdrawals": frozenset({"withdrawals", "withdrawal", "redemption"}),
    "exit_load": frozenset({"exit_load"}),
    "expense_ratio": frozenset({"expense_ratio"}),
    "lock_in": frozenset({"lock_in"}),
    "min_investment": frozenset({"min_investment"}),
    "benchmark": frozenset({"benchmark"}),
    "riskometer": frozenset({"riskometer"}),
}


class CanonicalMatch(BaseModel):
    """Tier 1 canonical explainer match returned before semantic fallback to Tier 2."""

    explainer: CanonicalExplainer
    score: float
    matched_topic: str


def _is_scheme_entity(token: str, known_scheme_ids: frozenset[str]) -> bool:
    low = token.strip().lower()
    if not low:
        return False
    return low in known_scheme_ids or low.startswith("hdfc_") or low.startswith("scheme_")


def _topics_compatible(
    query_topic: str,
    explainer_topic: str,
    explainer_entities: list[str],
) -> bool:
    q_top = query_topic.strip().lower()
    e_top = explainer_topic.strip().lower()
    e_ents = {e.strip().lower() for e in explainer_entities if e.strip()}

    if not q_top or q_top == "general_mf":
        return False
    if q_top == e_top or q_top in e_ents:
        return True
    if q_top in _TOPIC_FAMILIES.get(e_top, frozenset()):
        return True
    if e_top in _TOPIC_FAMILIES.get(q_top, frozenset()):
        return True
    return False


class CanonicalStore:
    """In-memory Tier 1 lookup over ACTIVE canonical explainers.

    Enforces:
    1. Only `ExplainerStatus.ACTIVE` explainers are eligible (STALE/SUPERSEDED/STAGED skipped).
    2. Strict scheme/entity compatibility: a generic explainer never matches a scheme-specific
       query, and a scheme-specific explainer never matches another scheme or generic query.
    3. Topic compatibility before semantic/lexical scoring.
    """

    def __init__(
        self,
        explainers: list[CanonicalExplainer],
        *,
        embedder: EmbedderPort,
        allowlist: AllowlistRegistry | None = None,
        known_scheme_ids: set[str] | frozenset[str] | None = None,
        min_score: float = 0.18,
    ) -> None:
        self._embedder = embedder
        self._min_score = min_score

        scheme_set: set[str] = {s.lower() for s in (known_scheme_ids or set())}
        if allowlist is not None:
            for src in allowlist.list_sources():
                if src.scheme_id:
                    scheme_set.add(src.scheme_id.lower())
        self._known_scheme_ids = frozenset(scheme_set)

        # Retain only ACTIVE explainers with non-empty bullets and official source_ids.
        self._active: list[CanonicalExplainer] = [
            exp
            for exp in explainers
            if exp.status == ExplainerStatus.ACTIVE and exp.bullets and exp.source_ids
        ]
        self._embeddings: dict[str, list[float]] = {}
        if self._active:
            texts = [
                " ".join([exp.topic, *exp.entities, *exp.bullets])
                for exp in self._active
            ]
            vecs = self._embedder.embed_texts(texts)
            for exp, vec in zip(self._active, vecs, strict=True):
                self._embeddings[exp.id] = vec

    def lookup(
        self,
        *,
        query: str,
        topic: str,
        scheme_id: str | None = None,
        entities: list[str] | None = None,
    ) -> CanonicalMatch | None:
        """Return highest-scoring compatible ACTIVE explainer, or None to fall back to Tier 2."""
        if not self._active or not query.strip():
            return None

        query_schemes: set[str] = set()
        if scheme_id and scheme_id.strip():
            query_schemes.add(scheme_id.strip().lower())
        for ent in entities or []:
            if _is_scheme_entity(ent, self._known_scheme_ids):
                query_schemes.add(ent.strip().lower())

        q_vec = self._embedder.embed_query(query)
        q_tokens = set(tokenize_bm25(query, expand_synonyms=True))

        best: CanonicalMatch | None = None
        for exp in self._active:
            # 1. Entity / scheme compatibility gate (P5-04)
            exp_schemes = {
                ent.strip().lower()
                for ent in exp.entities
                if _is_scheme_entity(ent, self._known_scheme_ids)
            }
            if query_schemes:
                if not query_schemes.issubset(exp_schemes):
                    continue
            elif exp_schemes:
                continue

            # 2. Topic compatibility gate
            if not _topics_compatible(topic, exp.topic, exp.entities):
                continue

            # 3. Semantic + lexical score (only after compatibility gates pass)
            exp_vec = self._embeddings.get(exp.id, [])
            dense_sim = max(0.0, cosine_similarity(q_vec, exp_vec))

            exp_text = " ".join([exp.topic, *exp.entities, *exp.bullets])
            exp_tokens = set(tokenize_bm25(exp_text, expand_synonyms=True))
            lexical_recall = (len(q_tokens & exp_tokens) / len(q_tokens)) if q_tokens else 0.0

            score = 0.6 * dense_sim + 0.4 * lexical_recall
            if score < self._min_score:
                continue
            if best is None or score > best.score:
                best = CanonicalMatch(
                    explainer=exp,
                    score=score,
                    matched_topic=exp.topic,
                )

        return best
