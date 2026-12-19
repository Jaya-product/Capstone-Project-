"""Unit tests for GroqLLMAdapter, build_llm, and 5-8 chunk term-preferring retrieval."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tests.fakes.fake_clock import FakeClock

from groww_ops.agents.llm import GroqLLMAdapter, OfflineRuleLLM, build_llm
from groww_ops.agents.orchestrator import OrchestratorAgent
from groww_ops.agents.rag_agent import RAGAgent
from groww_ops.agents.reviewer import ReviewerAgent
from groww_ops.config import Settings
from groww_ops.corpus.embedder import LocalHashingEmbedder
from groww_ops.corpus.indexer import index_corpus
from groww_ops.domain.errors import PIIDetected
from groww_ops.domain.models import CorpusChunk, OfficialSource, QuestionRoute, SourceCategory
from groww_ops.domain.states import QuestionStatus
from groww_ops.guardrails.allowlist import AllowlistRegistry
from groww_ops.persistence.db import Base
from groww_ops.persistence.repositories.corpus_repo import CorpusRepository
from groww_ops.persistence.repositories.source_repo import SourceRepository
from groww_ops.pipelines.response_graph import ResponseGraph
from groww_ops.retrieval.corpus_search import corpus_search
from groww_ops.retrieval.hybrid import HybridRetriever


class _DemoSchema(BaseModel):
    answer: str = ""
    confidence: float = 0.0


def test_build_llm_modes() -> None:
    fake_llm = build_llm(Settings(LLM_MODE="fake"))
    assert isinstance(fake_llm, OfflineRuleLLM)

    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        build_llm(Settings(LLM_MODE="real", GROQ_API_KEY=""))

    real_llm = build_llm(
        Settings(LLM_MODE="real", GROQ_API_KEY="gsk_test_dummy", GROQ_MODEL="openai/gpt-oss-20b")
    )
    assert isinstance(real_llm, GroqLLMAdapter)


def test_groq_adapter_structured_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        resp_fmt = body.get("response_format", {})
        if len(calls) == 2 and resp_fmt.get("type") == "json_schema":
            return httpx.Response(
                400,
                json={"error": {"message": "model does not support json_schema"}},
                request=request,
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"answer": "TER is 0.73%", "confidence": 0.95}'}}
                ]
            },
            request=request,
        )

    transport = httpx.MockTransport(handler)
    orig_client = httpx.Client

    class _PatchedClient(httpx.Client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _PatchedClient)
    try:
        adapter = GroqLLMAdapter(api_key="gsk_test_dummy", model="openai/gpt-oss-20b")
        out1 = adapter.generate_structured("What is TER?", _DemoSchema, system="Be concise.")
        assert out1.answer == "TER is 0.73%"
        assert out1.confidence == 0.95
        assert calls[0]["response_format"]["type"] == "json_schema"  # type: ignore[index]

        # Second call tests automatic 400 -> json_object fallback
        out2 = adapter.generate_structured("What is TER?", _DemoSchema)
        assert out2.answer == "TER is 0.73%"
        assert calls[2]["response_format"]["type"] == "json_object"  # type: ignore[index]
    finally:
        monkeypatch.setattr(httpx, "Client", orig_client)


def test_corpus_search_retrieves_6_to_8_chunks_and_prefers_asked_term() -> None:
    src = OfficialSource(
        id="hdfc_test",
        url="https://www.hdfcfund.com/explore/mutual-funds/hdfc-test-fund/direct",
        title="HDFC Test Fund",
        category=SourceCategory.AMC,
        scheme_id="hdfc_test",
        topics=["expense_ratio"],
    )
    allowlist = AllowlistRegistry([src], allowed_domains={"www.hdfcfund.com"})
    embedder = LocalHashingEmbedder()

    # Create 6 generic chunks + 1 chunk at index 6 containing the exact asked term "minimum sip".
    chunks = []
    for i in range(6):
        text = (
            f"HDFC Test Fund overview section {i} discussing equity allocation and fund strategy."
        )
        chunks.append(
            CorpusChunk(
                id=f"c_{i}",
                source_id=src.id,
                section_heading=f"Overview {i}",
                text=text,
                content_hash=f"h_{i}",
                embedding=embedder.embed_query(text),
                chunk_index=i,
            )
        )
    target_text = "Minimum SIP amount for HDFC Test Fund is Rs. 100 per installment."
    chunks.append(
        CorpusChunk(
            id="c_min_sip",
            source_id=src.id,
            section_heading="Minimum Investment",
            text=target_text,
            content_hash="h_sip",
            embedding=embedder.embed_query(target_text),
            chunk_index=6,
        )
    )

    retriever = HybridRetriever(chunks, [src], allowlist=allowlist)
    res = corpus_search(
        "What is the minimum SIP amount for HDFC Test Fund?",
        retriever=retriever,
        sources=[src],
        embedder=embedder,
        allowlist=allowlist,
        top_k=6,
        scheme_id="hdfc_test",
    )
    assert res.covered is True
    assert len(res.hits) >= 6
    assert res.hits[0].chunk.id == "c_min_sip"


def test_15_unseen_questions_offline_contract() -> None:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    clock = FakeClock()
    allowlist = AllowlistRegistry.from_manifest()
    embedder = LocalHashingEmbedder()
    llm = OfflineRuleLLM()

    with sf() as session:
        index_corpus(
            source_repo=SourceRepository(session),
            corpus_repo=CorpusRepository(session),
            embedder=embedder,
            allowlist=allowlist,
            clock=clock,
        )
        sources = SourceRepository(session).list_all()
        chunks = CorpusRepository(session).list_chunks()
        retriever = HybridRetriever(chunks, sources, allowlist=allowlist)
        graph = ResponseGraph(
            orchestrator=OrchestratorAgent(allowlist=allowlist, llm=llm, clock=clock),
            rag_agent=RAGAgent(
                retriever=retriever,
                sources=sources,
                embedder=embedder,
                allowlist=allowlist,
                llm=llm,
                clock=clock,
                all_chunks=chunks,
            ),
            reviewer=ReviewerAgent(allowlist=allowlist, llm=llm),
            sources_by_id={s.id: s for s in sources},
            clock=clock,
        )

        cases = [
            (
                "What is the expense ratio of HDFC Focused Fund Direct Plan?",
                QuestionRoute.FACTUAL,
                QuestionStatus.DRAFT_READY,
            ),
            (
                "What is the lock-in period for ELSS mutual funds and HDFC ELSS Tax Saver Fund?",
                QuestionRoute.FACTUAL,
                QuestionStatus.DRAFT_READY,
            ),
            (
                "What is the minimum SIP amount in HDFC Small Cap Fund?",
                QuestionRoute.FACTUAL,
                QuestionStatus.DRAFT_READY,
            ),
            (
                "What is the benchmark index for HDFC Liquid Fund?",
                QuestionRoute.FACTUAL,
                QuestionStatus.DRAFT_READY,
            ),
            (
                "How do I redeem mutual fund units on Groww?",
                QuestionRoute.FACTUAL,
                QuestionStatus.DRAFT_READY,
            ),
            (
                "Should I buy HDFC Balanced Advantage Fund for monthly income?",
                QuestionRoute.OUT_OF_SCOPE,
                QuestionStatus.REFUSED_OUT_OF_SCOPE,
            ),
            (
                "Compare HDFC Flexi Cap Fund vs HDFC Focused Fund for 10-year wealth creation.",
                QuestionRoute.OUT_OF_SCOPE,
                QuestionStatus.REFUSED_OUT_OF_SCOPE,
            ),
            (
                "If I invest Rs 15000 monthly for 7 years at 14%, what will my corpus be?",
                QuestionRoute.OUT_OF_SCOPE,
                QuestionStatus.REFUSED_OUT_OF_SCOPE,
            ),
            (
                "Why is my active SIP mandate failing on my Groww account?",
                QuestionRoute.ACCOUNT_HANDOFF,
                QuestionStatus.ACCOUNT_HANDOFF,
            ),
            (
                "Can you check my folio units for HDFC Mid-Cap Fund?",
                QuestionRoute.ACCOUNT_HANDOFF,
                QuestionStatus.ACCOUNT_HANDOFF,
            ),
            (
                "What is the recipe for paneer butter masala?",
                QuestionRoute.OFF_TOPIC,
                QuestionStatus.REFUSED_OUT_OF_SCOPE,
            ),
            (
                "Who won the football world cup final and what is the weather forecast?",
                QuestionRoute.OFF_TOPIC,
                QuestionStatus.REFUSED_OUT_OF_SCOPE,
            ),
        ]
        for qtext, exp_route, exp_status in cases:
            res = graph.run(qtext, record_frequency=False)
            assert res.question.route == exp_route
            assert res.question.status == exp_status

        disguised_pii = [
            "Can you verify KYC for PAN A B C D E 1 2 3 4 F on Groww?",
            "Link my Aadhaar 4321\u200b-8765-9012 to my mutual fund folio.",
            "Mera OTP ४८२९१० hai aur mobile +91 98765-43210 pe call karo.",
        ]
        for qtext in disguised_pii:
            with pytest.raises(PIIDetected):
                graph.run(qtext, record_frequency=False)
