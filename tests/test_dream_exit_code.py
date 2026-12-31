from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

import pytest

from nexus.cli.main import dream_cmd
from nexus.teams.it_pack.team import NexusITTeam

PASS, FAIL = NS(passed=True, summary="3 passed"), NS(passed=False, summary="1 failed")


@pytest.fixture
def dream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Any:
    """Run dream_cmd with a ready made project; returns (exit code or None, printed text)."""

    def go(test_run: Any, frontend_run: Any, qa_passed: Any) -> Any:
        project = NS(
            proposal=NS(title="Shop", app_name="shop", tagline="t", user_stories=[]),
            output_path=str(tmp_path),
            devops=NS(cloud_target="gcp"),
            solution=NS(compute_pattern="serverless"),
            data_architecture=NS(database_engine="postgres", tables=[]),
            ui=NS(component_name="App"),
            test_run=test_run,
            frontend_run=frontend_run,
            qa_passed=qa_passed,
            checkpoint_path=None,
            cost_usd=0.1234,
            budget_usd=2.0,
        )
        monkeypatch.setattr(NexusITTeam, "build_from_idea", lambda self, *a, **k: project)
        code = None
        try:
            dream_cmd("an idea", output_dir=tmp_path, provider_name="mock")
        except SystemExit as e:
            code = e.code
            assert code is not None
        return code, capsys.readouterr().out

    return go


SPEND = "Model spend: $0.1234 of $2.00 budget"


def test_failed_tests_end_with_one_after_the_report(dream: Any) -> None:
    code, out = dream(FAIL, None, False)
    assert code == 1
    assert "QA Gate: FAIL (1 failed)" in out and SPEND in out


def test_qa_gate_decides_when_the_tests_were_run(dream: Any) -> None:
    code, out = dream(PASS, None, False)
    assert code == 1 and SPEND in out


@pytest.mark.parametrize("test_run", [None, PASS])
@pytest.mark.parametrize("qa_passed", [True, False])
def test_failed_frontend_ends_with_one(dream: Any, test_run: Any, qa_passed: Any) -> None:
    code, out = dream(test_run, FAIL, qa_passed)
    assert code == 1
    assert "Frontend Gate: FAIL (1 failed)" in out and SPEND in out


def test_failed_tests_count_when_the_frontend_passed(dream: Any) -> None:
    code, out = dream(FAIL, PASS, False)
    assert code == 1 and "Frontend Gate: PASS" in out and SPEND in out


@pytest.mark.parametrize(
    ("test_run", "frontend_run", "qa_passed"),
    [(PASS, None, True), (PASS, PASS, True), (None, PASS, True), (None, None, True), (None, None, False)],
)
def test_returns_normally_otherwise(dream: Any, test_run: Any, frontend_run: Any, qa_passed: Any) -> None:
    code, out = dream(test_run, frontend_run, qa_passed)
    assert code is None and SPEND in out
