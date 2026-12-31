"""Nexus Agents: Execution Context, memory, and budget tracking."""

from __future__ import annotations

import threading
import uuid
from typing import Any


class BudgetExceededError(Exception):
    """Raised when an agent session hits its spend ceiling."""


class AgentContext:
    """Manages working memory, message logs, and spend ledger for an agent run (thread-safe)."""

    def __init__(
        self,
        session_id: str | None = None,
        max_budget_usd: float = 0.50,  # Default safety cap: $0.50 max per run
    ) -> None:
        self.session_id = session_id or str(uuid.uuid4())
        self.max_budget_usd = max_budget_usd
        self.messages: list[dict[str, Any]] = []
        self.tool_executions: list[dict[str, Any]] = []
        self.accumulated_cost_usd: float = 0.0
        self.total_input_tokens: int = 0
        self.total_output_tokens: int = 0
        self._lock = threading.Lock()

    def record_usage(self, input_tokens: int, output_tokens: int, cost_usd: float) -> None:
        """Record model inference tokens and check budget ceiling."""
        with self._lock:
            self.total_input_tokens += input_tokens
            self.total_output_tokens += output_tokens
            self.accumulated_cost_usd += cost_usd
            current = self.accumulated_cost_usd

        if current > self.max_budget_usd:
            raise BudgetExceededError(
                f"Agent session {self.session_id} exceeded max budget of ${self.max_budget_usd:.4f} "
                f"(current cost: ${current:.4f})"
            )

    def ensure_within_budget(self) -> None:
        """Raise ``BudgetExceededError`` when the spend is already above the ceiling."""
        with self._lock:
            current = self.accumulated_cost_usd
        if current > self.max_budget_usd:
            raise BudgetExceededError(
                f"Agent session {self.session_id} is over its max budget of ${self.max_budget_usd:.4f} "
                f"(current cost: ${current:.4f})"
            )

    def add_user_message(self, text: str) -> None:
        with self._lock:
            self.messages.append({"role": "user", "parts": [{"text": text}]})

    def add_model_message(self, text: str) -> None:
        with self._lock:
            self.messages.append({"role": "model", "parts": [{"text": text}]})
