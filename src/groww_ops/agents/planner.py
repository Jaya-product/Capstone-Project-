"""Query Planner agent: extracts entities, sub-queries, and deterministic cluster_key."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from groww_ops.agents.prompts import load_prompt
from groww_ops.domain.ports import LLMPort
from groww_ops.guardrails.normalize import normalize_text

# Controlled scheme alias map resolving spelling/legacy variants to manifest scheme_ids.
_SCHEME_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)\bhdfc\s+large\s*(?:and|&)\s*mid[\s-]*cap\b"),
        "hdfc_large_and_mid_cap",
    ),
    (
        re.compile(r"(?i)\bhdfc\s+mid[\s-]*cap(?:\s+opportunities)?\b"),
        "hdfc_mid_cap",
    ),
    (re.compile(r"(?i)\bhdfc\s+flexi[\s-]*cap\b"), "hdfc_flexi_cap"),
    (re.compile(r"(?i)\bhdfc\s+large[\s-]*cap\b"), "hdfc_large_cap"),
    (re.compile(r"(?i)\bhdfc\s+small[\s-]*cap\b"), "hdfc_small_cap"),
    (
        re.compile(r"(?i)\bhdfc\s+(?:balanced\s+advantage|baf)\b"),
        "hdfc_balanced_advantage",
    ),
    (
        re.compile(r"(?i)\bhdfc\s+(?:elss|tax\s*saver)\b"),
        "hdfc_elss_tax_saver",
    ),
    (re.compile(r"(?i)\bhdfc\s+liquid\b"), "hdfc_liquid"),
    (re.compile(r"(?i)\bhdfc\s+(?:bse\s+)?sensex(?:\s+index)?\b"), "hdfc_bse_sensex_index"),
    (re.compile(r"(?i)\bhdfc\s+focused\b"), "hdfc_focused"),
    (re.compile(r"(?i)\bhdfc\s+arbitrage\b"), "hdfc_arbitrage"),
    (re.compile(r"(?i)\bhdfc\s+short[\s-]*term(?:\s+debt)?\b"), "hdfc_short_term"),
    (re.compile(r"(?i)\bhdfc\s+multi[\s-]*asset(?:\s+allocation)?\b"), "hdfc_multi_asset"),
    (re.compile(r"(?i)\bhdfc\s+equity\s+savings\b"), "hdfc_equity_savings"),
    (re.compile(r"(?i)\bhdfc\s+corporate\s+bond\b"), "hdfc_corporate_bond"),
)

# Controlled topic vocabulary + alias map (order matters: specific before broad).
_TOPIC_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\b(?:expense\s+ratio|total\s+expense\s+ratio|ter\b|annual\s+charges?)\b"
        ),
        "expense_ratio",
    ),
    (re.compile(r"(?i)\b(?:exit\s+load|graded\s+exit\s+load)\b"), "exit_load"),
    (re.compile(r"(?i)\bbenchmark\b"), "benchmark"),
    (re.compile(r"(?i)\block[\s-]*in\b"), "lock_in"),
    (
        re.compile(r"(?i)\b(?:minimum\s+sip|min\s+sip|minimum\s+investment|minimum\s+lumpsum)\b"),
        "min_investment",
    ),
    (re.compile(r"(?i)\b(?:riskometer|risk\s+level|risk\s+rating)\b"), "riskometer"),
    (re.compile(r"(?i)\b(?:fund\s+manager|who\s+manages)\b"), "fund_manager"),
    (re.compile(r"(?i)\b(?:investment\s+objective|objective\s+of)\b"), "investment_objective"),
    (
        re.compile(r"(?i)\b(?:asset\s+allocation|investment\s+universe)\b"),
        "asset_allocation",
    ),
    (
        re.compile(r"(?i)\b(?:trailing\s+returns?|historical\s+.*returns?|\d+[\s-]*year\s+returns?)\b"),
        "returns_history",
    ),
    (re.compile(r"(?i)\bnav\s+history|official\s+nav\b"), "nav_history"),
    (re.compile(r"(?i)\b(?:capital\s+gains)\b"), "capital_gains"),
    (re.compile(r"(?i)\b(?:cas|consolidated\s+account\s+statement)\b"), "cas_statement"),
    (re.compile(r"(?i)\bautopay|mandate\b"), "autopay"),
    (re.compile(r"(?i)\b(?:e[\s-]*kyc|kyc)\b"), "kyc"),
    (re.compile(r"(?i)\b(?:demat|onboarding)\b"), "demat_onboarding"),
    (re.compile(r"(?i)\b(?:investor\s+charter)\b"), "investor_charter"),
    (re.compile(r"(?i)\b(?:grievance|sebi\s+investor\s+support|scores)\b"), "grievance"),
    (
        re.compile(r"(?i)\b(?:direct\s+and\s+regular|direct\s+vs\.?\s+regular)\b"),
        "direct_vs_regular",
    ),
    (
        re.compile(r"(?i)\b(?:customer\s+support|customer\s+care|contact\s+groww)\b"),
        "customer_support",
    ),
    (re.compile(r"(?i)\b(?:redeem|redemption)\b"), "redemption"),
    (re.compile(r"(?i)\b(?:withdraw|withdrawal)\b"), "withdrawal"),
    (re.compile(r"(?i)\b(?:systematic\s+investment\s+plan|sip)\b"), "sip"),
)

_MULTIPART_SPLIT_RE = re.compile(
    r"(?i)\s*(?:\?\s+|;\s+|\band\s+(?=(?:how|what|where|when|why|which|who|can|do|does|is)\b))"
)


class QueryPlan(BaseModel):
    """Structured query plan emitted by PlannerAgent."""

    normalized_question: str
    scheme_id: str | None = None
    topic: str = "general_mf"
    cluster_key: str
    sub_queries: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)


class _LLMPlanSupplement(BaseModel):
    topic: str = "general_mf"
    scheme_id: str | None = None


def resolve_scheme_id(text: str) -> str | None:
    """Resolve an explicit scheme mention (including spelling aliases) to manifest scheme_id."""
    norm = normalize_text(text)
    for pattern, scheme_id in _SCHEME_ALIASES:
        if pattern.search(norm):
            return scheme_id
    return None


def resolve_topic(text: str) -> str:
    """Resolve question text to a controlled-vocabulary topic key."""
    norm = normalize_text(text)
    for pattern, topic in _TOPIC_ALIASES:
        if pattern.search(norm):
            return topic
    return "general_mf"


def split_sub_queries(question: str) -> list[str]:
    """Split multi-part investor questions while preserving single-intent queries."""
    norm = " ".join(normalize_text(question).split()).strip()
    if not norm:
        return []
    parts = [p.strip(" ?;.") for p in _MULTIPART_SPLIT_RE.split(norm) if p.strip(" ?;.")]
    if len(parts) <= 1:
        return [norm]
    # Only keep split when parts resolve to distinct topics or schemes.
    distinct_sigs = {(resolve_topic(p), resolve_scheme_id(p)) for p in parts}
    if len(distinct_sigs) > 1:
        return parts
    return [norm]


class PlannerAgent:
    """Deterministic-first Query Planner with optional LLMPort fallback."""

    def __init__(self, *, llm: LLMPort | None = None) -> None:
        self._llm = llm
        self._system_prompt = load_prompt("planner_v1.txt")

    def plan(self, question: str) -> QueryPlan:
        """Extract scheme_id, topic, sub-queries, entities, and cluster_key."""
        norm = " ".join(normalize_text(question).split()).strip()
        sub_queries = split_sub_queries(norm)
        primary = sub_queries[0] if sub_queries else norm

        scheme_id = resolve_scheme_id(primary) or resolve_scheme_id(norm)
        topic = resolve_topic(primary)
        if topic == "general_mf":
            topic = resolve_topic(norm)

        if topic == "general_mf" and self._llm is not None:
            supp = self._llm.generate_structured(
                f"Question: {norm}",
                _LLMPlanSupplement,
                system=self._system_prompt,
                temperature=0.0,
            )
            if supp.topic and supp.topic != "general_mf":
                topic = re.sub(r"[^a-z0-9_]+", "_", supp.topic.lower()).strip("_") or "general_mf"
            if scheme_id is None and supp.scheme_id:
                scheme_id = resolve_scheme_id(supp.scheme_id) or None

        entities: list[str] = []
        if scheme_id:
            entities.append(scheme_id)
        if topic != "general_mf":
            entities.append(topic)

        cluster_key = f"{topic}:{scheme_id or 'general'}"
        return QueryPlan(
            normalized_question=norm,
            scheme_id=scheme_id,
            topic=topic,
            cluster_key=cluster_key,
            sub_queries=sub_queries or [norm],
            entities=entities,
        )
