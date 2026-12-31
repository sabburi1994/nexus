from __future__ import annotations

import time
from typing import Any

import httpx
import pytest

from nexus.providers.anthropic import AnthropicProvider
from nexus.providers.openai_compat import OpenAICompatibleProvider

PROVIDERS = {"openai": OpenAICompatibleProvider, "anthropic": AnthropicProvider}
LOST = httpx.ConnectError("cable cut")


@pytest.fixture(params=list(PROVIDERS))
def call(request: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Send one payload; answers are used in turn and the last one repeats."""

    def go(*answers: Any, retries: Any = 3) -> Any:
        requests: list[Any] = []
        waits: list[float] = []
        monkeypatch.setattr(time, "sleep", waits.append)

        def handler(req: Any) -> Any:
            a = answers[min(len(requests), len(answers) - 1)]
            requests.append(req)
            if isinstance(a, Exception):
                raise a
            status, retry_after = a if isinstance(a, tuple) else (a, None)
            headers = {} if retry_after is None else {"Retry-After": retry_after}
            if status == 200:
                return httpx.Response(200, json={"fine": True}, headers=headers)
            return httpx.Response(status, text="busy", headers=headers)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        provider = PROVIDERS[request.param](api_key="test", max_retries=retries, http_client=client)
        data = err = None
        try:
            data = provider._post({"model": "m"})
        except Exception as e:
            err = e
        return data, err, len(requests), [w for w in waits if w]

    go.provider = request.param  # type: ignore[attr-defined]
    return go


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504, 529])
def test_busy_answers_are_retried_and_then_fail_as_before(call: Any, status: Any) -> None:
    data, err, requests, waits = call(status)
    assert requests == 3 and waits == [2.0, 4.0]
    assert isinstance(err, RuntimeError) and str(err) == f"{call.provider} request failed ({status}): busy"


def test_success_after_retries(call: Any) -> None:
    assert call(529, 429, 200) == ({"fine": True}, None, 3, [2.0, 4.0])


@pytest.mark.parametrize(
    ("header", "wait"),
    [
        ("7", 7),
        ("60", 60),
        ("61", 60),
        ("86400", 60),
        ("soon", 2.0),
        ("1.5", 2.0),
        ("Wed, 21 Oct 2026 07:28:00 GMT", 2.0),
    ],
)
def test_retry_after_header(call: Any, header: Any, wait: Any) -> None:
    assert call((429, header), 200) == ({"fine": True}, None, 2, [wait])


def test_retry_after_zero_means_no_pause(call: Any) -> None:
    assert call((503, "0"), 200) == ({"fine": True}, None, 2, [])


def test_each_wait_depends_on_its_own_answer(call: Any) -> None:
    assert call((503, "9"), 503, 200) == ({"fine": True}, None, 3, [9, 4.0])


def test_lost_connections_share_the_total(call: Any) -> None:
    data, err, requests, waits = call(LOST, 503)
    assert requests == 3 and waits == [2.0, 4.0] and "(503)" in str(err)
    data, err, requests, waits = call(503, 503, LOST)
    assert requests == 3 and waits == [2.0, 4.0] and isinstance(err, httpx.ConnectError)


def test_a_single_allowed_request_never_waits(call: Any) -> None:
    data, err, requests, waits = call((429, "5"), retries=1)
    assert requests == 1 and waits == [] and "(429)" in str(err)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 408, 422, 501])
def test_other_errors_fail_at_once(call: Any, status: Any) -> None:
    data, err, requests, waits = call((status, "5"))
    assert requests == 1 and waits == [] and isinstance(err, RuntimeError) and f"({status})" in str(err)
