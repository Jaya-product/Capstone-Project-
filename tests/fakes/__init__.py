"""Deterministic test fakes implementing domain ports."""

from tests.fakes.dry_run_mcp import DryRunMCP
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_embedder import FakeEmbedder
from tests.fakes.fake_llm import FakeLLM

from groww_ops.domain.ports import ClockPort, EmbedderPort, LLMPort, MCPPort

__all__ = [
    "ClockPort",
    "DryRunMCP",
    "EmbedderPort",
    "FakeClock",
    "FakeEmbedder",
    "FakeLLM",
    "LLMPort",
    "MCPPort",
]
