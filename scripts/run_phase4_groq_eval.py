"""Run the Phase 4 Weekly Loop on a single week (W01-W12) with real GroqLLM."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from groww_ops.agents.llm import build_llm
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.persistence.db import Base
from groww_ops.services.weekly_service import WeeklyService


class _CountingLLM:
    """Wraps LLMPort to count live API calls and pace RPM smoothly."""

    def __init__(self, inner, *, min_gap_s: float = 2.0) -> None:
        self._inner = inner
        self._min_gap_s = min_gap_s
        self._last_call = 0.0
        self.call_count = 0

    def _pace(self) -> None:
        if self._min_gap_s > 0 and self._last_call > 0:
            elapsed = time.monotonic() - self._last_call
            if elapsed < self._min_gap_s:
                time.sleep(self._min_gap_s - elapsed)
        self._last_call = time.monotonic()
        self.call_count += 1

    def generate(self, prompt: str, *, system: str | None = None, temperature: float = 0.0) -> str:
        self._pace()
        return self._inner.generate(prompt, system=system, temperature=temperature)

    def generate_structured(
        self,
        prompt: str,
        schema,
        *,
        system: str | None = None,
        temperature: float = 0.0,
    ):
        self._pace()
        return self._inner.generate_structured(
            prompt, schema, system=system, temperature=temperature
        )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the Phase 4 Weekly Loop on one week (W01-W12) with LLM_MODE=real."
    )
    parser.add_argument(
        "--week",
        default="W12",
        help="Single week label to run (W01-W12). Default: W12.",
    )
    parser.add_argument("--seed", type=int, default=42, help="Clustering seed (default: 42).")
    parser.add_argument(
        "--min-gap",
        type=float,
        default=2.0,
        help="Minimum seconds between Groq API calls (default: 2.0).",
    )
    parser.add_argument("--out", type=Path, default=None, help="Optional output JSON path.")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    settings = Settings(LLM_MODE="real")
    base_llm = build_llm(settings)
    llm = _CountingLLM(base_llm, min_gap_s=args.min_gap)
    print(
        f"Running Phase 4 single-week eval week={args.week} "
        f"(LLM_MODE=real, model={settings.GROQ_MODEL})",
        file=sys.stderr,
        flush=True,
    )

    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    allowlist = AllowlistRegistry.from_manifest()
    embedder = LocalHashingEmbedder()

    with sf() as session:
        service = WeeklyService(
            session,
            llm=llm,
            embedder=embedder,
            allowlist=allowlist,
            settings=settings,
        )
        bundle = service.run_week_sync(args.week, seed=args.seed)

        quote_traces = []
        if bundle.pulse is not None:
            for q in bundle.pulse.quotes:
                tr = service.get_review_trace(q["review_id"])
                quote_traces.append(
                    {
                        "review_id": q["review_id"],
                        "quote_text": q["text"],
                        "rating": tr.rating,
                        "review_date": tr.review_date,
                        "quote_eligible": tr.quote_eligible,
                        "full_sanitized_review": tr.sanitized_text,
                    }
                )

        report = {
            "model": settings.GROQ_MODEL,
            "api_calls": llm.call_count,
            "week_label": bundle.run.week_label,
            "run_id": bundle.run.id,
            "status": bundle.run.status.value,
            "batch_stats": bundle.batch_stats.model_dump() if bundle.batch_stats else None,
            "themes": [
                {
                    "rank": t.rank,
                    "theme_name": t.theme_name,
                    "review_count": t.review_count,
                    "confusion_summary": t.confusion_summary,
                }
                for t in bundle.themes
            ],
            "pulse": (
                {
                    "id": bundle.pulse.id,
                    "word_count": bundle.pulse.word_count,
                    "markdown": bundle.pulse.markdown,
                    "quotes": quote_traces,
                    "actions": bundle.pulse.actions,
                }
                if bundle.pulse
                else None
            ),
            "explainer": (
                {
                    "id": bundle.explainer.id,
                    "topic": bundle.explainer.topic,
                    "status": bundle.explainer.status.value,
                    "bullets": bundle.explainer.bullets,
                    "source_ids": bundle.explainer.source_ids,
                    "source_urls": bundle.explainer_source_urls,
                }
                if bundle.explainer
                else None
            ),
        }

    serialized = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(serialized, encoding="utf-8")
    print(serialized)


if __name__ == "__main__":
    main()
