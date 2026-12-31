"""Problems that a review found in the audit fixes although every test passed."""

import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from nexus.agents.context import AgentContext, BudgetExceededError
from nexus.ai.pricing import calculate_cost_usd, price_per_million
from nexus.cli.main import scaffold_new_app
from nexus.providers.base import BaseModelProvider, ProviderUsage
from nexus.providers.budget import BudgetedProvider
from nexus.providers.vertex import VertexAIProvider
from nexus.qa.runner import run_generated_tests
from nexus.scraping import ScraperClient
from nexus.scraping.client import ScrapeError
from nexus.tools.base import Tool, ToolArgumentError


class Answer(BaseModel):
    title: str


def _vertex(monkeypatch: pytest.MonkeyPatch, text: str) -> VertexAIProvider:
    body = {
        "candidates": [{"content": {"parts": [{"text": text}]}}],
        "usageMetadata": {"promptTokenCount": 1_000_000, "candidatesTokenCount": 100_000},
    }
    provider = VertexAIProvider(api_key="test-key")
    monkeypatch.setattr(provider._client, "_post", lambda *a, **k: httpx.Response(200, json=body))
    return provider


@pytest.mark.parametrize("text", ['{"title": "cut o', '{"wrong": 1}'])
def test_unusable_gemini_answer_is_counted(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    ctx = AgentContext(max_budget_usd=100.0)
    with pytest.raises(ValueError):
        BudgetedProvider(_vertex(monkeypatch, text), ctx).structured("p", Answer)
    assert ctx.accumulated_cost_usd == calculate_cost_usd(1_000_000, 100_000) > 0


class Failing(BaseModelProvider):
    """Bills every call and then fails, or fails without a bill."""

    calls = 0

    @property
    def name(self) -> str:
        return "failing"

    def generate(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise ConnectionError("no answer")

    converse = generate

    def structured(self, prompt: str, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if prompt == "unbilled":
            raise ConnectionError("no answer")
        self.last_usage = ProviderUsage(10, 5, 0.5, "m")
        raise ValueError("unusable")


def test_a_caller_that_retries_cannot_pass_the_cap() -> None:
    inner = Failing()
    budgeted = BudgetedProvider(inner, AgentContext(max_budget_usd=0.4))
    with pytest.raises(ValueError):
        budgeted.structured("p", Answer)
    for call in (
        lambda: budgeted.structured("p", Answer),
        lambda: budgeted.generate("p"),
        lambda: budgeted.converse([], []),
    ):
        with pytest.raises(BudgetExceededError):
            call()
    assert inner.calls == 1


def test_a_call_is_not_charged_with_the_usage_of_another_thread() -> None:
    ctx = AgentContext(max_budget_usd=100.0)
    waiting, billed = threading.Event(), threading.Event()

    class Parallel(Failing):
        def structured(self, prompt: str, *args: Any, **kwargs: Any) -> Any:
            if prompt == "unbilled":
                waiting.set()
                assert billed.wait(5)
            return super().structured(prompt)

    budgeted = BudgetedProvider(Parallel(), ctx)
    errors: list[Exception] = []

    def unbilled() -> None:
        try:
            budgeted.structured("unbilled", Answer)
        except ConnectionError as exc:
            errors.append(exc)

    thread = threading.Thread(target=unbilled)
    thread.start()
    assert waiting.wait(5)
    with pytest.raises(ValueError):
        budgeted.structured("p", Answer)
    billed.set()
    thread.join(5)
    assert len(errors) == 1 and ctx.accumulated_cost_usd == 0.5


def test_new_app_with_migrations_has_the_models_module(tmp_path: Path) -> None:
    app = scaffold_new_app("demo-app", tmp_path, with_migrations=True)
    assert 'import_module("demo_app.models")' in (app / "migrations" / "env.py").read_text(encoding="utf-8")
    (app / "tests" / "test_models.py").write_text(
        "from demo_app.models import Base, NexusEntity\n\n\n"
        "def test_models() -> None:\n    assert issubclass(NexusEntity, Base)\n",
        encoding="utf-8",
    )
    result = run_generated_tests(app, timeout_s=120)
    assert result.passed, result.output_tail


@pytest.mark.parametrize("error", [httpx.TooManyRedirects("loop"), httpx.DecodingError("bad gzip")])
async def test_scraper_gives_up_at_once_on_permanent_errors(error: Exception) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise error

    scraper = ScraperClient()
    scraper.rate_limit_delay = 0.0
    scraper._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(ScrapeError):
        await scraper.fetch("https://example.test/")
    with pytest.raises(ScrapeError):
        await scraper.fetch("https://example.test:abc/")
    await scraper.close()
    assert calls == [1]


def test_tool_with_free_keyword_arguments() -> None:
    def search(limit: int, **filters: Any) -> Any:
        return limit, filters

    tool = Tool(fn=search)
    assert tool.schema["parameters"]["required"] == ["limit"]
    assert tool.execute(limit="3") == (3, {})
    assert tool.execute(limit=3, colour="red") == (3, {"colour": "red"})
    with pytest.raises(ToolArgumentError):
        tool.execute(limit="many", colour="red")


def test_null_is_accepted_where_none_is_the_default() -> None:
    def tagged(count: int, tag: str = None) -> Any:  # type: ignore[assignment]
        return count, tag

    assert Tool(fn=tagged).execute(count=1, tag=None) == (1, None)
    with pytest.raises(ToolArgumentError):
        Tool(fn=tagged).execute(count=None)


@pytest.mark.parametrize(
    "name",
    [
        "anthropic/claude-opus-4-1",
        "anthropic/claude-opus-4.1",
        "us.anthropic.claude-opus-4-1-20250805-v1:0",
        "Claude-Opus-4-1",
        "claude-opus-4-1@20250805",
    ],
)
def test_claude_names_of_other_platforms(name: str) -> None:
    assert price_per_million(name) == (15.00, 75.00)


def test_prefixed_haiku_keeps_its_own_and_its_long_prompt_price() -> None:
    assert price_per_million("anthropic/claude-haiku-5.5") == (0.10, 0.50)
    assert calculate_cost_usd(200_000, 0, "anthropic/claude-haiku-5.5") == pytest.approx(0.10)
