from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from nexus.scraping import client as mod


def _run(monkeypatch: pytest.MonkeyPatch, answers: Any, retries: Any = 3) -> Any:
    calls: list[int] = []
    waits: list[float] = []

    async def fake_sleep(seconds: Any, *a: Any, **k: Any) -> None:
        waits.append(seconds)

    def handler(request: Any) -> Any:
        a = answers[min(len(calls), len(answers) - 1)]
        calls.append(1)
        if isinstance(a, Exception):
            raise a
        return httpx.Response(a, text="body")

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    async def go() -> Any:
        c = mod.ScraperClient(rate_limit_delay_seconds=0.0, max_retries=retries)
        c._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return await c.fetch("http://site.test/page")

    err = text = None
    try:
        text = asyncio.run(go())
    except Exception as e:
        err = e
    return text, err, len(calls), [w for w in waits if w > 0]


@pytest.mark.parametrize("status", [400, 403, 404, 410])
def test_permanent_error_is_not_retried(monkeypatch: pytest.MonkeyPatch, status: Any) -> None:
    text, err, calls, waits = _run(monkeypatch, [status])
    assert err is not None and calls == 1 and waits == []
    assert str(status) in str(err)


def test_exhausted_retries_name_the_status_and_skip_the_last_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    text, err, calls, waits = _run(monkeypatch, [503])
    assert calls == 3 and waits == [2.0, 4.0]
    assert "503" in str(err) and "http://site.test/page" in str(err)


def test_network_error_is_retried_and_named(monkeypatch: pytest.MonkeyPatch) -> None:
    text, err, calls, waits = _run(monkeypatch, [httpx.ConnectError("cable cut")])
    assert calls == 3 and waits == [2.0, 4.0] and "cable cut" in str(err)


def test_success_after_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    text, err, calls, waits = _run(monkeypatch, [429, 200])
    assert (text, err, calls, waits) == ("body", None, 2, [2.0])
