from __future__ import annotations

import asyncio
from typing import Any

from nexus.dashboard.telemetry import AgentEvent, DashboardEventBus


def _fill(n: Any) -> Any:
    bus = DashboardEventBus()
    for i in range(n):
        bus.emit(AgentEvent("thought", "a", str(i)))
    return bus


def test_history_is_bounded_and_keeps_the_newest() -> None:
    got = _fill(2500).get_history(100_000)
    assert [e["message"] for e in got] == [str(i) for i in range(1500, 2500)]


def test_limit_returns_most_recent_oldest_first() -> None:
    assert [e["message"] for e in _fill(1200).get_history(3)] == ["1197", "1198", "1199"]
    assert [e["message"] for e in _fill(2).get_history(50)] == ["0", "1"]


def test_subscribe_replays_last_twenty() -> None:
    async def go() -> Any:
        gen = _fill(1100).subscribe()
        out = [await asyncio.wait_for(gen.__anext__(), 2) for _ in range(20)]
        await gen.aclose()
        return out

    out = asyncio.run(go())
    assert '"1080"' in out[0] and '"1099"' in out[-1]


def test_clear() -> None:
    bus = _fill(10)
    bus.clear()
    assert bus.get_history() == []
