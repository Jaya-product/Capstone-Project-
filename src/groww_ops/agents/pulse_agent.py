"""Weekly Pulse agent: selects 3 quote_eligible review_ids, 3 actions, and enforces <=250w."""

from __future__ import annotations

from pydantic import BaseModel, Field

from groww_ops.agents.prompts import load_prompt
from groww_ops.config import MIN_REVIEW_CHARS, PULSE_MAX_WORDS
from groww_ops.domain.models import Review, Theme, ThemeTrend, WeeklyPulse
from groww_ops.domain.ports import LLMPort
from groww_ops.domain.text import generate_safe_id
from groww_ops.guardrails.pii import detect_pii
from groww_ops.guardrails.sentences import split_sentences
from groww_ops.guardrails.validators import require_valid, validate_pulse

_THEME_ACTION_TEMPLATES: dict[str, str] = {
    "withdrawals": (
        "Clarify payout vs. redemption settlement timelines inline on the withdrawal screen."
    ),
    "payments": (
        "Surface live UPI AutoPay mandate status and failure guidance in the SIP payment flow."
    ),
    "KYC": (
        "Add a real-time CKYC/KRA verification checklist before users place mutual fund orders."
    ),
    "statements": (
        "Provide a shortcut to download CAS and Capital Gains statements in Portfolio Reports."
    ),
    "onboarding": (
        "Streamline initial account setup, biometric login fallback, and in-app help routing."
    ),
}


class PulseDraftOutput(BaseModel):
    """Structured LLM output for Weekly Pulse synthesis."""

    overview: str = ""
    selected_review_ids: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)


class PulseRewriteOutput(BaseModel):
    """Structured LLM rewrite output when initial pulse exceeds 250 words."""

    overview: str = ""
    theme_summaries: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)


def _ensure_complete_sentence(text: str) -> str:
    cleaned = " ".join(text.split()).strip()
    if not cleaned:
        return ""
    if cleaned[-1] not in ".!?":
        cleaned = cleaned.rstrip(",;:-") + "."
    return cleaned


def _trim_at_sentence_or_word_boundary(
    text: str,
    *,
    max_words: int,
    allow_word_fallback: bool = True,
) -> str:
    """Keep complete sentences within max_words; fall back to whole words only if needed."""
    cleaned = " ".join(text.split()).strip()
    if not cleaned:
        return ""
    if len(cleaned.split()) <= max_words:
        return _ensure_complete_sentence(cleaned)

    sents = [s.strip() for s in split_sentences(cleaned) if s.strip()]
    kept: list[str] = []
    for sent in sents:
        candidate = " ".join([*kept, sent])
        if len(candidate.split()) <= max_words:
            kept.append(sent)
        else:
            break

    if kept:
        return _ensure_complete_sentence(" ".join(kept))

    if not allow_word_fallback:
        return ""

    words = cleaned.split()[:max_words]
    if not words:
        return ""
    return " ".join(words).rstrip(",;:-") + "."


def _extract_verbatim_substring(
    text: str,
    *,
    max_words: int = 20,
    max_chars: int = 120,
) -> str:
    """Return a contiguous substring of `text` ending on a whole-word boundary."""
    if len(text) <= max_chars and len(text.split()) <= max_words:
        return text

    # Prefer full sentences if the first sentence fits cleanly.
    sents = [s.strip() for s in split_sentences(text) if s.strip()]
    if sents and sents[0] in text:
        first_sent = sents[0]
        if len(first_sent) <= max_chars and len(first_sent.split()) <= max_words:
            return first_sent

    # Clip strictly at a whole-word boundary (never mid-word) and preserve contiguous slice.
    word_count = 0
    end_idx = 0
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        while i < n and not text[i].isspace():
            i += 1
        if i > max_chars and end_idx > 0:
            break
        word_count += 1
        end_idx = i
        if word_count >= max_words:
            break
        if start == 0 and end_idx > max_chars:
            break

    clipped = text[:end_idx].strip() if end_idx > 0 else text.split()[0]
    assert clipped in text
    return clipped


def _is_quote_candidate(rev: Review, *, min_chars: int = MIN_REVIEW_CHARS) -> bool:
    if rev.rating > 2:
        return False
    if not rev.quote_eligible:
        return False
    if len(rev.sanitized_text.strip()) < min_chars:
        return False
    if "[REDACTED_" in rev.sanitized_text:
        return False
    if detect_pii(rev.sanitized_text).has_pii:
        return False
    return True


def _select_quote_reviews(
    top_themes: list[Theme],
    reviews_by_id: dict[str, Review],
    *,
    preferred_ids: list[str] | None = None,
) -> list[Review]:
    """Select 3 distinct quote_eligible reviews, preferring 1 per top theme."""
    top_pool_ids: list[str] = []
    seen_pool: set[str] = set()
    for theme in top_themes:
        for rid in theme.review_ids:
            if rid not in seen_pool:
                seen_pool.add(rid)
                top_pool_ids.append(rid)

    eligible_in_top: dict[str, Review] = {}
    for rid in top_pool_ids:
        rev = reviews_by_id.get(rid)
        if rev is not None and _is_quote_candidate(rev):
            eligible_in_top[rid] = rev

    chosen: list[Review] = []
    chosen_ids: set[str] = set()

    for rid in preferred_ids or []:
        if rid in eligible_in_top and rid not in chosen_ids:
            chosen.append(eligible_in_top[rid])
            chosen_ids.add(rid)
            if len(chosen) == 3:
                return chosen

    def _rank_key(rev: Review) -> tuple[int, int, str]:
        in_sweet_spot = 0 if 45 <= len(rev.sanitized_text) <= 220 else 1
        return (rev.rating, in_sweet_spot, rev.review_id)

    for theme in top_themes:
        if len(chosen) == 3:
            break
        theme_candidates = [
            eligible_in_top[rid]
            for rid in theme.review_ids
            if rid in eligible_in_top and rid not in chosen_ids
        ]
        if theme_candidates:
            theme_candidates.sort(key=_rank_key)
            pick = theme_candidates[0]
            chosen.append(pick)
            chosen_ids.add(pick.review_id)

    if len(chosen) < 3:
        rest = [r for rid, r in eligible_in_top.items() if rid not in chosen_ids]
        rest.sort(key=_rank_key)
        for pick in rest:
            chosen.append(pick)
            chosen_ids.add(pick.review_id)
            if len(chosen) == 3:
                return chosen

    # Last resort within top_themes only: allow shorter 1-2 star eligible complaints if <3 exist.
    if len(chosen) < 3:
        short_top = [
            reviews_by_id[rid]
            for rid in top_pool_ids
            if rid not in chosen_ids
            and rid in reviews_by_id
            and _is_quote_candidate(reviews_by_id[rid], min_chars=1)
        ]
        short_top.sort(key=_rank_key)
        for pick in short_top:
            chosen.append(pick)
            chosen_ids.add(pick.review_id)
            if len(chosen) == 3:
                break

    return chosen[:3]


def _build_actions(
    top_themes: list[Theme],
    *,
    llm_actions: list[str] | None = None,
) -> list[str]:
    cleaned_llm = [
        _ensure_complete_sentence(a)
        for a in (llm_actions or [])
        if a and a.strip() and not detect_pii(a).has_pii
    ]
    if len(cleaned_llm) == 3:
        return cleaned_llm

    actions: list[str] = []
    for theme in top_themes[:3]:
        tpl = _THEME_ACTION_TEMPLATES.get(
            theme.theme_name,
            f"Publish clear in-app guidance and support macros for {theme.theme_name}.",
        )
        actions.append(_ensure_complete_sentence(tpl))
    while len(actions) < 3:
        actions.append(
            "Audit top support macro links against official AMC, SEBI, and Groww documentation."
        )
    return actions[:3]


def _render_pulse_markdown(
    *,
    week_label: str,
    analysed_reviews: int,
    top_themes: list[Theme],
    theme_summaries: list[str],
    trends_by_theme: dict[str, ThemeTrend],
    quotes: list[dict[str, str]],
    actions: list[str],
    surfaced_questions: list[dict[str, object]],
    overview: str,
) -> str:
    lines: list[str] = [
        f"## Weekly Product Pulse — {week_label}",
        "",
        _ensure_complete_sentence(overview),
        "",
        f"**Top Themes ({analysed_reviews} reviews analysed)**",
    ]
    for idx, theme in enumerate(top_themes[:3]):
        trend = trends_by_theme.get(theme.theme_name)
        trend_str = f" [{trend.label.value} {trend.delta:+d}]" if trend is not None else ""
        summary = theme_summaries[idx] if idx < len(theme_summaries) else ""
        summary = _ensure_complete_sentence(summary) if summary.strip() else ""
        if summary:
            lines.append(
                f"- #{theme.rank} **{theme.theme_name}** ({theme.review_count} reviews"
                f"{trend_str}): {summary}"
            )
        else:
            lines.append(
                f"- #{theme.rank} **{theme.theme_name}** ({theme.review_count} reviews"
                f"{trend_str})"
            )

    if surfaced_questions:
        lines.extend(["", "**Surfaced Investor Questions (>=5x/7d)**"])
        for sq in surfaced_questions[:3]:
            ck = str(sq.get("cluster_key", "question"))
            cnt = sq.get("count", 0)
            lines.append(f"- `{ck}` ({cnt} occurrences)")

    lines.extend(["", "**Verbatim Investor Quotes**"])
    for q in quotes:
        lines.append(f'- "{q["text"]}" — `{q["review_id"]}`')

    lines.extend(["", "**Recommended Actions**"])
    for idx, act in enumerate(actions, start=1):
        lines.append(f"{idx}. {_ensure_complete_sentence(act)}")

    return "\n".join(lines).strip()


class PulseAgent:
    """Synthesizes the <=250-word Weekly Pulse with 3 verbatim quotes and 3 actions."""

    def __init__(self, *, llm: LLMPort | None = None) -> None:
        self._llm = llm
        self._system_prompt = load_prompt("pulse_v1.txt")

    def _default_overview(
        self,
        *,
        week_label: str,
        analysed_reviews: int,
        top_themes: list[Theme],
    ) -> str:
        top_names = ", ".join(t.theme_name for t in top_themes[:3])
        return (
            f"Analysed {analysed_reviews} Play Store reviews for {week_label}; "
            f"the top themes are {top_names}."
        )

    def _sanitize_overview(
        self,
        candidate: str,
        *,
        week_label: str,
        analysed_reviews: int,
        total_reviews: int,
        top_themes: list[Theme],
    ) -> str:
        cleaned = _ensure_complete_sentence(candidate)
        if not cleaned or detect_pii(cleaned).has_pii:
            return self._default_overview(
                week_label=week_label,
                analysed_reviews=analysed_reviews,
                top_themes=top_themes,
            )
        # Enforce opening line states analysed_reviews, not total_reviews when they differ.
        if total_reviews != analysed_reviews and str(total_reviews) in cleaned:
            return self._default_overview(
                week_label=week_label,
                analysed_reviews=analysed_reviews,
                top_themes=top_themes,
            )
        if str(analysed_reviews) not in cleaned:
            return f"Analysed {analysed_reviews} reviews for {week_label}. {cleaned}"
        return cleaned

    def _rewrite_shorter_once(
        self,
        *,
        current_markdown: str,
        week_label: str,
        analysed_reviews: int,
        top_themes: list[Theme],
    ) -> PulseRewriteOutput | None:
        if self._llm is None:
            return None
        current_words = len(current_markdown.split())
        theme_names = ", ".join(t.theme_name for t in top_themes[:3])
        prompt = (
            f"The draft Weekly Pulse for {week_label} is {current_words} words, which exceeds "
            f"the {PULSE_MAX_WORDS}-word cap.\n"
            f"Rewrite ONLY the overview, 3 theme_summaries (matching {theme_names}), "
            "and 3 actions so the full pulse fits under 250 words.\n"
            "Rules:\n"
            f"- `overview`: 1 complete sentence (<=22 words) stating {analysed_reviews} "
            "reviews were analysed.\n"
            "- `theme_summaries`: 3 items, each 1 short complete sentence (<=16 words) "
            "ending in a period.\n"
            "- `actions`: 3 items, each 1 short complete sentence (<=18 words) "
            "ending in a period.\n"
            "- Never truncate mid-sentence and never include PII.\n\n"
            f"Current draft:\n{current_markdown}"
        )
        out = self._llm.generate_structured(
            prompt,
            PulseRewriteOutput,
            system=self._system_prompt,
            temperature=0.0,
        )
        if not out.overview and not out.actions and not out.theme_summaries:
            return None
        return out

    def generate(
        self,
        *,
        run_id: str,
        week_label: str,
        top_themes: list[Theme],
        reviews_by_id: dict[str, Review],
        total_reviews: int,
        analysed_reviews: int | None = None,
        trends: list[ThemeTrend] | None = None,
        surfaced_questions: list[dict[str, object]] | None = None,
    ) -> WeeklyPulse:
        """Build and validate a WeeklyPulse strictly respecting <=250 words, 3 quotes, 3 actions."""
        surfaced = list(surfaced_questions or [])
        trends_by_theme = {t.theme_name: t for t in (trends or [])}
        analysed_count = (
            analysed_reviews if analysed_reviews is not None else total_reviews
        )

        llm_out = PulseDraftOutput()
        if self._llm is not None and top_themes:
            candidate_ids: list[str] = []
            for theme in top_themes[:3]:
                per_theme = 0
                for rid in theme.review_ids:
                    rev = reviews_by_id.get(rid)
                    if rev is not None and _is_quote_candidate(rev):
                        candidate_ids.append(rid)
                        per_theme += 1
                        if per_theme >= 4:
                            break

            theme_lines = "\n".join(
                f"- #{t.rank} {t.theme_name}: {t.review_count} reviews. {t.confusion_summary}"
                for t in top_themes[:3]
            )
            sample_lines = "\n".join(
                f"- {rid}: {reviews_by_id[rid].sanitized_text[:140]}"
                for rid in candidate_ids
                if rid in reviews_by_id
            )
            prompt = (
                f"Week: {week_label} (reviews analysed: {analysed_count})\n"
                f"Top themes:\n{theme_lines}\n\n"
                f"Candidate quote_eligible review_ids:\n{sample_lines}\n\n"
                f"Return: (1) overview as one complete sentence <=25 words stating "
                f"{analysed_count} reviews analysed, (2) 3 selected_review_ids, "
                "and (3) 3 complete-sentence actions <=20 words each."
            )
            llm_out = self._llm.generate_structured(
                prompt,
                PulseDraftOutput,
                system=self._system_prompt,
                temperature=0.0,
            )

        selected_reviews = _select_quote_reviews(
            top_themes[:3],
            reviews_by_id,
            preferred_ids=llm_out.selected_review_ids,
        )
        actions = _build_actions(top_themes[:3], llm_actions=llm_out.actions)
        overview = self._sanitize_overview(
            llm_out.overview,
            week_label=week_label,
            analysed_reviews=analysed_count,
            total_reviews=total_reviews,
            top_themes=top_themes[:3],
        )
        theme_summaries = [
            _ensure_complete_sentence(t.confusion_summary) for t in top_themes[:3]
        ]

        def _make_quotes(max_words: int, max_chars: int) -> list[dict[str, str]]:
            return [
                {
                    "review_id": rev.review_id,
                    "text": _extract_verbatim_substring(
                        rev.sanitized_text,
                        max_words=max_words,
                        max_chars=max_chars,
                    ),
                }
                for rev in selected_reviews
            ]

        quotes = _make_quotes(max_words=24, max_chars=140)
        markdown = _render_pulse_markdown(
            week_label=week_label,
            analysed_reviews=analysed_count,
            top_themes=top_themes,
            theme_summaries=theme_summaries,
            trends_by_theme=trends_by_theme,
            quotes=quotes,
            actions=actions,
            surfaced_questions=surfaced,
            overview=overview,
        )

        # If over 250 words, ask the model once to rewrite it shorter.
        if len(markdown.split()) > PULSE_MAX_WORDS and self._llm is not None:
            rewrite = self._rewrite_shorter_once(
                current_markdown=markdown,
                week_label=week_label,
                analysed_reviews=analysed_count,
                top_themes=top_themes[:3],
            )
            if rewrite is not None:
                if rewrite.overview.strip():
                    overview = self._sanitize_overview(
                        rewrite.overview,
                        week_label=week_label,
                        analysed_reviews=analysed_count,
                        total_reviews=total_reviews,
                        top_themes=top_themes[:3],
                    )
                if len(rewrite.theme_summaries) >= len(top_themes[:3]):
                    rewritten_summaries = [
                        _ensure_complete_sentence(s)
                        for s in rewrite.theme_summaries[: len(top_themes[:3])]
                    ]
                    if all(s and not detect_pii(s).has_pii for s in rewritten_summaries):
                        theme_summaries = rewritten_summaries
                if len(rewrite.actions) == 3:
                    actions = _build_actions(top_themes[:3], llm_actions=rewrite.actions)

                markdown = _render_pulse_markdown(
                    week_label=week_label,
                    analysed_reviews=analysed_count,
                    top_themes=top_themes,
                    theme_summaries=theme_summaries,
                    trends_by_theme=trends_by_theme,
                    quotes=quotes,
                    actions=actions,
                    surfaced_questions=surfaced,
                    overview=overview,
                )

        # If still over 250 words, trim at whole-sentence boundaries (whole-word for quotes).
        if len(markdown.split()) > PULSE_MAX_WORDS:
            for quote_words, quote_chars, sum_words, ov_words, act_words in (
                (20, 120, 18, 22, 24),
                (16, 95, 14, 18, 20),
                (14, 80, 0, 16, 18),
                (10, 60, 0, 12, 14),
            ):
                ov_trimmed = _trim_at_sentence_or_word_boundary(
                    overview, max_words=ov_words, allow_word_fallback=True
                )
                if str(analysed_count) not in ov_trimmed:
                    ov_trimmed = self._default_overview(
                        week_label=week_label,
                        analysed_reviews=analysed_count,
                        top_themes=top_themes[:3],
                    )
                sum_trimmed = [
                    (
                        _trim_at_sentence_or_word_boundary(
                            s, max_words=sum_words, allow_word_fallback=False
                        )
                        if sum_words > 0
                        else ""
                    )
                    for s in theme_summaries
                ]
                act_trimmed = [
                    _trim_at_sentence_or_word_boundary(
                        a, max_words=act_words, allow_word_fallback=True
                    )
                    for a in actions
                ]
                quotes = _make_quotes(max_words=quote_words, max_chars=quote_chars)
                markdown = _render_pulse_markdown(
                    week_label=week_label,
                    analysed_reviews=analysed_count,
                    top_themes=top_themes,
                    theme_summaries=sum_trimmed,
                    trends_by_theme=trends_by_theme,
                    quotes=quotes,
                    actions=act_trimmed,
                    surfaced_questions=surfaced,
                    overview=ov_trimmed,
                )
                if len(markdown.split()) <= PULSE_MAX_WORDS:
                    actions = act_trimmed
                    break

        validation = validate_pulse(
            markdown,
            quotes=quotes,
            actions=actions,
            reviews_by_id=reviews_by_id,
        )
        require_valid(validation)

        return WeeklyPulse(
            id=generate_safe_id("WP"),
            run_id=run_id,
            markdown=markdown,
            word_count=len(markdown.split()),
            quotes=quotes,
            actions=actions,
            surfaced_questions=surfaced,
        )
