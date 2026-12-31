"""The Claude provider sends each model only what that model accepts."""

import json
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from nexus.providers.anthropic import AnthropicProvider


class Answer(BaseModel):
    title: str


OLDER = [
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
    "claude-opus-4-6",
    "claude-opus-4-1-20250805",
    "claude-opus-4-20250514",
]
NEWER = [None, "claude-opus-4-7", "claude-opus-4-8", "claude-opus-5", "claude-opus-5-6", "claude-sonnet-5-6"]
NEWER += ["claude-haiku-5-5", "claude-fable-5-2"]
TOOL_CALL = {"type": "tool_use", "id": "1", "name": "emit_structured_output", "input": {"title": "a"}}


def _provider(seen: list[dict[str, Any]], **answer: Any) -> AnthropicProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"content": [TOOL_CALL], "usage": {}, **answer})

    return AnthropicProvider(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("model", OLDER)
def test_older_models_keep_temperature_and_forced_tool(model: str) -> None:
    seen: list[dict[str, Any]] = []
    provider = _provider(seen)
    provider.generate("p", model=model, temperature=0.7)
    assert provider.structured("p", Answer, model=model).title == "a"
    assert seen[0]["temperature"] == 0.7 and seen[1]["temperature"] == 0.0
    assert seen[1]["tool_choice"] == {"type": "tool", "name": "emit_structured_output"} and "system" not in seen[1]


@pytest.mark.parametrize("model", NEWER)
@pytest.mark.parametrize("system", [None, "Be brief."])
def test_newer_models_get_neither(model: str | None, system: str | None) -> None:
    seen: list[dict[str, Any]] = []
    provider = _provider(seen)
    provider.generate("p", model=model)
    assert provider.structured("p", Answer, system_instruction=system, model=model).title == "a"
    assert all("temperature" not in body for body in seen)
    assert seen[1]["tool_choice"]["type"] == "auto" and "emit_structured_output" in seen[1]["system"]
    assert seen[1]["system"].startswith(system or "Give")


def test_refusal_is_reported_as_such() -> None:
    provider = _provider([], content=[], stop_reason="refusal")
    with pytest.raises(RuntimeError, match="declined"):
        provider.structured("p", Answer)
    assert provider.last_usage is not None
