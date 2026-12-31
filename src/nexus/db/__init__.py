"""Nexus DB package: Declarative entities and database session manager."""

from collections.abc import AsyncGenerator

from nexus.db.base import Base, NexusEntity
from nexus.db.session import DatabaseSessionManager


class DatabaseNotConfiguredError(RuntimeError):
    """Raised when the placeholder database dependency is used."""


async def get_db() -> AsyncGenerator[None, None]:
    """Fail clearly: this placeholder has no database behind it."""
    raise DatabaseNotConfiguredError("No database is configured. Depend on DatabaseSessionManager(...).get_session.")
    yield None


__all__ = ["Base", "DatabaseNotConfiguredError", "DatabaseSessionManager", "NexusEntity", "get_db"]
