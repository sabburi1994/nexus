"""Nexus Dashboard: Real-time telemetry, event streaming, and agent tracking."""

from __future__ import annotations

import asyncio
import datetime
import json
import threading
from collections.abc import AsyncGenerator
from enum import Enum
from typing import Any


class EventType(str, Enum):
    AGENT_STARTED = "agent_started"
    THOUGHT = "thought"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    COST_UPDATE = "cost_update"
    GUARDRAIL_TRIGGERED = "guardrail_triggered"
    ARTIFACT_GENERATED = "artifact_generated"
    STEP_COMPLETED = "step_completed"
    RUN_COMPLETED = "run_completed"


class AgentEvent:
    """A real-time telemetry event emitted during agent reasoning and collaboration."""

    def __init__(
        self,
        event_type: EventType | str,
        agent_name: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.event_type = event_type if isinstance(event_type, str) else event_type.value
        self.agent_name = agent_name
        self.message = message
        self.data = data or {}
        self.timestamp = datetime.datetime.now(datetime.UTC).isoformat()

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "agent_name": self.agent_name,
            "message": self.message,
            "data": self.data,
            "timestamp": self.timestamp,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict())


class DashboardEventBus:
    """Thread-safe in-memory event bus broadcasting agent execution traces to the localhost visualizer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._history: list[AgentEvent] = []
        self._subscribers: set[tuple[asyncio.AbstractEventLoop | None, asyncio.Queue[AgentEvent]]] = set()

    @staticmethod
    def _enqueue(queue: asyncio.Queue[AgentEvent], event: AgentEvent) -> None:
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass

    def emit(self, event: AgentEvent) -> None:
        """Record and broadcast an event safely from any sync or async thread."""
        with self._lock:
            self._history.append(event)
            subscribers = list(self._subscribers)
        for loop, queue in subscribers:
            if loop is not None and loop.is_running():
                try:
                    loop.call_soon_threadsafe(self._enqueue, queue, event)
                except RuntimeError:
                    pass
            else:
                self._enqueue(queue, event)

    def get_history(self, limit: int = 100) -> list[dict[str, Any]]:
        """Return recent execution events."""
        with self._lock:
            items = list(self._history[-limit:])
        return [e.to_dict() for e in items]

    def clear(self) -> None:
        """Clear in-memory event history."""
        with self._lock:
            self._history.clear()

    async def subscribe(self) -> AsyncGenerator[str, None]:
        """Subscribe to real-time events for Server-Sent Events (SSE) streaming."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[AgentEvent] = asyncio.Queue(maxsize=100)
        entry = (loop, queue)
        with self._lock:
            self._subscribers.add(entry)
            recent = list(self._history[-20:])
        try:
            # Yield history first
            for event in recent:
                yield f"data: {event.to_json()}\n\n"

            # Stream live events
            while True:
                event = await queue.get()
                yield f"data: {event.to_json()}\n\n"
        finally:
            with self._lock:
                self._subscribers.discard(entry)


# Global singleton event bus
event_bus = DashboardEventBus()
