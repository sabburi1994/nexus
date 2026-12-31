from __future__ import annotations

import logging
from typing import Any

import pytest
from pydantic import BaseModel

from nexus.agents.context import AgentContext, BudgetExceededError
from nexus.providers.base import BaseModelProvider, ModelResponse, ProviderUsage
from nexus.providers.budget import BudgetedProvider


class Out(BaseModel):
    x: int


class Context(AgentContext):
    def __init__(self, cap: Any = 100.0) -> None:
        super().__init__(max_budget_usd=cap)
        self.records: list[tuple[Any, ...]] = []

    def record_usage(self, input_tokens: Any, output_tokens: Any, cost_usd: Any) -> None:
        self.records.append((input_tokens, output_tokens, cost_usd))
        super().record_usage(input_tokens, output_tokens, cost_usd)


class Inner(BaseModelProvider):
    """Plays a list of (usage or None, error or None)."""

    def __init__(self, *steps: Any) -> None:
        self.steps = list(steps)

    @property
    def name(self) -> Any:
        return "inner"

    def structured(self, prompt: Any, response_model: Any, system_instruction: Any = None, model: Any = None) -> Any:
        usage, error = self.steps.pop(0)
        if usage is not None:
            self.last_usage = usage
        if error is not None:
            raise error
        return response_model(x=1)

    def generate(self, *a: Any, **k: Any) -> Any:
        return ModelResponse("t", 1, 2, 0.5, "m")

    converse = generate


USAGE = ProviderUsage(1000, 50, 0.25, "m")


def _fail(budgeted: Any, error: Any) -> None:
    with pytest.raises(type(error)) as caught:
        budgeted.structured("p", Out)
    assert caught.value is error


def _warnings(caplog: pytest.LogCaptureFixture) -> Any:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_failed_call_with_usage_is_recorded_once() -> None:
    error, ctx = ValueError("cannot parse"), Context()
    budgeted = BudgetedProvider(Inner((USAGE, error)), ctx)
    _fail(budgeted, error)
    assert ctx.records == [(1000, 50, 0.25)] and ctx.accumulated_cost_usd == 0.25
    assert budgeted.last_usage == USAGE


def test_original_error_wins_even_when_the_cap_is_crossed() -> None:
    error, ctx = ValueError("cannot parse"), Context(cap=0.1)
    _fail(BudgetedProvider(Inner((USAGE, error)), ctx), error)
    assert ctx.records == [(1000, 50, 0.25)]


def test_failed_call_without_usage_records_and_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    error, ctx = ConnectionError("no route"), Context()
    budgeted = BudgetedProvider(Inner((None, error), (None, None), (None, None)), ctx)
    with caplog.at_level(logging.DEBUG):
        _fail(budgeted, error)
        assert ctx.records == [] and _warnings(caplog) == []
        budgeted.structured("p", Out)
        budgeted.structured("p", Out)
    assert len(_warnings(caplog)) == 1 and ctx.records == []


def test_usage_of_an_earlier_call_is_not_counted_again() -> None:
    error, ctx = ConnectionError("no route"), Context()
    budgeted = BudgetedProvider(Inner((USAGE, None), (None, error)), ctx)
    assert budgeted.structured("p", Out) == Out(x=1)
    _fail(budgeted, error)
    assert ctx.records == [(1000, 50, 0.25)]


def test_successful_call_over_the_cap_is_recorded_once() -> None:
    ctx = Context(cap=0.1)
    budgeted = BudgetedProvider(Inner((USAGE, None)), ctx)
    with pytest.raises(BudgetExceededError):
        budgeted.structured("p", Out)
    assert ctx.records == [(1000, 50, 0.25)] and budgeted.last_usage == USAGE


def test_generate_and_converse_are_unchanged() -> None:
    ctx = Context()
    budgeted = BudgetedProvider(Inner(), ctx)
    assert budgeted.generate("p").text == "t" and budgeted.converse([], []).text == "t"
    assert ctx.records == [(1, 2, 0.5)] * 2
