from __future__ import annotations

import asyncio
import inspect

import pytest


def test_import_still_works() -> None:
    import nexus.db
    from nexus.db import get_db

    assert set(nexus.db.__all__) >= {"Base", "DatabaseSessionManager", "NexusEntity", "get_db"}
    assert inspect.isasyncgenfunction(get_db)


def test_iterating_raises_and_never_yields() -> None:
    from nexus.db import get_db

    got: list[object] = []

    async def go() -> None:
        async for value in get_db():
            got.append(value)

    with pytest.raises(Exception) as err:
        asyncio.run(go())
    assert got == []
    assert "DatabaseSessionManager" in str(err.value) and "get_session" in str(err.value)
