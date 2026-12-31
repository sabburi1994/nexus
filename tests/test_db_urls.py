from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from nexus.db.session import DatabaseSessionManager

REST = "shop:p%40ss@db.example.com:6543/orders?ssl=require&application_name=web"


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+asyncpg"])
def test_postgres_addresses(scheme: Any) -> None:
    url = DatabaseSessionManager(f"{scheme}://{REST}").engine.url
    assert url.drivername == "postgresql+asyncpg"
    assert (url.username, url.password, url.host, url.port, url.database) == (
        "shop",
        "p@ss",
        "db.example.com",
        6543,
        "orders",
    )
    assert dict(url.query) == {"ssl": "require", "application_name": "web"}


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+asyncpg"])
@pytest.mark.parametrize("password", ["postgres://x", "postgresql://x"])
def test_only_the_start_is_changed(scheme: Any, password: Any) -> None:
    url = DatabaseSessionManager(f"{scheme}://u:{password}@h/db?application_name={password}").engine.url
    assert url.drivername == "postgresql+asyncpg" and url.password == password
    assert dict(url.query) == {"application_name": password}


def test_pool_size_applies_to_postgres() -> None:
    pool: Any = DatabaseSessionManager("postgres://u:p@h/db", pool_size=3).engine.pool
    assert pool.size() == 3


@pytest.mark.parametrize("scheme", ["sqlite", "sqlite+aiosqlite"])
def test_sqlite_works_as_before(tmp_path: Path, scheme: Any) -> None:
    path = (tmp_path / "app.db").as_posix()
    manager = DatabaseSessionManager(f"{scheme}:///{path}")
    assert manager.engine.url.drivername == "sqlite+aiosqlite" and manager.engine.url.database == path

    async def go() -> Any:
        async with manager.session_factory() as session:
            value = (await session.execute(text("select 41 + 1"))).scalar_one()
        await manager.close()
        return value

    assert asyncio.run(go()) == 42
