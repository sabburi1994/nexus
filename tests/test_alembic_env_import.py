from __future__ import annotations

import ast
import contextlib
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from nexus.db import Base
from nexus.teams.it_pack.platform_templates import render_alembic_env_py


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: Any, body: Any = None, offline: Any = True) -> Any:
    """Run the generated env.py with a stub in place of alembic and return the calls it made."""
    log = []
    config = types.SimpleNamespace(
        config_file_name=None, config_ini_section="alembic", get_section=lambda name, default=None: {}
    )
    alembic: Any = types.ModuleType("alembic")
    alembic.context = types.SimpleNamespace(
        config=config,
        configure=lambda **kw: log.append(("configure", kw)),
        begin_transaction=contextlib.nullcontext,
        run_migrations=lambda **kw: log.append(("run", {})),
        is_offline_mode=lambda: offline,
    )
    monkeypatch.setitem(sys.modules, "alembic", alembic)
    monkeypatch.setattr(sys, "path", sys.path[:])
    (tmp_path / "src").mkdir()
    (tmp_path / "migrations").mkdir()
    if body is not None:
        (tmp_path / "src" / f"{module}.py").write_text(body, encoding="utf-8")
    env = tmp_path / "migrations" / "env.py"
    code = compile(render_alembic_env_py(module), str(env), "exec")
    err = None
    try:
        exec(code, {"__name__": "hid13_env", "__file__": str(env)})
    except Exception as e:
        err = e
    return log, err


@pytest.mark.parametrize(
    ("module", "body", "kind", "text"),
    [
        ("hid13_absent", None, ModuleNotFoundError, "hid13_absent"),
        ("hid13_dep", "import hid13_no_such_package\n", ModuleNotFoundError, "hid13_no_such_package"),
        ("hid13_imp", "raise ImportError('broken on purpose')\n", ImportError, "broken on purpose"),
        ("hid13_run", "raise RuntimeError('also broken')\n", RuntimeError, "also broken"),
    ],
)
def test_a_failing_models_import_stops_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: Any, body: Any, kind: Any, text: Any
) -> None:
    log, err = _run(tmp_path, monkeypatch, module, body)
    assert type(err) is kind and text in str(err)
    assert log == []


def _models(table: Any) -> Any:
    return (
        "import sqlalchemy as sa\nfrom nexus.db import Base\n"
        f"sa.Table('{table}', Base.metadata, sa.Column('id', sa.Integer, primary_key=True))\n"
    )


def test_offline_run_works_when_the_models_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./hid13.db")
    log, err = _run(tmp_path, monkeypatch, "hid13_good_a", _models("hid13_a"))
    assert err is None and [name for name, _ in log] == ["configure", "run"]
    options = log[0][1]
    assert options["url"] == "sqlite:///./hid13.db" and options["literal_binds"] is True
    assert options["target_metadata"] is Base.metadata and "hid13_a" in options["target_metadata"].tables


def test_online_run_works_when_the_models_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    log, err = _run(tmp_path, monkeypatch, "hid13_good_b", _models("hid13_b"), offline=False)
    assert err is None and [name for name, _ in log] == ["configure", "run"]
    assert log[0][1]["connection"] is not None and "hid13_b" in log[0][1]["target_metadata"].tables


@pytest.mark.parametrize("args", [(), ("shop.db.models",)])
def test_generated_text(args: Any) -> None:
    text = render_alembic_env_py(*args)
    ast.parse(text)
    wanted = f'importlib.import_module("{args[0] if args else "backend_models"}")'
    assert wanted in text
    assert "target_metadata = Base.metadata" in text.split(wanted, 1)[1]
