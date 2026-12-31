from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nexus.brownfield.analyzer import AstDependencyMapper

CLIENT = "src/nexus/ai/client.py"


@pytest.mark.parametrize(
    ("target", "imported"),
    [
        (CLIENT, "nexus.ai.client"),
        (CLIENT, "nexus.ai"),
        (CLIENT, "client"),
        (CLIENT, "src.nexus.ai.client"),
        ("models.py", "models"),
        ("models.py", "models.User"),
        ("models.py", "app.models.User"),
        ("app/models.py", "app.models.User"),
        ("nexus/ai/__init__.py", "nexus.ai"),
    ],
)
def test_whole_names_match(target: Any, imported: Any) -> None:
    assert AstDependencyMapper._file_matches_import(target, imported) is True


@pytest.mark.parametrize(
    ("target", "imported"),
    [
        ("refactor.py", "re"),
        ("re.py", "refactor"),
        (CLIENT, "ai.cli"),
        (CLIENT, "nexus.client"),
        (CLIENT, "exus.ai"),
        (CLIENT, "client.ai"),
        ("app/models.py", "app.views.models"),
        ("app/user_models.py", "models"),
        (CLIENT, ""),
        ("models.py", ""),
    ],
)
def test_other_names_do_not_match(target: Any, imported: Any) -> None:
    assert AstDependencyMapper._file_matches_import(target, imported) is False


@pytest.mark.parametrize(
    ("target", "imported", "expected"),
    [
        ("frontend/src/api.ts", "frontend/src/api", True),
        ("src/api.ts", "app/src/api", True),
        ("src/widgets/index.tsx", "src/widgets", True),
        ("src/api.ts", "api", False),
        ("src/api.ts", "src/api2", False),
        ("src/api.js", "", False),
    ],
)
def test_other_file_types_are_unchanged(target: Any, imported: Any, expected: Any) -> None:
    assert AstDependencyMapper._file_matches_import(target, imported) is expected


def test_blast_radius_uses_whole_names(tmp_path: Path) -> None:
    (tmp_path / "refactor.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "uses_re.py").write_text("import re\n", encoding="utf-8")
    (tmp_path / "uses_it.py").write_text("from refactor import X\n", encoding="utf-8")
    mapper = AstDependencyMapper(tmp_path)
    mapper.scan_codebase()
    assert mapper.compute_blast_radius("refactor.py").direct_dependents == ["uses_it.py"]
