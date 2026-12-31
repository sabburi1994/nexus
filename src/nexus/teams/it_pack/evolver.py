"""Nexus IT Pack: Day-2 iterative feature evolution for existing Nexus workspaces."""

from __future__ import annotations

import datetime
import difflib
import hashlib
import os
import re
import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel, Field

from nexus.agents.context import AgentContext
from nexus.dashboard.telemetry import AgentEvent, EventType, event_bus
from nexus.maintenance.healer import AutonomousHealer
from nexus.providers.base import BaseModelProvider
from nexus.providers.budget import BudgetedProvider
from nexus.qa import runner as qa_runner
from nexus.qa.runner import DEFAULT_TEST_TIMEOUT_S, SandboxMode, TestRunResult
from nexus.teams.it_pack.code_normalizer import normalize_python, normalize_source
from nexus.teams.it_pack.fullstack import BACKEND_LAYOUT_RULES

DEFAULT_EVOLVE_BUDGET_USD = 0.75

# The model gets every file whole and returns every file whole, so together they must fit in one answer.
MAX_EVOLVE_SOURCE_CHARS = 48_000

MAIN_FILE = "backend/src/main.py"
MODELS_FILE = "backend/src/backend_models.py"
MODELS_COPY_FILE = "backend/src/models.py"
APP_TSX_FILE = "frontend/src/App.tsx"
API_TS_FILE = "frontend/src/api.ts"
TESTS_FILE = "backend/tests/test_api.py"


class EvolveRefusedError(ValueError):
    """The application cannot be evolved without a risk of losing code. Nothing was changed."""


class EvolutionPlan(BaseModel):
    """Structured full-stack patch plan generated for a Day-2 feature request."""

    summary: str = Field(description="Concise summary of the added feature and schema/API/UI changes")
    migration_slug: str = Field(default="add_feature", description="Short snake_case Alembic revision slug")
    migration_upgrade_sql: str = Field(
        default="",
        description="Optional SQL DDL statement(s) for Alembic upgrade(); leave empty if no schema changes",
    )
    migration_downgrade_sql: str = Field(
        default="",
        description="Optional SQL DDL statement(s) for Alembic downgrade(); leave empty if no schema changes",
    )
    backend_models_py: str = Field(description="Updated complete backend/src/backend_models.py")
    backend_main_py: str = Field(description="Updated complete backend/src/main.py")
    frontend_app_tsx: str = Field(description="Updated complete frontend/src/App.tsx")
    frontend_api_client_ts: str = Field(description="Updated complete frontend/src/api.ts")
    test_suite_code: str = Field(description="Updated complete backend/tests/test_api.py including new feature tests")


class EvolutionResult(BaseModel):
    """Outcome of running ``AppEvolver.evolve`` on an existing Nexus workspace."""

    app_dir: str
    feature_request: str
    summary: str
    dry_run: bool = False
    files_written: list[str] = Field(default_factory=list)
    migration_file: str | None = None
    diffs: dict[str, str] = Field(default_factory=dict)
    test_run: TestRunResult | None = None
    healing_cycles: int = 0
    passed: bool = False
    cost_usd: float = 0.0
    restored: bool = Field(default=False, description="The tests failed, so the original files were put back")
    backup_dir: str | None = Field(default=None, description="Copies of the files as they were before the run")
    rejected_dir: str | None = Field(default=None, description="The version whose tests failed")
    edited_dir: str | None = Field(default=None, description="Your own edits from during the run, which it replaced")


def _read_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _decode(rel_path: str, raw: bytes | None) -> str:
    try:
        return (raw or b"").decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as exc:
        # Replacing the unreadable characters would write the damage back to the file.
        raise EvolveRefusedError(f"{rel_path} is not valid UTF-8. Nothing was changed.") from exc


@contextmanager
def _ignore_interrupts() -> Iterator[None]:
    """Let a second Ctrl+C wait: half a restore is worse than none."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous if previous is not None else signal.SIG_DFL)


class _WorkspaceChanges:
    """Writes files, keeps what they replace, and can put the workspace back as it was.

    ``originals`` holds the content that the model was given. A file that differs from what was last read or
    written here was edited by someone else in the meantime, and that edit is kept too.
    """

    def __init__(self, root: Path, originals: dict[str, bytes | None]) -> None:
        self.root = root
        stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d-%H%M%S-%f")
        self.run_dir = root / ".nexus" / "evolve" / stamp
        self.backup_dir = self.run_dir / "before"
        self.rejected_dir = self.run_dir / "rejected"
        self.edited_dir = self.run_dir / "edited"
        self._originals = dict(originals)
        self._written: dict[str, bytes] = {}
        self._new_dirs: list[Path] = []

    @property
    def written(self) -> list[str]:
        """The files whose content is now another one than before the run."""
        return [path for path, content in self._written.items() if content != self._originals.get(path)]

    def refuse_if_edited(self) -> None:
        """Stop before the first write when a file is no longer the one that the model was given."""
        edited = [path for path, raw in self._originals.items() if _read_bytes(self.root / path) != raw]
        if edited:
            raise EvolveRefusedError(f"{', '.join(edited)} changed while the model was working. Nothing was changed.")

    def write(self, rel_path: str, text: str) -> None:
        target = self.root / rel_path
        original = self._originals.get(rel_path)
        if original is None and not text.strip():
            return
        content = self._encode(rel_path, original, text)
        if original is not None and rel_path not in self._written and content != original:
            self._copy(self.backup_dir / rel_path, original)
        on_disk = self._keep_edit(rel_path)
        self._written[rel_path] = content
        if on_disk == content:
            return
        for parent in reversed(target.parents):
            if not parent.exists():
                parent.mkdir()
                self._new_dirs.append(parent)
        target.write_bytes(content)

    def keep_rejected(self) -> None:
        for rel_path, content in self._written.items():
            self._copy(self.rejected_dir / rel_path, content)

    def restore(self) -> None:
        failed: list[str] = []
        with _ignore_interrupts():
            for rel_path in self._written:
                target, original = self.root / rel_path, self._originals.get(rel_path)
                try:
                    if self._keep_edit(rel_path) == original:
                        continue
                    if original is None:
                        target.unlink(missing_ok=True)
                    else:
                        target.write_bytes(original)
                except OSError as exc:
                    failed.append(f"{rel_path} ({exc})")
            for folder in reversed(self._new_dirs):
                try:
                    folder.rmdir()
                except OSError:
                    pass  # something else is in it
        if failed:
            raise RuntimeError(f"Could not restore {', '.join(failed)}. The originals are in {self.backup_dir}")

    def _keep_edit(self, rel_path: str) -> bytes | None:
        """Read the file, and save it first when neither the original nor this run wrote what is in it."""
        on_disk = _read_bytes(self.root / rel_path)
        known = (self._originals.get(rel_path), self._written.get(rel_path))
        if on_disk is not None and on_disk not in known:
            self._copy(self.edited_dir / rel_path, on_disk)
        return on_disk

    @staticmethod
    def _encode(rel_path: str, original: bytes | None, text: str) -> bytes:
        """Keep the line endings of the file, and every byte of it when the text did not change."""
        if original is None:
            return text.replace("\n", os.linesep).encode("utf-8")
        if _decode(rel_path, original) == text:
            return original
        return text.replace("\n", "\r\n" if b"\r\n" in original else "\n").encode("utf-8")

    @staticmethod
    def _copy(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Later edits of the same file must not replace an earlier one.
        number = 1
        free = path
        while free.exists():
            number += 1
            free = path.with_name(f"{path.name}.{number}")
        free.write_bytes(content)


def _safe_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", raw.strip().lower()).strip("_")
    return (slug[:40] or "evolve_feature").strip("_")


def _find_latest_revision(versions_dir: Path) -> str | None:
    if not versions_dir.is_dir():
        return None
    py_files = sorted(versions_dir.glob("*.py"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in py_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'^revision(?:\s*:\s*[^=]+)?\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
        if m:
            return m.group(1)
    return None


def render_alembic_revision(
    revision_id: str,
    down_revision: str | None,
    summary: str,
    upgrade_sql: str,
    downgrade_sql: str,
) -> str:
    """Render an Alembic revision script chaining onto ``down_revision``."""
    created = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    down_repr = repr(down_revision)
    up_body = (
        f"    op.execute({upgrade_sql.strip()!r})"
        if upgrade_sql.strip()
        else "    # No DDL changes required for this feature.\n    pass"
    )
    down_body = (
        f"    op.execute({downgrade_sql.strip()!r})"
        if downgrade_sql.strip()
        else "    # No DDL rollback required for this feature.\n    pass"
    )
    safe_summary = summary.replace('"""', "'''").strip()
    return f'''"""{safe_summary}

Revision ID: {revision_id}
Revises: {down_revision or ""}
Create Date: {created}
"""

from __future__ import annotations

from alembic import op

revision: str = {revision_id!r}
down_revision: str | None = {down_repr}
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def upgrade() -> None:
{up_body}


def downgrade() -> None:
{down_body}
'''


def _unified_diff(old: str, new: str, rel_path: str) -> str:
    lines = list(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )
    return "".join(lines)


class AppEvolver:
    """Day-2 iterative feature evolution for existing Nexus-generated applications.

    Reads the existing backend, frontend, and test suite, generates a cohesive full-stack
    update plus an optional chained Alembic migration, runs the pytest suite, and performs
    closed-loop self-healing if any tests fail.

    The files as they were are copied to ``.nexus/evolve/<time>/before`` first. When the tests still fail
    after healing, or the run stops with an error, the workspace gets its original files back; a version
    whose tests failed is kept in ``.nexus/evolve/<time>/rejected``, and edits that you saved during the run and
    that it had to replace in ``.nexus/evolve/<time>/edited``.
    """

    def __init__(
        self,
        provider: BaseModelProvider,
        *,
        max_budget_usd: float = DEFAULT_EVOLVE_BUDGET_USD,
        run_tests: bool = True,
        test_timeout_s: float = DEFAULT_TEST_TIMEOUT_S,
        max_healing_cycles: int = 2,
        sandbox: SandboxMode = "none",
    ) -> None:
        self.provider = provider
        self.max_budget_usd = max_budget_usd
        self.run_tests = run_tests
        self.test_timeout_s = test_timeout_s
        self.max_healing_cycles = max_healing_cycles
        self.sandbox = sandbox

    def evolve(
        self,
        app_dir: Path | str,
        feature_request: str,
        *,
        dry_run: bool = False,
    ) -> EvolutionResult:
        """Apply a new feature to an existing Nexus workspace with optional dry-run and self-healing."""
        root = Path(app_dir).resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Workspace directory not found: {root}")

        paths = (MAIN_FILE, MODELS_FILE, MODELS_COPY_FILE, APP_TSX_FILE, API_TS_FILE, TESTS_FILE)
        originals = {path: _read_bytes(root / path) for path in paths}
        current = {path: _decode(path, raw) for path, raw in originals.items()}
        models_copy = current.pop(MODELS_COPY_FILE)
        current[MODELS_FILE] = current[MODELS_FILE] or models_copy
        # A models.py with other content is the user's own file: the model never sees it, so leave it alone.
        writes_models_copy = not models_copy or models_copy == current[MODELS_FILE]

        source_chars = sum(len(text) for text in current.values())
        if source_chars > MAX_EVOLVE_SOURCE_CHARS:
            sizes = ", ".join(f"{path} {len(text):,}" for path, text in current.items() if text)
            raise EvolveRefusedError(
                f"The application has {source_chars:,} characters of source and `nexus evolve` can rewrite at most "
                f"{MAX_EVOLVE_SOURCE_CHARS:,} without losing code ({sizes}). Nothing was changed."
            )

        context = AgentContext(max_budget_usd=self.max_budget_usd)
        budgeted = BudgetedProvider(self.provider, context)
        healer = AutonomousHealer(budgeted)

        event_bus.emit(
            AgentEvent(
                EventType.AGENT_STARTED,
                "App Evolver",
                f"Planning Day-2 feature evolution: '{feature_request[:80]}'",
            )
        )

        prompt = f"""You are a Principal Full-Stack Engineer evolving an existing Nexus application.

Feature request:
{feature_request}

Existing `backend/src/backend_models.py`:
```python
{current[MODELS_FILE]}
```

Existing `backend/src/main.py`:
```python
{current[MAIN_FILE]}
```

Existing `frontend/src/api.ts`:
```ts
{current[API_TS_FILE]}
```

Existing `frontend/src/App.tsx`:
```tsx
{current[APP_TSX_FILE]}
```

Existing `backend/tests/test_api.py`:
```python
{current[TESTS_FILE]}
```

Requirements:
1. Preserve all existing endpoints, models, and tests that remain valid.
2. Add the requested feature across database models, FastAPI endpoints, TypeScript API client, React UI (`@nexus-agent-framework/ui`), and pytest tests.
3. If adding tables/columns, provide valid PostgreSQL/SQLite compatible SQL in `migration_upgrade_sql` and `migration_downgrade_sql` and a short `migration_slug`.
4. Return complete updated files ready to write to disk.

{BACKEND_LAYOUT_RULES}
"""
        system = (
            "You are a disciplined Lead Full-Stack Engineer performing safe incremental feature "
            "evolution on an existing production Nexus codebase."
        )
        plan = budgeted.structured(prompt, EvolutionPlan, system_instruction=system)

        files = self._planned_files(plan, current)
        diffs = self._diffs(current, files)

        if dry_run:
            event_bus.emit(
                AgentEvent(
                    EventType.RUN_COMPLETED,
                    "App Evolver",
                    f"Dry-run evolution plan ready ({len(diffs)} changed files).",
                )
            )
            return EvolutionResult(
                app_dir=str(root),
                feature_request=feature_request,
                summary=plan.summary,
                dry_run=True,
                diffs=diffs,
                passed=True,
                cost_usd=context.accumulated_cost_usd,
            )

        changes = _WorkspaceChanges(root, originals)
        changes.refuse_if_edited()
        migration_rel: str | None = None
        test_run: TestRunResult | None = None
        healing_cycles = 0
        passed = True

        def write_workspace() -> None:
            for rel_path, text in files.items():
                changes.write(rel_path, text)
            if writes_models_copy:
                changes.write(MODELS_COPY_FILE, files[MODELS_FILE])

        try:
            write_workspace()

            # Write chained Alembic revision if migration SQL was produced or migrations/ exists
            versions_dir = root / "backend" / "migrations" / "versions"
            if plan.migration_upgrade_sql.strip() or versions_dir.parent.is_dir():
                down_rev = _find_latest_revision(versions_dir)
                rev_seed = f"{feature_request}:{datetime.datetime.now(datetime.UTC).isoformat()}"
                rev_id = hashlib.sha256(rev_seed.encode("utf-8")).hexdigest()[:12]
                migration_rel = f"backend/migrations/versions/{rev_id}_{_safe_slug(plan.migration_slug)}.py"
                changes.write(
                    migration_rel,
                    render_alembic_revision(
                        revision_id=rev_id,
                        down_revision=down_rev,
                        summary=plan.summary or feature_request,
                        upgrade_sql=plan.migration_upgrade_sql,
                        downgrade_sql=plan.migration_downgrade_sql,
                    ),
                )

            if self.run_tests:
                test_run = self._run_suite(root)
                passed = test_run.passed

                while not passed and healing_cycles < self.max_healing_cycles:
                    healing_cycles += 1
                    diagnosis = healer.diagnose_failure(
                        error_message=f"Evolution pytest suite failed: {test_run.summary}",
                        stack_trace=test_run.output_tail[-3000:],
                        context_snippet=files[MAIN_FILE][:1200],
                    )
                    heal_prompt = f"""Fix the failing Day-2 feature evolution for: {feature_request}

Root cause: {diagnosis.root_cause}
Suggested fix: {diagnosis.suggested_fix}
Pytest output:
{test_run.output_tail[-2500:]}

Current `backend_models.py`:
```python
{files[MODELS_FILE]}
```

Current `main.py`:
```python
{files[MAIN_FILE]}
```

Current `test_api.py`:
```python
{files[TESTS_FILE]}
```

Current `api.ts`:
```ts
{files[API_TS_FILE]}
```

Current `App.tsx`:
```tsx
{files[APP_TSX_FILE]}
```

Return complete files. Keep everything that the failure does not concern.

{BACKEND_LAYOUT_RULES}
"""
                    healed = budgeted.structured(heal_prompt, EvolutionPlan, system_instruction=system)
                    files = self._planned_files(healed, files)
                    write_workspace()
                    test_run = self._run_suite(root)
                    passed = test_run.passed

            if not passed:
                changes.keep_rejected()
        except BaseException as exc:
            # Also a spend cap, a provider error or Ctrl+C: never leave a half-changed application.
            changes.restore()
            exc.add_note(f"The original files are back. Copies of this run are in {changes.run_dir}")
            raise
        written = changes.written
        if not passed:
            changes.restore()

        diffs = self._diffs(current, files)

        event_bus.emit(
            AgentEvent(
                EventType.RUN_COMPLETED,
                "App Evolver",
                f"Evolution {'PASSED' if passed else 'FAILED, original files restored'} "
                f"({len(written)} files, {healing_cycles} healing cycles).",
            )
        )

        return EvolutionResult(
            app_dir=str(root),
            feature_request=feature_request,
            summary=plan.summary,
            dry_run=False,
            files_written=written if passed else [],
            migration_file=migration_rel if passed else None,
            diffs=diffs,
            test_run=test_run,
            healing_cycles=healing_cycles,
            passed=passed,
            cost_usd=context.accumulated_cost_usd,
            restored=not passed,
            backup_dir=str(changes.backup_dir) if changes.backup_dir.is_dir() else None,
            rejected_dir=None if passed else str(changes.rejected_dir),
            edited_dir=str(changes.edited_dir) if changes.edited_dir.is_dir() else None,
        )

    def _run_suite(self, root: Path) -> TestRunResult:
        return qa_runner.run_generated_tests(root / "backend", timeout_s=self.test_timeout_s, sandbox=self.sandbox)

    @staticmethod
    def _planned_files(plan: EvolutionPlan, before: dict[str, str]) -> dict[str, str]:
        """The files to write. An empty answer for a file that has content means it does not change."""
        planned = {
            MAIN_FILE: normalize_python(plan.backend_main_py),
            MODELS_FILE: normalize_python(plan.backend_models_py),
            APP_TSX_FILE: normalize_source(plan.frontend_app_tsx),
            API_TS_FILE: normalize_source(plan.frontend_api_client_ts),
            TESTS_FILE: normalize_python(plan.test_suite_code),
        }
        return {path: text if text.strip() else before[path] for path, text in planned.items()}

    @staticmethod
    def _diffs(before: dict[str, str], after: dict[str, str]) -> dict[str, str]:
        diffs = {path: _unified_diff(before[path], text, path) for path, text in after.items()}
        return {path: diff for path, diff in diffs.items() if diff}
