"""`nexus evolve` must never lose code: whole files in, originals back when the run does not work out."""

from __future__ import annotations

import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from nexus.cli.main import evolve_cmd
from nexus.providers.mock import MockProvider
from nexus.qa import runner as qa_runner
from nexus.qa.runner import TestRunResult as RunResult
from nexus.teams.it_pack.evolver import (
    MAX_EVOLVE_SOURCE_CHARS,
    AppEvolver,
    EvolutionPlan,
    EvolveRefusedError,
)

ORIGINAL = {
    "backend/src/main.py": "app = 'old main'\n",
    "backend/src/backend_models.py": "OLD_MODELS = 1\n",
    "frontend/src/App.tsx": "export default function App() { return null; }\n",
    "frontend/src/api.ts": "export const old = 1;\n",
    "backend/tests/test_api.py": "def test_old() -> None:\n    assert True\n",
}


class _Provider(MockProvider):
    """Returns the same plan each time and keeps the prompts."""

    def __init__(self, after_first: Callable[[], None] | None = None, **overrides: str) -> None:
        super().__init__()
        self.prompts: list[str] = []
        self.after_first = after_first
        self.plan = EvolutionPlan(
            **{
                "summary": "Add tags",
                "migration_slug": "add_tags",
                "migration_upgrade_sql": "CREATE TABLE tags (id TEXT)",
                "backend_models_py": "NEW_MODELS = 1\n",
                "backend_main_py": "app = 'new main'\n",
                "frontend_app_tsx": "export default function App() { return 1; }\n",
                "frontend_api_client_ts": "export const fresh = 1;\n",
                "test_suite_code": "def test_new() -> None:\n    assert True\n",
                **overrides,
            }
        )

    def structured(
        self, prompt: str, response_model: Any, system_instruction: str | None = None, model: str | None = None
    ) -> Any:
        if response_model is not EvolutionPlan:
            return super().structured(prompt, response_model, system_instruction, model)
        self.prompts.append(prompt)
        if len(self.prompts) > 1 and self.after_first is not None:
            self.after_first()
        return self.plan


@pytest.fixture
def app_dir(tmp_path: Path) -> Path:
    for rel, text in ORIGINAL.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _app_files(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in root.rglob("*")
        if path.is_file() and ".nexus" not in path.parts
    }


def _suite(monkeypatch: pytest.MonkeyPatch, passed: bool) -> None:
    def run(*_args: Any, **_kwargs: Any) -> RunResult:
        return RunResult(executed=True, passed=passed, exit_code=0 if passed else 1, output_tail="1 failed")

    monkeypatch.setattr(qa_runner, "run_generated_tests", run)


def test_the_model_sees_every_file_whole(app_dir: Path) -> None:
    long_main = "".join(f"value_{i} = {i}\n" for i in range(900)) + "LAST_LINE = True\n"
    assert len(long_main) > 8000
    (app_dir / "backend/src/main.py").write_text(long_main, encoding="utf-8")
    provider = _Provider()
    AppEvolver(provider, run_tests=False).evolve(app_dir, "Add tags", dry_run=True)
    assert "LAST_LINE = True" in provider.prompts[0]


def test_too_much_source_is_refused_before_any_model_call(app_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (app_dir / "backend/src/main.py").write_text("#" * MAX_EVOLVE_SOURCE_CHARS, encoding="utf-8")
    before = _app_files(app_dir)
    provider = _Provider()
    with pytest.raises(EvolveRefusedError, match="Nothing was changed"):
        AppEvolver(provider).evolve(app_dir, "Add tags")
    assert provider.prompts == []
    assert _app_files(app_dir) == before
    assert evolve_cmd("Add tags", app_dir, provider_name="mock") == 1
    assert "Not evolved" in capsys.readouterr().out


def test_failed_tests_bring_the_original_files_back(app_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _suite(monkeypatch, passed=False)
    provider = _Provider()
    result = AppEvolver(provider, max_healing_cycles=1).evolve(app_dir, "Add tags")

    assert not result.passed and result.restored
    assert _app_files(app_dir) == ORIGINAL
    assert not (app_dir / "backend" / "migrations").exists()
    assert result.files_written == [] and result.migration_file is None
    assert result.rejected_dir is not None
    assert "new main" in (Path(result.rejected_dir) / "backend/src/main.py").read_text(encoding="utf-8")
    # The repair prompt asks for the frontend too, so it has to show it.
    assert "export const fresh" in provider.prompts[1] and "return 1;" in provider.prompts[1]


@pytest.mark.parametrize("error", [RuntimeError("provider down"), KeyboardInterrupt()])
def test_an_interrupted_run_brings_the_original_files_back(
    app_dir: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    _suite(monkeypatch, passed=False)

    def fail() -> None:
        raise error

    with pytest.raises(type(error)):
        AppEvolver(_Provider(after_first=fail)).evolve(app_dir, "Add tags")
    assert _app_files(app_dir) == ORIGINAL


def test_a_successful_run_keeps_a_copy_of_the_old_files(app_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _suite(monkeypatch, passed=True)
    result = AppEvolver(_Provider()).evolve(app_dir, "Add tags")
    assert result.passed and not result.restored and result.rejected_dir is None
    assert "new main" in (app_dir / "backend/src/main.py").read_text(encoding="utf-8")
    assert result.backup_dir is not None
    saved = {rel: (Path(result.backup_dir) / rel).read_text(encoding="utf-8") for rel in ORIGINAL}
    assert saved == ORIGINAL


def test_an_empty_answer_does_not_empty_a_file(app_dir: Path) -> None:
    provider = _Provider(frontend_app_tsx="", frontend_api_client_ts="  \n")
    result = AppEvolver(provider, run_tests=False).evolve(app_dir, "Add tags")
    files = _app_files(app_dir)
    assert files["frontend/src/App.tsx"] == ORIGINAL["frontend/src/App.tsx"]
    assert files["frontend/src/api.ts"] == ORIGINAL["frontend/src/api.ts"]
    assert "frontend/src/App.tsx" not in result.diffs


def test_a_different_models_file_is_left_alone(app_dir: Path) -> None:
    own = app_dir / "backend/src/models.py"
    own.write_text("MY_OWN = 1\n", encoding="utf-8")
    result = AppEvolver(_Provider(), run_tests=False).evolve(app_dir, "Add tags")
    assert own.read_text(encoding="utf-8") == "MY_OWN = 1\n"
    assert "backend/src/models.py" not in result.files_written


def test_a_file_that_is_not_utf8_is_refused(app_dir: Path) -> None:
    main = app_dir / "backend/src/main.py"
    main.write_bytes(b"name = 'caf\xe9'\n")
    with pytest.raises(EvolveRefusedError, match="not valid UTF-8"):
        AppEvolver(_Provider()).evolve(app_dir, "Add tags")
    assert main.read_bytes() == b"name = 'caf\xe9'\n"


EDIT = "app = 'my edit'\n"


def _suite_with_edit(monkeypatch: pytest.MonkeyPatch, main: Path, results: list[bool | BaseException]) -> None:
    """The user saves main.py during the first test run."""

    def run(*_args: Any, **_kwargs: Any) -> RunResult:
        main.write_text(EDIT, encoding="utf-8") if len(results) == total else None
        result = results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return RunResult(executed=True, passed=result, exit_code=0 if result else 1, output_tail="")

    total = len(results)
    monkeypatch.setattr(qa_runner, "run_generated_tests", run)


@pytest.mark.parametrize("results", [[False, True], [False, False], [KeyboardInterrupt()]])
def test_an_edit_saved_during_the_run_is_kept(
    app_dir: Path, monkeypatch: pytest.MonkeyPatch, results: list[bool | BaseException]
) -> None:
    _suite_with_edit(monkeypatch, app_dir / "backend/src/main.py", results)
    evolver = AppEvolver(_Provider(), max_healing_cycles=1)
    if len(results) == 1:
        with pytest.raises(KeyboardInterrupt) as stopped:
            evolver.evolve(app_dir, "Add tags")
        assert "original files are back" in stopped.value.__notes__[0]
        assert _app_files(app_dir) == ORIGINAL
    else:
        edited_dir = evolver.evolve(app_dir, "Add tags").edited_dir
        assert edited_dir is not None
    kept = list((app_dir / ".nexus").rglob("edited/backend/src/main.py"))
    assert [path.read_text(encoding="utf-8") for path in kept] == [EDIT]


def test_an_edit_saved_while_the_model_works_stops_the_run(app_dir: Path) -> None:
    main = app_dir / "backend/src/main.py"

    class _SlowProvider(_Provider):
        def structured(self, *args: Any, **kwargs: Any) -> Any:
            main.write_text(EDIT, encoding="utf-8")
            return super().structured(*args, **kwargs)

    with pytest.raises(EvolveRefusedError, match="main.py changed while the model was working"):
        AppEvolver(_SlowProvider()).evolve(app_dir, "Add tags")
    assert _app_files(app_dir) == {**ORIGINAL, "backend/src/main.py": EDIT}


def test_a_second_interrupt_does_not_stop_the_restore(app_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _suite(monkeypatch, passed=False)
    write_bytes = Path.write_bytes
    handlers: list[Any] = []

    def spy(self: Path, data: bytes) -> int:
        if ".nexus" not in self.parts and b"old main" in data:
            handlers.append(signal.getsignal(signal.SIGINT))
        return write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", spy)
    before = signal.getsignal(signal.SIGINT)
    AppEvolver(_Provider(), max_healing_cycles=0).evolve(app_dir, "Add tags")
    assert handlers == [signal.SIG_IGN]
    assert signal.getsignal(signal.SIGINT) is before


def test_an_unchanged_file_keeps_its_bytes_and_no_empty_files_appear(tmp_path: Path) -> None:
    main = tmp_path / "backend/src/main.py"
    main.parent.mkdir(parents=True)
    main.write_bytes(b"app = 1\r\nother = 2\n")
    models = main.with_name("backend_models.py")
    models.write_bytes(b"OLD = 1\r\n")
    provider = _Provider(backend_main_py="", frontend_app_tsx="", frontend_api_client_ts="")
    result = AppEvolver(provider, run_tests=False).evolve(tmp_path, "Add tags")
    assert main.read_bytes() == b"app = 1\r\nother = 2\n"
    assert models.read_bytes() == b"NEW_MODELS = 1\r\n"
    assert not (tmp_path / "frontend").exists()
    assert not {"backend/src/main.py", "frontend/src/App.tsx"} & set(result.files_written)
