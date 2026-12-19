"""Idempotent deploy bootstrap: indexes official corpus and optionally seeds demo data."""

from __future__ import annotations

import argparse
import sys

from groww_ops.agents.llm import OfflineRuleLLM, build_llm
from groww_ops.config import Settings, get_settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.persistence.db import create_db_engine, get_session_factory
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.question_repo import QuestionRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.persistence.repositories.weekly_repo import WeeklyRepository
from groww_ops.services.queue_service import QueueService
from groww_ops.services.sources_service import SourcesService
from groww_ops.services.weekly_service import WeeklyService

DEMO_QUESTIONS: tuple[str, ...] = (
    "What is the exit load for HDFC Mid-Cap Opportunities Fund Direct Growth?",
    "What is the expense ratio of HDFC Top 100 Fund Direct Plan Growth?",
    "Should I invest Rs. 50,000 in HDFC Mid-Cap Opportunities Fund or Flexi Cap Fund?",
)


def _select_bootstrap_llm(settings: Settings):
    """Use configured real LLM when key is present; fall back to offline LLM for safe seeding."""
    if settings.LLM_MODE == "real" and settings.GROQ_API_KEY.strip():
        return build_llm(settings)
    return OfflineRuleLLM()


def bootstrap_deploy(
    *,
    settings: Settings | None = None,
    seed_demo: bool | None = None,
) -> dict[str, int | bool]:
    """Ensure corpus is indexed and optionally seed initial demo data idempotently."""
    resolved = settings or get_settings()
    should_seed = resolved.SEED_DEMO_DATA if seed_demo is None else seed_demo

    engine = create_db_engine(resolved.DATABASE_URL)
    session_factory = get_session_factory(engine)
    embedder = LocalHashingEmbedder()

    with session_factory() as session:
        sources_service = SourcesService(
            SourceRepository(session),
            CorpusRepository(session),
            embedder=embedder,
        )
        sources_count, chunks_count = sources_service.ensure_indexed()
        session.commit()

    seeded_questions = 0
    seeded_weeks = 0

    if should_seed:
        # Use OfflineRuleLLM for deterministic, zero-cost, offline-safe initial seeding.
        seed_settings = resolved.model_copy(update={"LLM_MODE": "fake"})
        seed_llm = OfflineRuleLLM()

        with session_factory() as session:
            existing_questions = QuestionRepository(session).list_all()
            if not existing_questions:
                queue_service = QueueService(
                    session,
                    llm=seed_llm,
                    embedder=embedder,
                    settings=seed_settings,
                )
                for q_text in DEMO_QUESTIONS:
                    queue_service.ingest_question(q_text)
                    seeded_questions += 1
                session.commit()

        with session_factory() as session:
            existing_runs = WeeklyRepository(session).list_runs()
            if not existing_runs:
                weekly_service = WeeklyService(
                    session,
                    llm=seed_llm,
                    embedder=embedder,
                    settings=seed_settings,
                )
                for week_label in ("W11", "W12"):
                    pending_run = weekly_service.create_pending_run(week_label=week_label)
                    weekly_service.execute_run(pending_run.id, seed=42)
                    seeded_weeks += 1
                session.commit()

    return {
        "sources_indexed": sources_count,
        "chunks_indexed": chunks_count,
        "seed_demo_enabled": should_seed,
        "seeded_questions": seeded_questions,
        "seeded_weeks": seeded_weeks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run idempotent corpus indexing and optional demo seeding on deploy.",
    )
    parser.add_argument(
        "--seed-demo",
        action="store_true",
        help="Force seeding demo questions and weekly runs (W11, W12) if DB is empty.",
    )
    args = parser.parse_args(argv)
    seed_flag = True if args.seed_demo else None
    result = bootstrap_deploy(seed_demo=seed_flag)
    print(
        "bootstrap_deploy_complete "
        f"sources={result['sources_indexed']} "
        f"chunks={result['chunks_indexed']} "
        f"seed_enabled={result['seed_demo_enabled']} "
        f"seeded_questions={result['seeded_questions']} "
        f"seeded_weeks={result['seeded_weeks']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
