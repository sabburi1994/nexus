from __future__ import annotations

import datetime
from typing import Any

import pytest

from nexus.ai.pricing import FALLBACK_PRICE, MODEL_PRICES, calculate_cost_usd, price_per_million

OPUS, SONNET, HAIKU = (5.0, 25.0), (3.0, 15.0), (1.0, 5.0)
DAYS = [
    None,
    datetime.date(1999, 5, 1),
    datetime.date(2026, 12, 31),
    datetime.date(2027, 1, 1),
    datetime.date(2040, 1, 1),
]


@pytest.mark.parametrize("day", DAYS)
@pytest.mark.parametrize(
    ("model", "price"),
    [
        ("claude-opus-4-5", OPUS),
        ("claude-sonnet-4-5", SONNET),
        ("claude-haiku-4-5", HAIKU),
        ("claude-opus-4-5-20251101", OPUS),
        ("claude-sonnet-4-5-20250929", SONNET),
        ("claude-haiku-4-5-20251001", HAIKU),
    ],
)
def test_claude_prices(model: Any, price: Any, day: Any) -> None:
    assert price_per_million(model, day) == price


@pytest.mark.parametrize(
    "model",
    ["claude-next-9", "claude-3-haiku-20240307", "claude-haiku-4-5-latest", "claude-haiku-4", "claude-sonnet-4-50"],
)
def test_other_claude_names_get_the_highest_claude_price(model: Any) -> None:
    assert price_per_million(model) == max(p[-1][1:] for m, p in MODEL_PRICES.items() if m.startswith("claude-"))


def test_newer_claude_models_have_their_own_price() -> None:
    assert price_per_million("claude-opus-5-6") == (4.0, 20.0)
    assert price_per_million("claude-fable-5-1") == (10.0, 50.0)
    assert price_per_million("claude-opus-4-1@20250805") == (15.0, 75.0)


def test_long_haiku_prompts_cost_more() -> None:
    assert calculate_cost_usd(100_000, 1_000_000, model="claude-haiku-5-5") == pytest.approx(0.51)
    assert calculate_cost_usd(100_001, 1_000_000, model="claude-haiku-5-5") == pytest.approx(2.55, abs=1e-4)


def test_cost_uses_the_claude_price() -> None:
    assert calculate_cost_usd(1_000_000, 2_000_000, model="claude-sonnet-4-5-20250929") == pytest.approx(33.0)


def test_other_models_are_priced_as_before() -> None:
    before, after = datetime.date(2026, 12, 31), datetime.date(2027, 1, 1)
    for name in ("gemini-3.8-flash", "models/gemini-3.8-flash@001"):
        assert price_per_million(name, before) == (0.75, 3.75) and price_per_million(name, after) == (1.50, 7.50)
    for name in ("gpt-4o-mini", "some-future-model", "claudette", "my-claude-opus-4-5", "gemini-3.8-flash-20260101"):
        assert price_per_million(name, before) == (1.50, 7.50) and price_per_million(name, after) == (1.50, 7.50)
    assert FALLBACK_PRICE == (1.50, 7.50)
    assert MODEL_PRICES["gemini-3.8-flash"] == [
        (datetime.date(2000, 1, 1), 0.75, 3.75),
        (datetime.date(2027, 1, 1), 1.50, 7.50),
    ]
