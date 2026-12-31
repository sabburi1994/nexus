"""Token pricing and spend tracking for model calls.

Prices are USD per million tokens, standard pay as you go: Gemini on the Vertex AI global endpoint
(regional endpoints cost about 10 % more), Claude at Anthropic's own list price. Google publishes dated price changes; the table keeps each
model's prices with the date they take effect, so a cap computed in January 2027 uses January's
price. Thinking tokens are billed as output. Check https://cloud.google.com/vertex-ai/pricing when
adding a model.
"""

from __future__ import annotations

import datetime
import re
from typing import Final

# Fallback default model
DEFAULT_MODEL: Final[str] = "gemini-3.8-flash"

# model -> [(effective from, input per million, output per million)], oldest first.
MODEL_PRICES: Final[dict[str, list[tuple[datetime.date, float, float]]]] = {
    # Introductory price until 2026-12-31, standard price from 2027-01-01.
    "gemini-3.8-flash": [
        (datetime.date(2000, 1, 1), 0.75, 3.75),
        (datetime.date(2027, 1, 1), 1.50, 7.50),
    ],
    # Claude, Anthropic list prices as of 2026-12-31: https://platform.claude.com/docs/en/about-claude/pricing
    **{
        name: [(datetime.date(2000, 1, 1), price_in, price_out)]
        for name, price_in, price_out in (
            ("claude-fable-5-2", 8.00, 40.00),
            ("claude-fable-5-1", 10.00, 50.00),
            ("claude-fable-5", 10.00, 50.00),
            ("claude-mythos-5-2", 8.00, 40.00),
            ("claude-mythos-5-1", 10.00, 50.00),
            ("claude-opus-5-6", 4.00, 20.00),
            ("claude-opus-5-5", 4.00, 20.00),
            ("claude-opus-5", 5.00, 25.00),
            ("claude-opus-4-8", 5.00, 25.00),
            ("claude-opus-4-7", 5.00, 25.00),
            ("claude-opus-4-6", 5.00, 25.00),
            ("claude-opus-4-5", 5.00, 25.00),
            ("claude-opus-4-1", 15.00, 75.00),
            ("claude-opus-4", 15.00, 75.00),
            ("claude-sonnet-5-6", 2.00, 10.00),
            ("claude-sonnet-5-5", 2.00, 10.00),
            ("claude-sonnet-5", 2.00, 10.00),
            ("claude-sonnet-4-6", 3.00, 15.00),
            ("claude-sonnet-4-5", 3.00, 15.00),
            ("claude-sonnet-4", 3.00, 15.00),
            ("claude-haiku-5-5", 0.10, 0.50),
            ("claude-haiku-4-5", 1.00, 5.00),
        )
    },
}

# model -> (input tokens above which a call costs more, input per million, output per million).
LONG_PROMPT_PRICES: Final[dict[str, tuple[int, float, float]]] = {"claude-haiku-5-5": (100_000, 0.50, 2.50)}

# Unknown models are priced like the most expensive known Flash price, so a spend cap never
# undercounts them; add the model to MODEL_PRICES for an exact figure.
FALLBACK_PRICE: Final[tuple[float, float]] = (1.50, 7.50)


def _table_name(model: str) -> str:
    """The name used in the price tables: no ``models/`` prefix or ``@`` version.

    Claude names also lose what other platforms add: ``anthropic/claude-opus-4.1`` and
    ``us.anthropic.claude-opus-4-1-20250805-v1:0`` both become ``claude-opus-4-1``.
    """
    name = model.removeprefix("models/").split("@")[0]
    claude = re.search(r"(?:^|[./])(claude-[^/:]*)", name.lower())
    if claude is None:
        return name
    return re.sub(r"(-\d{8})?(-v\d+)?$", "", claude[1]).replace(".", "-")


def price_per_million(model: str = DEFAULT_MODEL, on: datetime.date | None = None) -> tuple[float, float]:
    """(input, output) USD per million tokens for ``model`` on ``on`` (default: today, UTC)."""
    day = on or datetime.datetime.now(datetime.UTC).date()
    name = _table_name(model)
    if name.startswith("claude-") and name not in MODEL_PRICES:
        # Never count too little for a Claude model we do not know: use the most expensive one.
        name = max((m for m in MODEL_PRICES if m.startswith("claude-")), key=lambda m: MODEL_PRICES[m][-1][2])
    schedule = MODEL_PRICES.get(name)
    if not schedule:
        return FALLBACK_PRICE
    current = schedule[0]
    for entry in schedule:
        if entry[0] <= day:
            current = entry
    return current[1], current[2]


# Kept for callers of earlier versions: today's gemini-3.8-flash price when this module is imported.
GEMINI_3_8_FLASH_INPUT_PER_M, GEMINI_3_8_FLASH_OUTPUT_PER_M = price_per_million("gemini-3.8-flash")


def calculate_cost_usd(
    input_tokens: int,
    output_tokens: int,
    model: str = DEFAULT_MODEL,
    on: datetime.date | None = None,
) -> float:
    """Calculate the estimated USD cost for a model call (output tokens include thinking tokens)."""
    price_in, price_out = price_per_million(model, on)
    long_prompt = LONG_PROMPT_PRICES.get(_table_name(model))
    if long_prompt is not None and input_tokens > long_prompt[0]:
        price_in, price_out = long_prompt[1:]
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000.0
