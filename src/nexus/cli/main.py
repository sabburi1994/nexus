"""Nexus CLI: Developer tools for scaffolding apps and testing Google Cloud Vertex AI."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any

from nexus import __version__
from nexus.ai.client import GeminiClient, find_gcp_project, get_gcp_access_token
from nexus.teams.it_pack.platform_templates import (
    python_package_name,
    render_alembic_files,
    render_auth_module,
    render_backend_pyproject,
    render_backend_requirements,
    render_dockerfile,
    render_dockerignore,
    render_github_actions_ci,
)


def check_ai_cmd(
    model: str | None = "gemini-3.8-flash",
    project: str | None = None,
    provider_name: str = "vertex",
    base_url: str | None = None,
) -> int:
    """Verify connectivity to the configured AI model provider (Vertex AI, Gemini, OpenAI, Anthropic, Ollama, Mock)."""
    normalized = provider_name.strip().lower()
    if normalized != "vertex":
        from nexus.providers.factory import create_provider

        print(f"--- Checking Nexus AI Connection ---\nProvider: {normalized}\nModel: {model or '(provider default)'}")
        if base_url:
            print(f"Base URL: {base_url}")
        try:
            provider = create_provider(normalized, model=model, base_url=base_url)
            provider_resp = provider.generate("Hello from Nexus Framework. Reply with OK in one short sentence.")
            print(f"SUCCESS: Provider '{provider.name}' responded!")
            print(f'"{provider_resp.text}"')
            print(
                f"Usage: {provider_resp.input_tokens} input tokens, {provider_resp.output_tokens} output tokens. "
                f"Cost: ${provider_resp.cost_usd:.6f} USD"
            )
            return 0
        except Exception as exc:
            print(f"FAIL: Call to provider '{normalized}' failed: {exc}")
            return 1

    resolved_model = model or "gemini-3.8-flash"
    project_id = project or find_gcp_project()
    token = get_gcp_access_token()

    print(f"--- Checking Nexus AI Connection ---\nProject: {project_id}\nModel: {resolved_model}")

    if not token and not os.getenv("GEMINI_API_KEY"):
        print("FAIL: No GCP OAuth access token or GEMINI_API_KEY available.")
        print("Hint: Run 'gcloud auth application-default login' or configure IAM service account.")
        return 1

    if token:
        print("Acquired GCP bearer token (cached).")

    try:
        client = GeminiClient(project_id=project_id, default_model=resolved_model)
        start_msg = "Hello from Nexus Framework. Confirm you are Gemini 3.8 Flash in one sentence."
        resp = client.generate(start_msg)
        print("SUCCESS: Vertex AI responded!")
        print(f'"{resp.text}"')
        print(
            f"Usage: {resp.input_tokens} input tokens, {resp.output_tokens} output tokens. Cost: ${resp.cost_usd:.6f} USD"
        )
        return 0
    except Exception as exc:
        print(f"FAIL: Call to Vertex AI failed: {exc}")
        return 1


def run_doctor_cmd(
    provider_name: str = "vertex",
    model: str | None = None,
    base_url: str | None = None,
) -> int:
    """Run diagnostics on environment, SDKs, tools, and AI provider connectivity."""
    import shutil
    import subprocess

    from nexus import __version__

    normalized = provider_name.strip().lower()
    print(f"=== Nexus Framework Doctor (v{__version__}) ===\n")
    all_ok = True

    # 1. Python runtime
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        print(f"  [PASS] Python Runtime: v{py_ver} ({sys.executable})")
    else:
        print(f"  [FAIL] Python Runtime: v{py_ver} (Requires Python >= 3.11)")
        all_ok = False

    # 2. Node & npm
    node_bin = shutil.which("node")
    if node_bin:
        try:
            node_ver = subprocess.check_output([node_bin, "--version"], text=True).strip()
            print(f"  [PASS] Node.js Runtime: {node_ver} ({node_bin})")
        except Exception:
            print(f"  [WARN] Node.js Runtime: Installed at {node_bin}")
    else:
        print("  [WARN] Node.js Runtime: Not found in PATH (needed for TypeScript/React build)")

    # 3. Terraform
    tf_bin = shutil.which("terraform")
    if tf_bin:
        try:
            tf_ver = subprocess.check_output([tf_bin, "version"], text=True).splitlines()[0]
            print(f"  [PASS] Terraform CLI: {tf_ver} ({tf_bin})")
        except Exception:
            print(f"  [PASS] Terraform CLI: Installed at {tf_bin}")
    else:
        print("  [INFO] Terraform CLI: Not found in PATH (DevOps agent can generate IaC without local CLI)")

    # 4. Docker (optional for sandboxed test execution)
    docker_bin = shutil.which("docker")
    if docker_bin:
        print(f"  [PASS] Docker CLI: Found at {docker_bin} (enables --sandbox docker)")
    else:
        print("  [INFO] Docker CLI: Not found in PATH (optional; needed only for --sandbox docker)")

    # 5. Provider auth & connectivity
    if normalized == "vertex":
        project_id = find_gcp_project()
        token = get_gcp_access_token()
        if token:
            print(
                f"  [PASS] Google Cloud ADC: Authenticated (Project: {project_id or 'not set; export GCP_PROJECT_ID'})"
            )
        elif os.getenv("GEMINI_API_KEY"):
            print("  [PASS] Gemini API Key: Configured in environment")
        else:
            print("  [FAIL] Google Cloud Auth: No ADC token or GEMINI_API_KEY found")
            all_ok = False

        try:
            client = GeminiClient(project_id=project_id, default_model=model or "gemini-3.8-flash")
            resp = client.generate("Ping")
            print(
                f"  [PASS] Vertex AI Connectivity: {resp.model} operational (Latency: low, Cost: ${resp.cost_usd:.6f})"
            )
        except Exception as e:
            print(f"  [FAIL] Vertex AI Connectivity: {e}")
            all_ok = False
    else:
        from nexus.providers.factory import create_provider

        try:
            provider = create_provider(normalized, model=model, base_url=base_url)
            provider_resp = provider.generate("Ping")
            print(
                f"  [PASS] Provider Connectivity ({provider.name}): {provider_resp.model} operational "
                f"(Cost: ${provider_resp.cost_usd:.6f})"
            )
        except Exception as e:
            print(f"  [FAIL] Provider Connectivity ({normalized}): {e}")
            all_ok = False

    # 6. Monorepo packages status
    packages_dir = Path(__file__).resolve().parent.parent.parent.parent / "packages"
    if packages_dir.exists():
        pkgs = [p.name for p in packages_dir.iterdir() if p.is_dir()]
        print(f"  [PASS] Monorepo Packages: Found {len(pkgs)} packages ({', '.join(pkgs)})")
    else:
        print("  [INFO] Monorepo Packages: Standalone framework install")

    print(
        f"\nResult: {'ALL CHECKS PASSED - Ready to build autonomous agents!' if all_ok else 'SOME CHECKS REQUIRE ATTENTION'}"
    )
    return 0 if all_ok else 1


_APP_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")


def _scaffold_main_py(app_name: str, *, package: str = "", with_auth: bool = False) -> str:
    auth_import = f"\nfrom {package}.auth import CurrentUser" if with_auth else ""
    auth_route = (
        """

@app.get("/api/auth/me")
def current_user(user: CurrentUser) -> dict[str, str]:
    return {"sub": user.sub, "scope": user.scope}
"""
        if with_auth
        else ""
    )
    return (
        f'''"""{app_name} service entry point."""

from functools import lru_cache

from fastapi import Depends
from nexus.ai import GeminiClient
from nexus.api import create_nexus_app{auth_import}

app = create_nexus_app(
    title="{app_name}",
    description="{app_name} service powered by the Nexus Framework",
)


@lru_cache(maxsize=1)
def get_ai_client() -> GeminiClient:
    """Create the Gemini client on first use, not at import time."""
    return GeminiClient()


@app.get("/api/ai/ask")
def ask_ai(prompt: str, ai_client: GeminiClient = Depends(get_ai_client)) -> dict[str, str]:
    resp = ai_client.generate(prompt)
    return {{"response": resp.text, "model": resp.model}}
'''
        + auth_route
    )


def _scaffold_auth_test_py(package: str) -> str:
    return f'''"""Bearer auth starter tests."""

import pytest
from fastapi.testclient import TestClient

from {package}.auth import create_access_token
from {package}.main import app

TEST_SECRET = "test-secret-key-at-least-32-characters-long"


def test_auth_me_requires_valid_bearer_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_SECRET", TEST_SECRET)
    with TestClient(app) as client:
        assert client.get("/api/auth/me").status_code == 401
        assert client.get("/api/auth/me", headers={{"Authorization": "Bearer bad.token.sig"}}).status_code == 401

        expired = create_access_token("alice", secret=TEST_SECRET, ttl_seconds=-10)
        assert client.get("/api/auth/me", headers={{"Authorization": f"Bearer {{expired}}"}}).status_code == 401

        token = create_access_token("alice", secret=TEST_SECRET, scope="admin")
        ok = client.get("/api/auth/me", headers={{"Authorization": f"Bearer {{token}}"}})
    assert ok.status_code == 200
    assert ok.json() == {{"sub": "alice", "scope": "admin"}}
'''


_SCAFFOLD_MODELS_PY = '''"""Database tables. Alembic compares the classes in this file with the database.

class Note(NexusEntity):
    __tablename__ = "notes"
    text: Mapped[str]
"""

from nexus.db import Base, NexusEntity

__all__ = ["Base", "NexusEntity"]
'''


def _scaffold_test_py(app_name: str, package: str) -> str:
    return f'''"""Smoke tests for the {app_name} service (no model calls)."""

from fastapi.testclient import TestClient

from {package}.main import app, get_ai_client


class _FakeResponse:
    text = "pong"
    model = "fake-model"


class _FakeClient:
    def generate(self, prompt: str) -> _FakeResponse:
        return _FakeResponse()


def test_health() -> None:
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_ask_uses_the_ai_client() -> None:
    app.dependency_overrides[get_ai_client] = _FakeClient
    try:
        with TestClient(app) as client:
            resp = client.get("/api/ai/ask", params={{"prompt": "ping"}})
    finally:
        app.dependency_overrides.clear()
    assert resp.status_code == 200
    assert resp.json() == {{"response": "pong", "model": "fake-model"}}
'''


def scaffold_new_app(
    app_name: str,
    output_dir: Path,
    *,
    with_migrations: bool = False,
    with_auth: bool = False,
    with_ci: bool = False,
) -> Path:
    """Scaffold a new microservice/app powered by the Nexus Framework.

    ``app_name`` becomes the directory name; it must start with a letter and contain only
    letters, digits, ``_`` and ``-`` (at most 40 characters). The Python package is the
    lower case name with ``-`` replaced by ``_``. The container files come from the same
    templates as the IT squad's generated backends.
    """
    if not _APP_NAME.match(app_name):
        raise ValueError(
            f"Invalid app name {app_name!r}: start with a letter and use only letters, digits, '_' "
            "and '-' (at most 40 characters)."
        )
    target = output_dir / app_name
    if target.exists():
        raise FileExistsError(f"Target path {target} already exists.")

    package = python_package_name(app_name)
    print(f"Scaffolding new Nexus application: {app_name}...")

    (target / "src" / package).mkdir(parents=True)
    (target / "tests").mkdir()

    files = {
        "pyproject.toml": render_backend_pyproject(
            app_name, app_name, wheel_package=package, include_migrations=with_migrations
        ),
        "requirements.txt": render_backend_requirements(include_migrations=with_migrations),
        "Dockerfile": render_dockerfile(f"{package}.main:app"),
        ".dockerignore": render_dockerignore(),
        f"src/{package}/__init__.py": "",
        f"src/{package}/main.py": _scaffold_main_py(app_name, package=package, with_auth=with_auth),
        "tests/test_main.py": _scaffold_test_py(app_name, package),
    }
    if with_migrations:
        files.update(render_alembic_files(f"{package}.models"))
        files[f"src/{package}/models.py"] = _SCAFFOLD_MODELS_PY
    if with_auth:
        files[f"src/{package}/auth.py"] = render_auth_module()
        files["tests/test_auth.py"] = _scaffold_auth_test_py(package)
    if with_ci:
        files[".github/workflows/ci.yml"] = render_github_actions_ci(app_name, include_frontend=False)

    for rel, content in files.items():
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")

    print(f"Application created successfully at {target}!")
    print(f"  cd {target}")
    print('  pip install -e ".[dev]" && pytest')
    return target


def build_mcp_server(workspace_root: Path | None = None) -> Any:
    """Build and configure the embedded Nexus MCP Server with tools, resources, and prompts."""
    import json

    from nexus.brownfield import AstDependencyMapper, BrownfieldRefactorer, CodebaseAuditor
    from nexus.dashboard.telemetry import event_bus
    from nexus.metrics.roi import RoiCalculator
    from nexus.orchestrator.mcp import McpPrompt, McpPromptArgument, McpResource, NexusMcpServer
    from nexus.security import GuardrailManager, check_prompt_injection, sanitize_text
    from nexus.tools.base import Tool, ToolPermission

    root = (workspace_root or Path.cwd()).resolve()
    server = NexusMcpServer(name="nexus-mcp", version=__version__)

    def check_ai_tool(model: str = "gemini-3.8-flash") -> dict[str, str]:
        """Check Vertex AI / Gemini 3.8 connectivity."""
        client = GeminiClient(default_model=model)
        res = client.generate("Ping")
        return {"status": "ok", "response": res.text, "model": res.model}

    def audit_repo_tool(path: str = ".") -> dict[str, Any]:
        """Run CodebaseAuditor security and test health checks on an existing directory."""
        report = CodebaseAuditor(path).run_audit()
        return report.model_dump()

    def blast_radius_tool(target: str, path: str = ".") -> dict[str, Any]:
        """Compute full-stack (Python + TypeScript) AST dependents and impacted tests for a target module."""
        mapper = AstDependencyMapper(path)
        mapper.scan_codebase()
        return mapper.compute_blast_radius(target).model_dump()

    def plan_refactor_tool(task: str, target: str = "src/main.py", path: str = ".") -> dict[str, Any]:
        """Compute blast radius and dry-run surgical refactor plan without modifying disk."""
        plan = BrownfieldRefactorer(path).plan_refactor(task, primary_target=target)
        return plan.model_dump()

    def guardrail_tool(text: str) -> dict[str, Any]:
        """Check prompt injection risk and sanitize leaked credentials or PII."""
        inj = check_prompt_injection(text)
        sanitized = sanitize_text(text)
        if inj.is_safe:
            GuardrailManager().inspect_input(sanitized)
        return {
            "is_safe": inj.is_safe,
            "matched_pattern": inj.matched_pattern,
            "sanitized_text": sanitized,
        }

    def roi_tool(path: str = ".", hourly_rate: float = 85.0) -> dict[str, Any]:
        """Calculate DORA velocity and engineering ROI metrics for a repository."""
        report = RoiCalculator(hourly_rate=hourly_rate).calculate_from_codebase(path)
        return report.model_dump()

    server.register_tool(Tool(fn=check_ai_tool, name="nexus_check_ai", permission=ToolPermission.READ_ONLY))
    server.register_tool(Tool(fn=audit_repo_tool, name="nexus_audit", permission=ToolPermission.READ_ONLY))
    server.register_tool(Tool(fn=blast_radius_tool, name="nexus_blast_radius", permission=ToolPermission.READ_ONLY))
    server.register_tool(Tool(fn=plan_refactor_tool, name="nexus_plan_refactor", permission=ToolPermission.READ_ONLY))
    server.register_tool(Tool(fn=guardrail_tool, name="nexus_guardrail", permission=ToolPermission.READ_ONLY))
    server.register_tool(Tool(fn=roi_tool, name="nexus_roi", permission=ToolPermission.READ_ONLY))

    # MCP Resources (read-only workspace & telemetry snapshots)
    server.register_resource(
        McpResource(
            uri="nexus://status",
            name="Nexus Server Status",
            description="Framework version, registered tools, and workspace root.",
            mime_type="application/json",
            reader=lambda: json.dumps(
                {
                    "framework_version": __version__,
                    "workspace": str(root),
                    "tools": sorted(server.tools.keys()),
                },
                indent=2,
            ),
        )
    )
    server.register_resource(
        McpResource(
            uri="nexus://telemetry/events",
            name="Recent Telemetry Events",
            description="Latest agent squad telemetry events emitted in this process.",
            mime_type="application/json",
            reader=lambda: json.dumps(event_bus.get_history(50), indent=2),
        )
    )
    server.register_resource(
        McpResource(
            uri="nexus://workspace/architecture",
            name="Workspace Architecture Doc",
            description="Reads docs/ARCHITECTURE.md from the active workspace if present.",
            mime_type="text/markdown",
            reader=lambda: (
                (root / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
                if (root / "docs" / "ARCHITECTURE.md").is_file()
                else "# Architecture\n\nNo docs/ARCHITECTURE.md found in this workspace."
            ),
        )
    )
    server.register_resource(
        McpResource(
            uri="nexus://workspace/graph",
            name="Full-Stack Dependency Graph Summary",
            description="Summary of Python and TypeScript/JS files and symbols indexed in the workspace.",
            mime_type="application/json",
            reader=lambda: json.dumps(AstDependencyMapper(root).scan_codebase(), indent=2),
        )
    )

    # MCP Prompts (guided workflows)
    server.register_prompt(
        McpPrompt(
            name="nexus_security_audit",
            description="Run a structured security, guardrail, and test-health audit of a repository.",
            arguments=(McpPromptArgument(name="path", description="Repository path to audit", required=False),),
            renderer=lambda args: [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Run `nexus_audit` on `{args.get('path', '.')}` and summarize all CRITICAL/HIGH findings, "
                            "missing AI guardrails, and test coverage gaps with concrete remediation steps."
                        ),
                    },
                }
            ],
        )
    )
    server.register_prompt(
        McpPrompt(
            name="nexus_safe_refactor",
            description="Analyze full-stack blast radius and synthesize a dry-run surgical refactor plan.",
            arguments=(
                McpPromptArgument(name="task", description="Refactoring goal", required=True),
                McpPromptArgument(name="target", description="Primary file path to modify", required=True),
            ),
            renderer=lambda args: [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"First call `nexus_blast_radius` for `{args.get('target', 'src/main.py')}` to map impacted "
                            "Python modules, FastAPI routes, TypeScript callers, and tests. Then call "
                            f"`nexus_plan_refactor` for task: {args.get('task', 'refactor target safely')}."
                        ),
                    },
                }
            ],
        )
    )
    server.register_prompt(
        McpPrompt(
            name="nexus_feature_evolution",
            description="Plan a Day-2 full-stack feature addition with Alembic migration and regression tests.",
            arguments=(McpPromptArgument(name="feature", description="Feature description", required=True),),
            renderer=lambda args: [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Plan a Day-2 evolution for feature: {args.get('feature', '')}. "
                            "Inspect `nexus://workspace/architecture` and `nexus://workspace/graph`, "
                            "identify schema, API, UI, and test impacts, and propose a safe migration."
                        ),
                    },
                }
            ],
        )
    )
    return server


def run_mcp_server(
    transport: str = "stdio", host: str = "127.0.0.1", port: int = 8765, allow_remote: bool = False
) -> None:
    """Run the embedded Model Context Protocol (MCP) server over stdio or Streamable HTTP."""
    server = build_mcp_server()
    if transport == "http":
        from nexus.api.local_guard import require_loopback

        try:
            require_loopback(host, allow_remote=allow_remote)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"--- Nexus MCP Server (Streamable HTTP) listening on http://{host}:{port}/mcp ---")
        server.run_http(host=host, port=port, allow_remote=allow_remote)
    else:
        server.run_stdio()


def parse_role_models(
    specs: list[str] | None,
    *,
    default_base_url: str | None = None,
) -> dict[str, Any]:
    """Parse repeatable ``--role-model role=provider[:model]`` flags into provider instances."""
    if not specs:
        return {}
    from nexus.providers.factory import create_provider
    from nexus.teams.it_pack.team import VALID_ROLE_NAMES

    mapping: dict[str, Any] = {}
    for raw in specs:
        if "=" not in raw:
            raise ValueError(f"Invalid --role-model {raw!r}: expected 'role=provider' or 'role=provider:model'.")
        role, target = raw.split("=", 1)
        role = role.strip().lower()
        if role not in VALID_ROLE_NAMES:
            raise ValueError(f"Unknown role {role!r} in --role-model. Valid roles: {', '.join(VALID_ROLE_NAMES)}.")
        if ":" in target:
            prov_name, model_id = target.split(":", 1)
        else:
            prov_name, model_id = target, None
        mapping[role] = create_provider(
            prov_name.strip(),
            model=model_id.strip() if model_id else None,
            base_url=default_base_url,
        )
    return mapping


def dream_cmd(
    idea: str,
    output_dir: Path,
    run_tests: bool = True,
    max_budget_usd: float | None = None,
    test_timeout_s: float | None = None,
    provider_name: str = "vertex",
    model: str | None = None,
    base_url: str | None = None,
    with_auth: bool = False,
    with_ci: bool = False,
    target_cloud: str = "gcp",
    check_frontend: bool = False,
    sandbox: str = "none",
    role_models: list[str] | None = None,
    checkpoint_dir: Path | None = None,
    resume_from: str | None = None,
    parallel_stages: bool = True,
) -> None:
    """Run the Nexus Core IT Pack to convert an idea into a complete software project."""
    from nexus.providers.factory import create_provider
    from nexus.qa.runner import DEFAULT_TEST_TIMEOUT_S, SandboxMode
    from nexus.teams.it_pack.team import DEFAULT_SQUAD_BUDGET_USD, NexusITTeam

    provider = create_provider(provider_name, model=model, base_url=base_url)
    role_providers = parse_role_models(role_models, default_base_url=base_url)
    sandbox_mode: SandboxMode = "docker" if sandbox == "docker" else "none"

    print("--- Nexus Core IT Squad Activated ---")
    print(f'Goal: "{idea}"')
    print(f"Provider: {provider.name}" + (f" ({model})" if model else ""))
    if role_providers:
        print("Role overrides: " + ", ".join(f"{r}={p.name}" for r, p in role_providers.items()))
    print("Assignees: Business Analyst, Solution Architect, Data Architect, UI/UX Designer, Full-Stack, DevOps, QA\n")

    team = NexusITTeam(
        provider=provider,
        max_budget_usd=DEFAULT_SQUAD_BUDGET_USD if max_budget_usd is None else max_budget_usd,
        run_generated_tests=run_tests,
        test_timeout_s=DEFAULT_TEST_TIMEOUT_S if test_timeout_s is None else test_timeout_s,
        include_auth=with_auth,
        role_providers=role_providers or None,
        sandbox=sandbox_mode,
        check_frontend=check_frontend,
        include_ci=with_ci,
        parallel_stages=parallel_stages,
    )
    project = team.build_from_idea(
        idea,
        target_cloud=target_cloud,
        output_dir=output_dir,
        checkpoint_dir=checkpoint_dir,
        resume_from=resume_from,
    )

    print("\n=== Project Delivered! ===")
    print(f"App: {project.proposal.title} ({project.proposal.app_name})")
    print(f"Tagline: {project.proposal.tagline}")
    print(f"Output Directory: {project.output_path}")
    print(f"Stories: {len(project.proposal.user_stories)} user stories defined")
    print(f"Cloud Target: {project.devops.cloud_target.upper()} ({project.solution.compute_pattern})")
    print(f"Data Schema: {project.data_architecture.database_engine} ({len(project.data_architecture.tables)} tables)")
    print(f"UI Component: {project.ui.component_name}.tsx")
    tests = project.test_run.summary if project.test_run is not None else "generated tests not executed"
    print(f"QA Gate: {'PASS' if project.qa_passed else 'FAIL'} ({tests})")
    if project.frontend_run is not None:
        print(f"Frontend Gate: {'PASS' if project.frontend_run.passed else 'FAIL'} ({project.frontend_run.summary})")
    if project.checkpoint_path:
        print(f"Checkpoint: {project.checkpoint_path}")
    print(f"Model spend: ${project.cost_usd:.4f} of ${project.budget_usd:.2f} budget")

    tests_failed = project.test_run is not None and not project.qa_passed
    frontend_failed = project.frontend_run is not None and not project.frontend_run.passed
    if tests_failed or frontend_failed:
        raise SystemExit(1)


def evolve_cmd(
    feature: str,
    app_dir: Path,
    *,
    provider_name: str = "vertex",
    model: str | None = None,
    base_url: str | None = None,
    dry_run: bool = False,
    run_tests: bool = True,
    max_budget_usd: float | None = None,
    sandbox: str = "none",
) -> int:
    """Evolve an existing Nexus application workspace with a Day-2 feature + Alembic migration."""
    from nexus.providers.factory import create_provider
    from nexus.qa.runner import SandboxMode
    from nexus.teams.it_pack.evolver import DEFAULT_EVOLVE_BUDGET_USD, AppEvolver, EvolveRefusedError

    provider = create_provider(provider_name, model=model, base_url=base_url)
    sandbox_mode: SandboxMode = "docker" if sandbox == "docker" else "none"
    evolver = AppEvolver(
        provider=provider,
        max_budget_usd=DEFAULT_EVOLVE_BUDGET_USD if max_budget_usd is None else max_budget_usd,
        run_tests=run_tests,
        sandbox=sandbox_mode,
    )
    try:
        res = evolver.evolve(app_dir, feature, dry_run=dry_run)
    except EvolveRefusedError as exc:
        print(f"Not evolved: {exc}")
        return 1
    outcome = "DRY-RUN" if dry_run else "FAILED, ORIGINAL FILES RESTORED" if res.restored else "APPLIED"
    print(f"--- Nexus Day-2 Evolution ({outcome}) ---")
    print(f"Workspace : {res.app_dir}")
    print(f"Summary   : {res.summary}")
    if dry_run:
        print(f"Changed   : {len(res.diffs)} files")
        for rel, diff in res.diffs.items():
            print(f"\n--- {rel} ---\n{diff[:1200]}")
    else:
        if res.restored:
            print(f"Rejected  : {res.rejected_dir}")
        else:
            print(f"Written   : {', '.join(res.files_written)}")
        if res.backup_dir:
            print(f"Backup    : {res.backup_dir}")
        if res.edited_dir:
            print(f"Your edits: {res.edited_dir} (saved during the run and replaced by it)")
        if res.migration_file:
            print(f"Migration : {res.migration_file}")
        if res.test_run is not None:
            print(f"Tests     : {res.test_run.summary} (healing cycles: {res.healing_cycles})")
    print(f"Spend     : ${res.cost_usd:.4f} USD")
    return 0 if res.passed else 1


def run_dashboard_cmd(
    host: str = "127.0.0.1", port: int = 8000, open_browser: bool = True, allow_remote: bool = False
) -> None:
    """Launch the Nexus Visualizer localhost dashboard."""
    import webbrowser

    import uvicorn

    from nexus.api.local_guard import require_loopback
    from nexus.dashboard.server import create_dashboard_app

    try:
        require_loopback(host, allow_remote=allow_remote)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    app = create_dashboard_app(allow_remote=allow_remote)
    shown_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    url = f"http://{shown_host}:{port}/?token={app.state.dashboard_token}"
    print("--- Nexus Agent Visualizer Starting ---")
    print(f"Dashboard (keep this link private): {url}")
    print("Press CTRL+C to stop the dashboard.\n")

    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="info",
    )


def audit_cmd(path: Path, output_json: bool = False) -> int:
    """Run comprehensive security and architectural audit."""
    from nexus.brownfield.auditor import CodebaseAuditor

    auditor = CodebaseAuditor(path)
    report = auditor.run_audit()

    if output_json:
        print(report.model_dump_json(indent=2))
        return 0

    print("================================================================================")
    print(f"             NEXUS CODEBASE AUDIT REPORT: {report.project_name}")
    print("================================================================================")
    print(f"  Target Root      : {report.root_path}")
    print(f"  Health Score     : {report.health_score}/100")
    print(f"  Files Analyzed   : {report.total_files} files")
    print(f"  Routes Detected  : {report.total_routes_detected}")
    print(f"  Test Files Found : {report.total_tests_detected}")
    print("--------------------------------------------------------------------------------")
    if not report.findings:
        print("  [PASS] No security vulnerabilities or architecture violations detected.")
    else:
        print(f"  Findings ({len(report.findings)} issues detected):")
        for f in report.findings:
            print(f"  * [{f.severity}] {f.category} in {f.file_path}:{f.line_number}")
            print(f"    Issue: {f.description}")
            print(f"    Fix  : {f.remediation}")
    print("================================================================================")
    return 1 if any(f.severity == "CRITICAL" for f in report.findings) else 0


def refactor_cmd(task: str, path: Path, target: str | None = None, apply_patches: bool = False) -> int:
    """Analyze blast radius and generate surgical refactor plan."""
    from nexus.brownfield.refactor import BrownfieldRefactorer

    refactorer = BrownfieldRefactorer(path)
    print("--- Nexus Brownfield Refactoring ---")
    print(f"Task: {task}")
    if target:
        print(f"Primary Target: {target}")

    plan = refactorer.plan_refactor(task, primary_target=target)
    blast = plan.blast_radius

    print(f"\n[BLAST RADIUS ANALYSIS: {blast.risk_tier} RISK]")
    print(f"  Target                : {blast.target}")
    print(
        f"  Direct Dependents     : {len(blast.direct_dependents)} files ({', '.join(blast.direct_dependents[:3]) if blast.direct_dependents else 'None'})"
    )
    print(f"  Indirect Dependents   : {len(blast.indirect_dependents)} files")
    print(f"  Impacted API Routes   : {len(blast.affected_routes)}")
    print(f"  Impacted Test Suites  : {len(blast.affected_tests)}")

    print("\n[REFACTOR PLAN]")
    print(f"  Verification Strategy : {plan.verification_strategy}")
    print(f"  Estimated Risk        : {plan.estimated_risk}")
    print(f"  Patches Synthesized   : {len(plan.patches)} files")
    for patch in plan.patches:
        print(f"    - [{patch.change_type.upper()}] {patch.file_path}")

    if apply_patches and plan.patches:
        for patch in plan.patches:
            dest = path / patch.file_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(patch.diff_or_content, encoding="utf-8")
        print("\n[SUCCESS] Surgical patches applied to disk.")
    elif not apply_patches and plan.patches:
        print("\n[INFO] Dry-run complete. Run with --apply to apply patches.")
    return 0


def metrics_cmd(path: Path, hourly_rate: float = 85.0, output_json: bool = False) -> int:
    """Calculate enterprise ROI and DORA velocity telemetry."""
    from nexus.metrics.roi import RoiCalculator

    calculator = RoiCalculator(hourly_rate=hourly_rate)
    report = calculator.calculate_from_codebase(path)

    if output_json:
        print(report.model_dump_json(indent=2))
    else:
        print(calculator.format_cli_summary(report))
    return 0


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        prog="nexus",
        description="Nexus Platform Framework: Scaffolding, AI verification, and cloud tools.",
    )
    parser.add_argument("--version", action="version", version=f"Nexus Framework v{__version__}")
    subparsers = parser.add_subparsers(dest="command")

    # check-ai
    ai_parser = subparsers.add_parser("check-ai", help="Verify AI model provider connectivity.")
    ai_parser.add_argument(
        "--provider",
        default="vertex",
        help="Model provider: vertex, gemini, openai, anthropic, ollama, or mock (default: vertex)",
    )
    ai_parser.add_argument("--model", default=None, help="Model ID override")
    ai_parser.add_argument("--project", default=None, help="GCP Project ID (vertex)")
    ai_parser.add_argument("--base-url", default=None, help="Custom API base URL (ollama, vLLM, gateways)")

    # new
    new_parser = subparsers.add_parser("new", help="Scaffold a new Nexus application.")
    new_parser.add_argument("name", help="Name of application to scaffold")
    new_parser.add_argument("--output-dir", default=".", help="Directory where app will be created")
    new_parser.add_argument("--with-migrations", action="store_true", help="Include Alembic migration scaffold")
    new_parser.add_argument("--with-auth", action="store_true", help="Include HS256 bearer auth starter and tests")
    new_parser.add_argument("--with-ci", action="store_true", help="Include GitHub Actions CI workflow")

    # mcp
    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Start embedded Model Context Protocol (MCP) server for Claude Code & Cursor.",
    )
    mcp_parser.add_argument(
        "--transport",
        choices=("stdio", "http"),
        default="stdio",
        help="MCP transport: stdio (default) or Streamable HTTP",
    )
    mcp_parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address (for --transport http)")
    mcp_parser.add_argument("--port", type=int, default=8765, help="HTTP port (for --transport http)")
    mcp_parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow a --host that other machines can reach",
    )

    # doctor
    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Run comprehensive health check on environment, GCP, AI providers, and tools.",
    )
    doctor_parser.add_argument(
        "--provider",
        default="vertex",
        help="Model provider to test: vertex, gemini, openai, anthropic, ollama, or mock (default: vertex)",
    )
    doctor_parser.add_argument("--model", default=None, help="Model ID override")
    doctor_parser.add_argument("--base-url", default=None, help="Custom API base URL")

    # dream
    dream_parser = subparsers.add_parser(
        "dream",
        help="Transform a user idea into a complete app via the Nexus IT Squad.",
    )
    dream_parser.add_argument("idea", help="Raw description of the app you want to build")
    dream_parser.add_argument("--output-dir", default=".", help="Directory where project will be saved")
    dream_parser.add_argument(
        "--no-run-tests",
        action="store_true",
        help="Do not execute the generated pytest suite (QA falls back to its self reported verdict)",
    )
    dream_parser.add_argument(
        "--max-budget-usd", type=float, default=None, help="Spend cap for the whole squad run (default 1.00)"
    )
    dream_parser.add_argument(
        "--test-timeout", type=float, default=None, help="Seconds allowed for one generated test run (default 120)"
    )
    dream_parser.add_argument(
        "--provider",
        default="vertex",
        help="Model provider: vertex, gemini, openai, anthropic, ollama, or mock (default: vertex)",
    )
    dream_parser.add_argument("--model", default=None, help="Override the provider's default model ID")
    dream_parser.add_argument(
        "--base-url", default=None, help="Custom API base URL (for Ollama, vLLM, OpenRouter, or proxies)"
    )
    dream_parser.add_argument(
        "--with-auth", action="store_true", help="Include HS256 bearer auth starter (backend/src/auth.py)"
    )
    dream_parser.add_argument(
        "--with-ci", action="store_true", help="Generate .github/workflows/ci.yml for the scaffolded app"
    )
    dream_parser.add_argument(
        "--cloud",
        choices=("gcp", "aws", "local"),
        default="gcp",
        help="Target deployment platform: gcp (Cloud Run), aws (App Runner), or local (Docker Compose)",
    )
    dream_parser.add_argument(
        "--check-frontend",
        action="store_true",
        help="Run tsc --noEmit + vite build in QA and self-heal frontend errors",
    )
    dream_parser.add_argument(
        "--sandbox",
        choices=("none", "docker"),
        default="none",
        help="Test execution isolation: none (host subprocess) or docker (ephemeral networkless container)",
    )
    dream_parser.add_argument(
        "--role-model",
        action="append",
        default=None,
        help="Override provider/model per role, e.g. --role-model qa=anthropic:claude-sonnet-5-6 (repeatable)",
    )
    dream_parser.add_argument(
        "--checkpoint-dir",
        default=None,
        help="Persist per-stage checkpoints to this directory for resumable runs",
    )
    dream_parser.add_argument(
        "--resume-from",
        default=None,
        help="Resume a checkpointed run from stage: proposal, solution, data_architecture, ui, fullstack, devops, qa",
    )
    dream_parser.add_argument(
        "--sequential",
        action="store_true",
        help="Disable concurrent execution of independent stages",
    )

    # evolve (Day-2 feature addition)
    evolve_parser = subparsers.add_parser(
        "evolve",
        help="Add a new feature + Alembic migration + tests to an existing Nexus workspace.",
    )
    evolve_parser.add_argument("feature", help="Natural-language description of the feature to add")
    evolve_parser.add_argument("--dir", default=".", help="Existing Nexus application directory (default: .)")
    evolve_parser.add_argument("--provider", default="vertex", help="Model provider (default: vertex)")
    evolve_parser.add_argument("--model", default=None, help="Model ID override")
    evolve_parser.add_argument("--base-url", default=None, help="Custom API base URL")
    evolve_parser.add_argument("--dry-run", action="store_true", help="Print unified diffs without writing files")
    evolve_parser.add_argument("--no-run-tests", action="store_true", help="Skip running pytest after applying changes")
    evolve_parser.add_argument("--max-budget-usd", type=float, default=None, help="Spend cap for evolution run")
    evolve_parser.add_argument(
        "--sandbox",
        choices=("none", "docker"),
        default="none",
        help="Test execution sandbox mode",
    )

    # dashboard / ui
    dash_parser = subparsers.add_parser(
        "dashboard",
        help="Launch the localhost progress visualizer & tracking dashboard.",
    )
    dash_parser.add_argument("--port", type=int, default=8000, help="Port to serve dashboard on")
    dash_parser.add_argument("--host", default="127.0.0.1", help="Host address")
    dash_parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    dash_parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow a --host that other machines can reach",
    )

    ui_parser = subparsers.add_parser("ui", help="Alias for 'nexus dashboard'.")
    ui_parser.add_argument("--port", type=int, default=8000, help="Port to serve dashboard on")
    ui_parser.add_argument("--host", default="127.0.0.1", help="Host address")
    ui_parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    ui_parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow a --host that other machines can reach",
    )

    # audit (Stage 2)
    audit_parser = subparsers.add_parser(
        "audit",
        help="Run security, architectural, and test health audit on an existing codebase.",
    )
    audit_parser.add_argument(
        "path", nargs="?", default=".", help="Root directory to audit (default: current directory)"
    )
    audit_parser.add_argument("--json", action="store_true", help="Output full JSON report")

    # refactor (Stage 2)
    refactor_parser = subparsers.add_parser(
        "refactor",
        help="Plan and execute surgical refactoring on brownfield codebases with AST blast-radius analysis.",
    )
    refactor_parser.add_argument("task", help="Refactoring task description")
    refactor_parser.add_argument("--target", default=None, help="Primary file or symbol target")
    refactor_parser.add_argument("--path", default=".", help="Codebase directory (default: current directory)")
    refactor_parser.add_argument("--apply", action="store_true", help="Apply generated patches directly to disk")

    # metrics (Stage 3)
    metrics_parser = subparsers.add_parser(
        "metrics",
        help="Calculate engineering velocity, DORA acceleration, and enterprise ROI telemetry.",
    )
    metrics_parser.add_argument("path", nargs="?", default=".", help="Target directory (default: current directory)")
    metrics_parser.add_argument(
        "--hourly-rate", type=float, default=85.0, help="Engineer hourly cost benchmark (default: $85/hr)"
    )
    metrics_parser.add_argument("--json", action="store_true", help="Output full JSON telemetry")

    args = parser.parse_args()
    if args.command == "check-ai":
        sys.exit(
            check_ai_cmd(
                model=args.model,
                project=args.project,
                provider_name=args.provider,
                base_url=args.base_url,
            )
        )
    elif args.command == "new":
        try:
            scaffold_new_app(
                args.name,
                Path(args.output_dir),
                with_migrations=args.with_migrations,
                with_auth=args.with_auth,
                with_ci=args.with_ci,
            )
        except (ValueError, FileExistsError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(2)
    elif args.command == "mcp":
        run_mcp_server(transport=args.transport, host=args.host, port=args.port, allow_remote=args.allow_remote)
    elif args.command == "doctor":
        sys.exit(run_doctor_cmd(provider_name=args.provider, model=args.model, base_url=args.base_url))
    elif args.command == "dream":
        dream_cmd(
            args.idea,
            Path(args.output_dir),
            run_tests=not args.no_run_tests,
            max_budget_usd=args.max_budget_usd,
            test_timeout_s=args.test_timeout,
            provider_name=args.provider,
            model=args.model,
            base_url=args.base_url,
            with_auth=args.with_auth,
            with_ci=args.with_ci,
            target_cloud=args.cloud,
            check_frontend=args.check_frontend,
            sandbox=args.sandbox,
            role_models=args.role_model,
            checkpoint_dir=Path(args.checkpoint_dir) if args.checkpoint_dir else None,
            resume_from=args.resume_from,
            parallel_stages=not args.sequential,
        )
    elif args.command == "evolve":
        sys.exit(
            evolve_cmd(
                args.feature,
                Path(args.dir),
                provider_name=args.provider,
                model=args.model,
                base_url=args.base_url,
                dry_run=args.dry_run,
                run_tests=not args.no_run_tests,
                max_budget_usd=args.max_budget_usd,
                sandbox=args.sandbox,
            )
        )
    elif args.command in ("dashboard", "ui"):
        run_dashboard_cmd(
            host=args.host, port=args.port, open_browser=not args.no_browser, allow_remote=args.allow_remote
        )
    elif args.command == "audit":
        sys.exit(audit_cmd(Path(args.path), output_json=args.json))
    elif args.command == "refactor":
        sys.exit(refactor_cmd(args.task, Path(args.path), target=args.target, apply_patches=args.apply))
    elif args.command == "metrics":
        sys.exit(metrics_cmd(Path(args.path), hourly_rate=args.hourly_rate, output_json=args.json))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

app = main
