from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nexus.metrics.roi import RoiCalculator


def _project(root: Any) -> Any:
    for rel in ("a.py", "pkg/b.py", ".hidden/c.py", "node_modules/d.js", "build/e.py", "pkg/.venv/f.py", ".env.py"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1\n" * 10, encoding="utf-8")
    r = RoiCalculator().calculate_from_codebase(root)
    return r.total_files_analyzed, r.total_lines_of_code


@pytest.mark.parametrize("parent", ["plain", ".cache", "build", "dist", ".a/build"])
def test_counts_do_not_depend_on_the_parent(tmp_path: Path, parent: Any) -> None:
    assert _project(tmp_path / parent / "app") == (2, 20)
