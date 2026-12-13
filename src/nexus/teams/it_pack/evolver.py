"""Nexus IT Pack: Day-2 iterative feature evolution for existing Nexus workspaces."""

from __future__ import annotations

import datetime
import difflib
import hashlib
import re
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


def _read_optional(path: Path) -> str:
    if path.is_file():
        return path.read_text(encoding="utf-8", errors="replace")
    return ""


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

        backend_src = root / "backend" / "src"
        backend_tests = root / "backend" / "tests"
        frontend_src = root / "frontend" / "src"

        main_path = backend_src / "main.py"
        models_path = backend_src / "backend_models.py"
        if not models_path.is_file() and (backend_src / "models.py").is_file():
            models_path = backend_src / "models.py"
        app_tsx_path = frontend_src / "App.tsx"
        api_ts_path = frontend_src / "api.ts"
        test_path = backend_tests / "test_api.py"

        current_main = _read_optional(main_path)
        current_models = _read_optional(models_path)
        current_app_tsx = _read_optional(app_tsx_path)
        current_api_ts = _read_optional(api_ts_path)
        current_tests = _read_optional(test_path)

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
{current_models[:6000]}
```

Existing `backend/src/main.py`:
```python
{current_main[:8000]}
```

Existing `frontend/src/api.ts`:
```ts
{current_api_ts[:4000]}
```

Existing `frontend/src/App.tsx`:
```tsx
{current_app_tsx[:5000]}
```

Existing `backend/tests/test_api.py`:
```python
{current_tests[:5000]}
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

        new_main = normalize_python(plan.backend_main_py)
        new_models = normalize_python(plan.backend_models_py)
        new_app_tsx = normalize_source(plan.frontend_app_tsx)
        new_api_ts = normalize_source(plan.frontend_api_client_ts)
        new_tests = normalize_python(plan.test_suite_code)

        diffs = {
            "backend/src/main.py": _unified_diff(current_main, new_main, "backend/src/main.py"),
            "backend/src/backend_models.py": _unified_diff(current_models, new_models, "backend/src/backend_models.py"),
            "frontend/src/App.tsx": _unified_diff(current_app_tsx, new_app_tsx, "frontend/src/App.tsx"),
            "frontend/src/api.ts": _unified_diff(current_api_ts, new_api_ts, "frontend/src/api.ts"),
            "backend/tests/test_api.py": _unified_diff(current_tests, new_tests, "backend/tests/test_api.py"),
        }
        diffs = {k: v for k, v in diffs.items() if v}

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

        def write_workspace(
            m_py: str,
            mod_py: str,
            tsx: str,
            ts_api: str,
            t_py: str,
        ) -> list[str]:
            backend_src.mkdir(parents=True, exist_ok=True)
            backend_tests.mkdir(parents=True, exist_ok=True)
            frontend_src.mkdir(parents=True, exist_ok=True)
            (backend_src / "main.py").write_text(m_py, encoding="utf-8")
            (backend_src / "backend_models.py").write_text(mod_py, encoding="utf-8")
            (backend_src / "models.py").write_text(mod_py, encoding="utf-8")
            (frontend_src / "App.tsx").write_text(tsx, encoding="utf-8")
            (frontend_src / "api.ts").write_text(ts_api, encoding="utf-8")
            (backend_tests / "test_api.py").write_text(t_py, encoding="utf-8")
            return [
                "backend/src/main.py",
                "backend/src/backend_models.py",
                "backend/src/models.py",
                "frontend/src/App.tsx",
                "frontend/src/api.ts",
                "backend/tests/test_api.py",
            ]

        written = write_workspace(new_main, new_models, new_app_tsx, new_api_ts, new_tests)

        # Write chained Alembic revision if migration SQL was produced or migrations/ exists
        migration_rel: str | None = None
        versions_dir = root / "backend" / "migrations" / "versions"
        if plan.migration_upgrade_sql.strip() or versions_dir.parent.is_dir():
            versions_dir.mkdir(parents=True, exist_ok=True)
            down_rev = _find_latest_revision(versions_dir)
            rev_seed = f"{feature_request}:{datetime.datetime.now(datetime.UTC).isoformat()}"
            rev_id = hashlib.sha256(rev_seed.encode("utf-8")).hexdigest()[:12]
            slug = _safe_slug(plan.migration_slug)
            mig_path = versions_dir / f"{rev_id}_{slug}.py"
            mig_path.write_text(
                render_alembic_revision(
                    revision_id=rev_id,
                    down_revision=down_rev,
                    summary=plan.summary or feature_request,
                    upgrade_sql=plan.migration_upgrade_sql,
                    downgrade_sql=plan.migration_downgrade_sql,
                ),
                encoding="utf-8",
            )
            migration_rel = str(mig_path.relative_to(root)).replace("\\", "/")
            written.append(migration_rel)

        test_run: TestRunResult | None = None
        healing_cycles = 0
        passed = True

        if self.run_tests:
            test_run = qa_runner.run_generated_tests(
                root / "backend",
                timeout_s=self.test_timeout_s,
                sandbox=self.sandbox,
            )
            passed = test_run.passed

            while not passed and healing_cycles < self.max_healing_cycles:
                healing_cycles += 1
                diagnosis = healer.diagnose_failure(
                    error_message=f"Evolution pytest suite failed: {test_run.summary}",
                    stack_trace=test_run.output_tail[-3000:],
                    context_snippet=new_main[:1200],
                )
                heal_prompt = f"""Fix the failing Day-2 feature evolution for: {feature_request}

Root cause: {diagnosis.root_cause}
Suggested fix: {diagnosis.suggested_fix}
Pytest output:
{test_run.output_tail[-2500:]}

Current `backend_models.py`:
```python
{new_models[:5000]}
```

Current `main.py`:
```python
{new_main[:6000]}
```

Current `test_api.py`:
```python
{new_tests[:4000]}
```

{BACKEND_LAYOUT_RULES}
"""
                healed = budgeted.structured(heal_prompt, EvolutionPlan, system_instruction=system)
                new_main = normalize_python(healed.backend_main_py)
                new_models = normalize_python(healed.backend_models_py)
                new_app_tsx = normalize_source(healed.frontend_app_tsx)
                new_api_ts = normalize_source(healed.frontend_api_client_ts)
                new_tests = normalize_python(healed.test_suite_code)
                write_workspace(new_main, new_models, new_app_tsx, new_api_ts, new_tests)
                test_run = qa_runner.run_generated_tests(
                    root / "backend",
                    timeout_s=self.test_timeout_s,
                    sandbox=self.sandbox,
                )
                passed = test_run.passed

        event_bus.emit(
            AgentEvent(
                EventType.RUN_COMPLETED,
                "App Evolver",
                f"Evolution {'PASSED' if passed else 'FAILED'} ({len(written)} files, {healing_cycles} healing cycles).",
            )
        )

        return EvolutionResult(
            app_dir=str(root),
            feature_request=feature_request,
            summary=plan.summary,
            dry_run=False,
            files_written=written,
            migration_file=migration_rel,
            diffs=diffs,
            test_run=test_run,
            healing_cycles=healing_cycles,
            passed=passed,
            cost_usd=context.accumulated_cost_usd,
        )
