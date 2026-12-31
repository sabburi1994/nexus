from __future__ import annotations

from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from nexus.providers.anthropic import AnthropicProvider
from nexus.providers.openai_compat import OpenAICompatibleProvider

MISSING = object()


class Out(BaseModel):
    title: str
    notes: list[str] = []


GOOD, PARTIAL = '{"title": "a"}', '{"title": "a", "notes": ["b'


def _openai(reason: Any, content: Any = GOOD, more: Any = ()) -> Any:
    choice = {"message": {"role": "assistant", "content": content}}
    if reason is not MISSING:
        choice["finish_reason"] = reason
    return {"choices": [choice, *more], "usage": {"prompt_tokens": 11, "completion_tokens": 7}}


def _anthropic(reason: Any, block: Any = None) -> Any:
    block = block or {"type": "tool_use", "id": "1", "name": "emit_structured_output", "input": {"title": "a"}}
    data = {"content": [block], "usage": {"input_tokens": 11, "output_tokens": 7}}
    if reason is not MISSING:
        data["stop_reason"] = reason
    return data


def _provider(cls: Any, data: Any) -> Any:
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=data)))
    return cls(api_key="test", default_model="default-model-1", http_client=client)


CUT_OFF = [
    (OpenAICompatibleProvider, _openai("length")),
    (OpenAICompatibleProvider, _openai("length", PARTIAL)),
    (AnthropicProvider, _anthropic("max_tokens")),
    (AnthropicProvider, _anthropic("max_tokens", {"type": "text", "text": PARTIAL})),
]


@pytest.mark.parametrize("model", [None, "special-model-9"])
@pytest.mark.parametrize(("cls", "data"), CUT_OFF)
def test_cut_off_answer_is_refused(cls: Any, data: Any, model: Any) -> None:
    from nexus.providers.base import TruncatedOutputError

    provider = _provider(cls, data)
    with pytest.raises(TruncatedOutputError) as err:
        provider.structured("p", Out, model=model)
    assert isinstance(err.value, ValueError) and (model or "default-model-1") in str(err.value)
    usage = provider.last_usage
    assert usage is not None and (usage.input_tokens, usage.output_tokens) == (11, 7)


@pytest.mark.parametrize("reason", ["stop", "content_filter", "max_tokens", None, MISSING])
def test_openai_other_reasons_work_as_before(reason: Any) -> None:
    assert _provider(OpenAICompatibleProvider, _openai(reason)).structured("p", Out) == Out(title="a")


@pytest.mark.parametrize("reason", ["end_turn", "tool_use", "length", None, MISSING])
def test_anthropic_other_reasons_work_as_before(reason: Any) -> None:
    assert _provider(AnthropicProvider, _anthropic(reason)).structured("p", Out) == Out(title="a")


def test_only_the_first_choice_counts() -> None:
    data = _openai("stop", more=[{"finish_reason": "length", "message": {"content": PARTIAL}}])
    assert _provider(OpenAICompatibleProvider, data).structured("p", Out) == Out(title="a")


@pytest.mark.parametrize("data", [{}, {"choices": []}, _openai("stop", PARTIAL)])
def test_openai_unusable_answers_fail_as_before(data: Any) -> None:
    with pytest.raises(ValidationError):
        _provider(OpenAICompatibleProvider, data).structured("p", Out)


@pytest.mark.parametrize(
    ("cls", "data"),
    [
        (OpenAICompatibleProvider, _openai("length", "half")),
        (AnthropicProvider, _anthropic("max_tokens", {"type": "text", "text": "half"})),
    ],
)
def test_generate_and_converse_still_return_cut_off_text(cls: Any, data: Any) -> None:
    provider = _provider(cls, data)
    assert provider.generate("p").text == "half"
    assert provider.converse([{"role": "user", "content": "p"}], []).text == "half"
