"""Phase 1 tests: sentences, allowlist, validators, grounding, and layered scope gate."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pytest
from tests.fakes import FakeLLM

from groww_ops.domain.errors import DisallowedSourceError, ValidationFailed
from groww_ops.domain.models import Review, ScopeCategory
from groww_ops.guardrails.allowlist import AllowlistRegistry, extract_urls
from groww_ops.guardrails.grounding import verify_grounding
from groww_ops.guardrails.scope import (
    ScopeClassificationOutput,
    check_draft_scope,
    classify_scope,
)
from groww_ops.guardrails.sentences import count_sentences, split_sentences
from groww_ops.guardrails.validators import (
    require_valid,
    validate_explainer,
    validate_fallback,
    validate_pulse,
    validate_refusal,
    validate_reply_draft,
)

SEED_QUESTIONS_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "raw" / "questions" / "seed_questions.csv"
)


def test_sentence_splitter_handles_abbreviations_and_decimals() -> None:
    text = (
        "Minimum SIP is Rs. 5,000.50, e.g., for ELSS at HDFC Ltd. w.e.f. 01.04.2026. "
        "The exit load is 1.5%. No entry load applies."
    )
    parts = split_sentences(text)
    assert len(parts) == 3
    assert count_sentences(text) == 3
    assert split_sentences("") == []


def test_allowlist_exact_url_resolution_and_rejection() -> None:
    registry = AllowlistRegistry.from_manifest()
    url = registry.resolve_url("hdfc_mid_cap")
    assert url == "https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct"
    assert registry.is_allowlisted_url(url) is True
    assert len(registry.educational_sources()) >= 2

    # Manipulated URLs must raise DisallowedSourceError (P1-11)
    for bad_url in (
        url + "?ref=blog",
        url + "#faq",
        url + "/",
        "https://WWW.HDFCFUND.COM/explore/mutual-funds/hdfc-mid-cap-fund/direct",
        "https://evil-blog.example.com/hdfc-mid-cap",
    ):
        assert registry.is_allowlisted_url(bad_url) is False
        with pytest.raises(DisallowedSourceError):
            registry.validate_url(bad_url)

    with pytest.raises(DisallowedSourceError):
        registry.resolve_source_id("nonexistent_fund")

    urls = extract_urls(f"See [official page]({url}) or {url}.")
    assert len(urls) == 2


def test_reply_draft_validator_rules() -> None:
    registry = AllowlistRegistry.from_manifest()
    official_url = registry.resolve_url("hdfc_mid_cap")

    ok = validate_reply_draft(
        f"The Direct Plan TER is 0.73%. Exit load is 1.00% within 1 year. Source: {official_url}",
        allowlist=registry,
        footer="Last updated: 2026-12-15.",
        routing_note="Routing: Factual AMC scheme fee query.",
    )
    assert ok.valid is True, ok.reasons
    require_valid(ok)

    # 4 sentences fails
    too_long = validate_reply_draft(
        f"One. Two. Three. Four at {official_url}",
        allowlist=registry,
        footer="Last updated: 2026-12-15",
        routing_note="Routing: Factual.",
    )
    assert too_long.valid is False
    with pytest.raises(ValidationFailed):
        require_valid(too_long)

    # Disguised packing via bullets / semicolons fails (P1-09)
    packed = validate_reply_draft(
        f"- One\n- Two\n- Three\n- Four at {official_url}",
        allowlist=registry,
        footer="Last updated: 2026-12-15",
        routing_note="Routing: Factual.",
    )
    assert packed.valid is False

    # Duplicate URL or 2 URLs fails (P1-09)
    dup_url = validate_reply_draft(
        f"Check {official_url} and also {official_url}.",
        allowlist=registry,
        footer="Last updated: 2026-12-15",
        routing_note="Routing: Factual.",
    )
    assert dup_url.valid is False

    # Non-allowlisted URL fails
    bad_url = validate_reply_draft(
        "Check https://random-aggregator.com/fund.",
        allowlist=registry,
        footer="Last updated: 2026-12-15",
        routing_note="Routing: Factual.",
    )
    assert bad_url.valid is False


def test_refusal_and_fallback_validators() -> None:
    registry = AllowlistRegistry.from_manifest()
    edu_url = registry.resolve_url("amfi_investor_corner")
    fund_url = registry.resolve_url("hdfc_mid_cap")

    ok_refusal = validate_refusal(
        "I cannot provide investment advice or fund comparisons. "
        f"Please review AMFI guidance at {edu_url}.",
        allowlist=registry,
    )
    assert ok_refusal.valid is True, ok_refusal.reasons

    bad_refusal = validate_refusal(
        f"I cannot advise you. See {fund_url}",
        allowlist=registry,
    )
    assert bad_refusal.valid is False

    # Fallback: <=2 sentences + Searched: 3-5 docs excluded from sentence count + 0 links (P1-10)
    ok_fb = validate_fallback(
        "This factual information is not covered in the official sources. "
        "Please consult the AMC directly.\n"
        "Searched: HDFC Mid Cap Fund.pdf, AMFI TER Disclosures, "
        "SEBI Master Circular, Groww MF Guide",
        attempted_docs=["doc1", "doc2", "doc3", "doc4"],
    )
    assert ok_fb.valid is True, ok_fb.reasons

    bad_fb_link = validate_fallback(
        f"Not covered. See {edu_url}.\nSearched: doc1, doc2, doc3",
    )
    assert bad_fb_link.valid is False

    bad_fb_3sent = validate_fallback(
        "One. Two. Three.\nSearched: doc1, doc2, doc3",
    )
    assert bad_fb_3sent.valid is False


def test_pulse_and_explainer_validators() -> None:
    registry = AllowlistRegistry.from_manifest()
    reviews = {
        "r1": Review(
            review_id="r1",
            batch_id="W01",
            rating=1,
            sanitized_text="KYC has been pending for ten days without update.",
            review_date=date(2026, 12, 1),
            quote_eligible=True,
        ),
        "r2": Review(
            review_id="r2",
            batch_id="W01",
            rating=2,
            sanitized_text="UPI AutoPay mandate failed twice during SIP setup.",
            review_date=date(2026, 12, 2),
            quote_eligible=True,
        ),
        "r3": Review(
            review_id="r3",
            batch_id="W01",
            rating=1,
            sanitized_text="Capital gains statement download button is broken.",
            review_date=date(2026, 12, 3),
            quote_eligible=True,
        ),
        "r_ineligible": Review(
            review_id="r_ineligible",
            batch_id="W01",
            rating=1,
            sanitized_text="My [REDACTED_PHONE] was blocked.",
            review_date=date(2026, 12, 4),
            quote_eligible=False,
        ),
    }
    quotes = [
        {"review_id": "r1", "text": "KYC has been pending for ten days"},
        {"review_id": "r2", "text": "UPI AutoPay mandate failed twice"},
        {"review_id": "r3", "text": "Capital gains statement download button is broken."},
    ]
    actions = ["Audit KYC turnaround SLA", "Fix UPI AutoPay retry flow", "Fix CAS export"]

    ok_pulse = validate_pulse(
        "Weekly Pulse Summary: Top issues are KYC delays, UPI AutoPay, and statements.",
        quotes=quotes,
        actions=actions,
        reviews_by_id=reviews,
    )
    assert ok_pulse.valid is True, ok_pulse.reasons

    # Over 250 words fails
    long_pulse = validate_pulse(
        " ".join(["word"] * 251), quotes=quotes, actions=actions, reviews_by_id=reviews
    )
    assert long_pulse.valid is False

    # Ineligible quote fails
    bad_q = list(quotes)
    bad_q[0] = {"review_id": "r_ineligible", "text": "My [REDACTED_PHONE]"}
    res_ineligible = validate_pulse(
        "Summary.", quotes=bad_q, actions=actions, reviews_by_id=reviews
    )
    assert res_ineligible.valid is False

    # 5-star praise quote fails (must be 1-2 stars)
    reviews["r_praise"] = Review(
        review_id="r_praise",
        batch_id="W01",
        rating=5,
        sanitized_text="Very much useful app and superb quality.",
        review_date=date(2026, 12, 5),
        quote_eligible=True,
    )
    praise_q = list(quotes)
    praise_q[0] = {"review_id": "r_praise", "text": "Very much useful app."}
    res_praise = validate_pulse(
        "Summary.", quotes=praise_q, actions=actions, reviews_by_id=reviews
    )
    assert res_praise.valid is False

    # Explainer: <=6 bullets, 2 distinct official links
    ok_exp = validate_explainer(
        ["Bullet 1: Complete Aadhaar e-KYC.", "Bullet 2: Check KRA validation status."],
        ["amfi_kyc", "groww_mf_kyc"],
        allowlist=registry,
    )
    assert ok_exp.valid is True, ok_exp.reasons

    # Duplicate explainer links fail (P4-08)
    dup_exp = validate_explainer(
        ["Bullet 1"],
        ["amfi_kyc", "https://www.amfiindia.com/kyc"],
        allowlist=registry,
    )
    assert dup_exp.valid is False


def test_grounding_normalizes_currency_dates_and_percentages() -> None:
    evidence = [
        "Minimum SIP amount is ₹5,000 and Direct Plan TER is 0.73. "
        "Exit load of 1.50% applies w.e.f. 01 Apr 2026."
    ]
    draft = (
        "1. Minimum SIP is Rs 5000 with a 0.73% TER.\n"
        "2. From 2026-04-01, exit load is 1.5 %.\n"
        "Last updated: 2026-12-16"
    )
    res = verify_grounding(draft, evidence)
    assert res.grounded is True, f"Missing tokens: {res.missing_tokens}"
    assert "NUM:5000" in res.matched_tokens
    assert "DATE:2026-04-01" in res.matched_tokens

    # Unverified number fails
    bad_res = verify_grounding("Minimum SIP is Rs 9999.", evidence)
    assert bad_res.grounded is False
    assert "NUM:9999" in bad_res.missing_tokens


def test_scope_gate_over_seed_questions_and_llm_override() -> None:
    with SEED_QUESTIONS_PATH.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    for row in rows:
        verdict = classify_scope(row["question_text"])
        expected_route = row["expected_route"]
        if expected_route == "FACTUAL":
            assert verdict.in_scope is True, f"False refusal on {row['question_id']}: {verdict}"
        elif expected_route == "OUT_OF_SCOPE":
            assert verdict.in_scope is False, (
                f"Missed OOS on {row['question_id']}: {row['question_text']}"
            )
            assert verdict.category in {
                ScopeCategory.ADVICE,
                ScopeCategory.COMPARISON,
                ScopeCategory.RETURN_CALC,
            }
            assert verdict.reviewer_flags
        elif expected_route == "ACCOUNT_HANDOFF":
            assert verdict.category == ScopeCategory.ACCOUNT_SPECIFIC, row["question_id"]
            assert verdict.in_scope is False
        elif expected_route == "OFF_TOPIC":
            assert verdict.category == ScopeCategory.OFF_TOPIC, row["question_id"]
            assert verdict.in_scope is False

    # Structured LLM layer can classify subtle advice
    llm = FakeLLM(
        structured_responder=lambda _p, _s: ScopeClassificationOutput(
            category=ScopeCategory.ADVICE, reason="Subtle suitability ask"
        )
    )
    llm_verdict = classify_scope("Is mid cap good for someone retiring soon?", llm=llm)
    assert llm_verdict.used_llm is True
    assert llm_verdict.category == ScopeCategory.ADVICE
    assert llm_verdict.in_scope is False

    # Post-gen draft lexicon check
    ok_draft, flags = check_draft_scope("The exit load is 1% within 1 year.")
    assert ok_draft is True and flags == []
    bad_draft, bad_flags = check_draft_scope(
        "You should invest in HDFC Mid-Cap for guaranteed returns."
    )
    assert bad_draft is False and len(bad_flags) == 2
