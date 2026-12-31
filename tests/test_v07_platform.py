"""Comprehensive tests for Nexus v0.7.0 platform upgrades (Pillars 1-5)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from nexus.brownfield.analyzer import AstDependencyMapper
from nexus.cli.main import (
    build_mcp_server,
    check_ai_cmd,
    parse_role_models,
    run_doctor_cmd,
    scaffold_new_app,
)
from nexus.dashboard.server import create_dashboard_app
from nexus.maintenance.healing_loop import ClosedLoopHealer
from nexus.providers.base import BaseModelProvider, ModelResponse
from nexus.providers.mock import MockProvider
from nexus.qa.runner import TestRunResult, build_docker_pytest_command, run_generated_tests
from nexus.teams.it_pack import AppEvolver, NexusITTeam
from nexus.teams.it_pack import platform_templates as tpl
from nexus.teams.it_pack.ba import ProductProposal
from nexus.teams.it_pack.devops import DevopsSpecification, render_platform_files
from nexus.teams.it_pack.evolver import EvolutionPlan
from nexus.teams.it_pack.fullstack import FullStackEngineerAgent, FullStackSpecification
from nexus.teams.it_pack.qa import QaEngineerAgent, QaSpecification
from nexus.teams.it_pack.solution_architect import SolutionBlueprint


class _CountingProvider(BaseModelProvider):
    """Wraps MockProvider and records every response model name requested."""

    def __init__(self, label: str = "counting") -> None:
        self._label = label
        self._inner = MockProvider()
        self.calls: list[str] = []

    @property
    def name(self) -> str:
        return self._label

    def generate(
        self, prompt: str, system_instruction: str | None = None, model: str | None = None, temperature: float = 0.2
    ) -> ModelResponse:
        self.calls.append("generate")
        return self._inner.generate(prompt, system_instruction, model, temperature)

    def structured(
        self, prompt: str, response_model: Any, system_instruction: str | None = None, model: str | None = None
    ) -> Any:
        self.calls.append(response_model.__name__)
        return self._inner.structured(prompt, response_model, system_instruction, model)

    def converse(
        self, messages: Any, tools: Any, system_instruction: str | None = None, model: str | None = None
    ) -> ModelResponse:
        self.calls.append("converse")
        return self._inner.converse(messages, tools, system_instruction, model)


# --- Pillar 1: Pluggable CLI checks & CI scaffold ---


def test_check_ai_and_doctor_support_pluggable_mock_provider() -> None:
    assert check_ai_cmd(provider_name="mock") == 0
    assert run_doctor_cmd(provider_name="mock") == 0


def test_nexus_new_with_ci_generates_github_workflow(tmp_path: Path) -> None:
    app_dir = scaffold_new_app("ci-demo", tmp_path, with_migrations=True, with_auth=True, with_ci=True)
    ci_file = app_dir / ".github" / "workflows" / "ci.yml"
    assert ci_file.is_file()
    ci_text = ci_file.read_text(encoding="utf-8")
    assert "python -m pytest tests -q" in ci_text
    assert "alembic heads" in ci_text


# --- Pillar 2: Role routing, parallel stages, checkpoint/resume, frontend healing, Docker sandbox, AppEvolver ---


def test_role_model_routing_and_cli_parser() -> None:
    parsed = parse_role_models(["qa=mock", "fullstack=mock:custom-m"])
    assert set(parsed.keys()) == {"qa", "fullstack"}
    with pytest.raises(ValueError, match="Unknown role"):
        parse_role_models(["unknown=mock"])

    default_prov = _CountingProvider("default")
    qa_prov = _CountingProvider("qa-only")
    fs_prov = _CountingProvider("fs-only")

    team = NexusITTeam(
        provider=default_prov,
        role_providers={"qa": qa_prov, "fullstack": fs_prov},
        run_generated_tests=False,
        parallel_stages=True,
    )
    project = team.build_from_idea("Invoice reconciliation assistant", enable_self_healing=False)
    assert project.proposal.title
    assert "QaSpecification" in qa_prov.calls
    assert "QaSpecification" not in default_prov.calls
    assert "FullStackSpecification" in fs_prov.calls
    assert "FullStackSpecification" not in default_prov.calls


def test_checkpoint_and_resume_skips_completed_stages(tmp_path: Path) -> None:
    ckpt_dir = tmp_path / "ckpt"
    p1 = _CountingProvider("run1")
    team1 = NexusITTeam(provider=p1, run_generated_tests=False, parallel_stages=False)
    first = team1.build_from_idea(
        "Fleet maintenance tracker",
        output_dir=tmp_path / "out1",
        checkpoint_dir=ckpt_dir,
        enable_self_healing=False,
    )
    assert first.checkpoint_path is not None
    assert (ckpt_dir / "run_state.json").is_file()
    assert len(p1.calls) == 7

    p2 = _CountingProvider("run2")
    team2 = NexusITTeam(provider=p2, run_generated_tests=False, parallel_stages=False)
    resumed = team2.build_from_idea(
        "Fleet maintenance tracker",
        output_dir=tmp_path / "out2",
        checkpoint_dir=ckpt_dir,
        resume_from="fullstack",
        enable_self_healing=False,
    )
    assert resumed.proposal.title == first.proposal.title
    assert "ProductProposal" not in p2.calls
    assert "SolutionBlueprint" not in p2.calls
    assert "DataArchitecture" not in p2.calls
    assert "UiSpecification" not in p2.calls
    assert "FullStackSpecification" in p2.calls
    assert "QaSpecification" in p2.calls


def test_closed_loop_healer_heals_frontend_failures() -> None:
    prov = MockProvider()
    healer = ClosedLoopHealer(prov, max_healing_cycles=2)
    fs_agent = FullStackEngineerAgent(prov)
    qa_agent = QaEngineerAgent(prov)

    proposal = ProductProposal(
        app_name="fe-heal",
        title="FE Heal",
        tagline="Test frontend healing",
        target_audience="Developers",
        core_features=["Dashboard"],
        user_stories=["View metrics"],
        ui_concept="Clean dashboard",
        wireframe_preview_html="<html><body>Mock</body></html>",
    )
    solution = prov.structured("solution", SolutionBlueprint)
    fullstack = FullStackSpecification(
        backend_main_py="from nexus.api import create_nexus_app\napp = create_nexus_app()\n",
        backend_models_py="from nexus.db import NexusEntity\n",
        frontend_app_tsx="export default function App() { return <Broken />; }",
        frontend_api_client_ts="export async function listItems() { return []; }",
    )
    qa = QaSpecification(
        passed_preflight=True,
        security_verdict="PASS",
        test_suite_code="def test_ok(): assert True\n",
    )

    fe_calls = 0

    def fake_frontend_runner(_fs: FullStackSpecification) -> TestRunResult:
        nonlocal fe_calls
        fe_calls += 1
        if fe_calls == 1:
            return TestRunResult(
                executed=True,
                passed=False,
                exit_code=2,
                tests_failed=1,
                command="npx tsc --noEmit",
                output_tail="src/App.tsx(1,42): error TS2304: Cannot find name 'Broken'.",
            )
        return TestRunResult(executed=True, passed=True, exit_code=0, tests_passed=2, command="npx tsc --noEmit")

    _, _, report = healer.run_healing_loop(
        proposal=proposal,
        solution=solution,
        fullstack=fullstack,
        qa=qa,
        fullstack_agent=fs_agent,
        qa_agent=qa_agent,
        test_runner=lambda _f, _q: TestRunResult(executed=True, passed=True, exit_code=0, tests_passed=1),
        frontend_runner=fake_frontend_runner,
    )
    assert report.was_healing_required is True
    assert report.resolved is True
    assert report.total_cycles == 1
    assert report.final_frontend_run is not None
    assert report.final_frontend_run.passed is True


def test_docker_sandbox_command_hardening_and_missing_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backend = tmp_path / "backend"
    (backend / "tests").mkdir(parents=True)
    cmd = build_docker_pytest_command(backend)
    assert "--network=none" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges:true" in cmd
    assert "--read-only" in cmd
    assert "--memory=512m" in cmd
    assert "--cpus=1" in cmd
    assert any(arg.endswith(":/workspace:ro") for arg in cmd)

    monkeypatch.setattr("nexus.qa.runner.shutil.which", lambda _name: None)
    res = run_generated_tests(backend, sandbox="docker")
    assert res.executed is False
    assert res.passed is False
    assert "docker CLI not found" in res.output_tail


def test_app_evolver_dry_run_and_apply_with_chained_migration(tmp_path: Path) -> None:
    app_dir = tmp_path / "demo_app"
    (app_dir / "backend" / "src").mkdir(parents=True)
    (app_dir / "backend" / "tests").mkdir(parents=True)
    (app_dir / "backend" / "migrations" / "versions").mkdir(parents=True)
    (app_dir / "frontend" / "src").mkdir(parents=True)

    (app_dir / "backend" / "src" / "main.py").write_text(
        "from nexus.api import create_nexus_app\napp = create_nexus_app(title='Demo')\n",
        encoding="utf-8",
    )
    (app_dir / "backend" / "src" / "backend_models.py").write_text(
        "from nexus.db import NexusEntity\n",
        encoding="utf-8",
    )
    (app_dir / "backend" / "tests" / "test_api.py").write_text(
        "from fastapi.testclient import TestClient\nfrom main import app\n\ndef test_h():\n    assert TestClient(app).get('/health').status_code == 200\n",
        encoding="utf-8",
    )
    (app_dir / "backend" / "migrations" / "versions" / "0001_init.py").write_text(
        'revision = "0001"\ndown_revision = None\n',
        encoding="utf-8",
    )

    class _EvolveProvider(MockProvider):
        def structured(
            self, prompt: str, response_model: Any, system_instruction: str | None = None, model: str | None = None
        ) -> Any:
            if response_model is EvolutionPlan:
                return EvolutionPlan(
                    summary="Add tags endpoint and table",
                    migration_slug="add_tags_table",
                    migration_upgrade_sql="CREATE TABLE tags (id TEXT PRIMARY KEY, name TEXT NOT NULL)",
                    migration_downgrade_sql="DROP TABLE tags",
                    backend_models_py="from nexus.db import NexusEntity\n",
                    backend_main_py=(
                        "from nexus.api import create_nexus_app\n"
                        "app = create_nexus_app(title='Demo')\n\n"
                        "@app.get('/api/tags')\n"
                        "def list_tags() -> list[str]:\n"
                        "    return ['alpha']\n"
                    ),
                    frontend_app_tsx="export default function App() { return <div>Tags</div>; }\n",
                    frontend_api_client_ts="export async function getTags() { return fetch('/api/tags'); }\n",
                    test_suite_code=(
                        "from fastapi.testclient import TestClient\n"
                        "from main import app\n\n"
                        "def test_tags():\n"
                        "    with TestClient(app) as client:\n"
                        "        resp = client.get('/api/tags')\n"
                        "    assert resp.status_code == 200\n"
                        "    assert resp.json() == ['alpha']\n"
                    ),
                )
            return super().structured(prompt, response_model, system_instruction, model)

    evolver = AppEvolver(_EvolveProvider(), run_tests=True)
    dry = evolver.evolve(app_dir, "Add tags endpoint", dry_run=True)
    assert dry.dry_run is True
    assert "backend/src/main.py" in dry.diffs
    assert "/api/tags" not in (app_dir / "backend" / "src" / "main.py").read_text(encoding="utf-8")

    applied = evolver.evolve(app_dir, "Add tags endpoint", dry_run=False)
    assert applied.passed is True
    assert applied.test_run is not None and applied.test_run.passed is True
    assert applied.migration_file is not None
    mig_text = (app_dir / applied.migration_file).read_text(encoding="utf-8")
    assert "down_revision: str | None = '0001'" in mig_text
    assert "CREATE TABLE tags" in mig_text


# --- Pillar 3: Full-Stack TS/Py Blast Radius & MCP Resources/Prompts/HTTP ---


def test_fullstack_blast_radius_crosslinks_fastapi_routes_to_typescript(tmp_path: Path) -> None:
    (tmp_path / "backend" / "src").mkdir(parents=True)
    (tmp_path / "frontend" / "src").mkdir(parents=True)

    (tmp_path / "backend" / "src" / "main.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/api/watches/{watch_id}')\ndef get_watch(watch_id: str):\n    return {'id': watch_id}\n",
        encoding="utf-8",
    )
    (tmp_path / "frontend" / "src" / "api.ts").write_text(
        "export async function fetchWatch(id: string) { return fetch(`/api/watches/${id}`); }\n",
        encoding="utf-8",
    )
    (tmp_path / "frontend" / "src" / "App.tsx").write_text(
        "import { fetchWatch } from './api';\nexport default function App() { return null; }\n",
        encoding="utf-8",
    )

    mapper = AstDependencyMapper(tmp_path)
    stats = mapper.scan_codebase()
    assert stats["python_files_analyzed"] == 1
    assert stats["frontend_files_analyzed"] == 2

    blast = mapper.compute_blast_radius("backend/src/main.py")
    assert "frontend/src/api.ts" in blast.affected_frontend_files
    assert "frontend/src/App.tsx" in blast.affected_frontend_files
    assert any("/api/watches/{watch_id}" in r for r in blast.affected_routes)


def test_mcp_resources_prompts_refactor_tool_and_streamable_http(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "ARCHITECTURE.md").write_text("# Arch\nCloud Run\n", encoding="utf-8")
    server = build_mcp_server(workspace_root=tmp_path)

    init = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init is not None
    caps = init["result"]["capabilities"]
    assert "tools" in caps and "resources" in caps and "prompts" in caps

    tools = server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tools is not None
    tool_names = {t["name"] for t in tools["result"]["tools"]}
    assert "nexus_plan_refactor" in tool_names

    res_list = server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
    assert res_list is not None
    uris = {r["uri"] for r in res_list["result"]["resources"]}
    assert {"nexus://status", "nexus://workspace/architecture", "nexus://workspace/graph"} <= uris

    arch = server.handle_request(
        {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "nexus://workspace/architecture"}}
    )
    assert arch is not None
    assert "Cloud Run" in arch["result"]["contents"][0]["text"]

    prompts = server.handle_request({"jsonrpc": "2.0", "id": 5, "method": "prompts/list"})
    assert prompts is not None
    prompt_names = {p["name"] for p in prompts["result"]["prompts"]}
    assert {"nexus_security_audit", "nexus_safe_refactor", "nexus_feature_evolution"} <= prompt_names

    got_prompt = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "prompts/get",
            "params": {"name": "nexus_safe_refactor", "arguments": {"task": "Split DB", "target": "src/db.py"}},
        }
    )
    assert got_prompt is not None
    assert "src/db.py" in got_prompt["result"]["messages"][0]["content"]["text"]

    # Streamable HTTP transport
    http_client = TestClient(server.create_http_app(), base_url="http://127.0.0.1:8765")
    assert http_client.get("/health").status_code == 200
    r_ping = http_client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "ping"})
    assert r_ping.status_code == 200
    assert r_ping.json()["result"] == {}
    r_notif = http_client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r_notif.status_code == 202


# --- Pillar 4: Interactive nexus ui Local Studio ---


def test_dashboard_interactive_actions_history_and_preview(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")

    client = TestClient(
        create_dashboard_app(db_path=tmp_path / "studio.db", token="t"),
        base_url="http://127.0.0.1:8000",
        headers={"Authorization": "Bearer t"},
    )

    audit_resp = client.post("/api/actions/audit", json={"path": str(tmp_path)})
    assert audit_resp.status_code == 200
    audit_data = audit_resp.json()
    assert audit_data["run_id"]
    assert audit_data["report"]["health_score"] >= 0

    blast_resp = client.post("/api/actions/blast-radius", json={"path": str(tmp_path), "target": "src/main.py"})
    assert blast_resp.status_code == 200
    assert blast_resp.json()["blast_radius"]["target"] == "src/main.py"

    dream_resp = client.post(
        "/api/actions/dream",
        json={"idea": "Watch inventory tracker", "provider": "mock", "target_cloud": "local", "run_tests": False},
    )
    assert dream_resp.status_code == 202
    dream_id = dream_resp.json()["run_id"]

    # Wait briefly for background mock run to finish
    for _ in range(40):
        run_state = client.get(f"/api/runs/{dream_id}").json()
        if run_state["status"] != "running":
            break
        time.sleep(0.05)

    assert run_state["status"] in ("completed", "warn")
    runs = client.get("/api/runs").json()
    assert len(runs) >= 3

    if run_state["has_preview"]:
        prev = client.get(f"/api/runs/{dream_id}/preview")
        assert prev.status_code == 200
        assert "default-src 'none'" in prev.headers["content-security-policy"]


# --- Pillar 5: Multi-cloud DevOps & CI workflow ---


def test_multicloud_devops_templates_aws_local_and_ci(tmp_path: Path) -> None:
    base = DevopsSpecification(
        cloud_target="aws",
        docker_compose_yml="services: {}\n",
        needs_vertex_ai=False,
        runtime_secrets=["DATABASE_PASSWORD"],
    )
    aws = render_platform_files(base, "watch-hub", target_cloud="aws")
    assert aws.cloud_target == "aws"
    assert "aws_apprunner_service" in aws.terraform_main_tf
    assert "aws_ecr_repository" in aws.terraform_main_tf
    assert "aws ecr get-login-password" in aws.deploy_script_sh

    local = render_platform_files(base, "watch-hub", target_cloud="local")
    assert local.cloud_target == "local"
    assert local.terraform_main_tf == ""
    assert "docker compose up -d" in local.deploy_script_sh

    team = NexusITTeam(provider=MockProvider(), run_generated_tests=False, include_ci=True)
    delivered = team.build_from_idea(
        "Local tracker", target_cloud="local", output_dir=tmp_path, enable_self_healing=False
    )
    assert delivered.output_path is not None
    app_dir = Path(delivered.output_path)
    assert (app_dir / ".github" / "workflows" / "ci.yml").is_file()
    assert not (app_dir / "infra" / "terraform" / "main.tf").exists()
    assert "npm run build" in tpl.render_github_actions_ci("watch-hub", include_frontend=True)
