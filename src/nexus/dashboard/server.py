"""Nexus Dashboard: Interactive Local Studio & Agent Squad Visualizer."""

from __future__ import annotations

import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from nexus import __version__
from nexus.api import SecurityHeadersConfig, create_nexus_app
from nexus.api.local_guard import LocalServerGuard, session_cookie_name, token_matches
from nexus.dashboard.store import DashboardRunStore
from nexus.dashboard.telemetry import AgentEvent, EventType, event_bus

DASHBOARD_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

PREVIEW_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'"

DASHBOARD_SECURITY_HEADERS = SecurityHeadersConfig(
    content_security_policy=DASHBOARD_CSP,
    no_store_prefixes=("/api/",),
)


class AuditActionRequest(BaseModel):
    path: str = Field(default=".", description="Local directory to audit")


class BlastRadiusActionRequest(BaseModel):
    path: str = Field(default=".", description="Local workspace directory")
    target: str = Field(description="Target Python or TypeScript file path")


class DreamActionRequest(BaseModel):
    idea: str = Field(min_length=3, max_length=2000, description="App idea prompt")
    provider: str = Field(default="mock", description="Model provider name")
    model: str | None = Field(default=None, description="Optional model override")
    target_cloud: str = Field(default="gcp", description="gcp, aws, or local")
    output_dir: str | None = Field(default=None, description="Optional workspace output directory")
    max_budget_usd: float = Field(default=1.0, ge=0.0, le=50.0)
    run_tests: bool = Field(default=False, description="Execute generated pytest suite")
    with_auth: bool = Field(default=False)
    with_ci: bool = Field(default=False)


def create_dashboard_app(
    cors_origins: list[str] | None = None,
    *,
    db_path: Path | str | None = None,
    token: str | None = None,
    allow_remote: bool = False,
) -> FastAPI:
    """Build the FastAPI localhost interactive studio & observability visualizer.

    The bundled UI is served offline from the same origin with strict security headers
    (no external CDN, no inline scripts, DOM-safe rendering), so CORS stays closed by default.

    Its actions start model runs and read local folders, so every ``/api/`` request needs the token of this
    launch: ``token``, ``NEXUS_DASHBOARD_TOKEN`` or a new one, kept in ``app.state.dashboard_token``. ``/?token=...`` stores it in a
    cookie; programs send it as a bearer token. Only loopback host names are accepted unless ``allow_remote``.
    """
    session_token = token or os.getenv("NEXUS_DASHBOARD_TOKEN") or secrets.token_urlsafe(32)
    store = DashboardRunStore(db_path=db_path)

    app = create_nexus_app(
        title="Nexus Squad Visualizer & Local Studio",
        description="Interactive Local Control Plane & Real-time Telemetry Visualizer",
        version=__version__,
        cors_origins=cors_origins,
        security_headers=DASHBOARD_SECURITY_HEADERS,
        docs=False,
        ready_path=None,
    )
    app.state.run_store = store
    app.state.dashboard_token = session_token
    app.add_middleware(
        LocalServerGuard,
        any_host=allow_remote,
        allowed_origins=tuple(cors_origins or ()),
        token=session_token,
    )

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        runs = store.list_runs(limit=100)
        return {
            "status": "listening",
            "framework_version": __version__,
            "history_count": len(event_bus.get_history(1000)),
            "runs_count": len(runs),
            "total_spend_usd": round(sum(float(r.get("cost_usd", 0.0)) for r in runs), 6),
        }

    @app.get("/api/events")
    async def get_events(limit: int = 100) -> list[dict[str, Any]]:
        return event_bus.get_history(limit)

    @app.get("/api/stream")
    async def stream_events() -> StreamingResponse:
        """Server-Sent Events (SSE) live progress stream."""
        return StreamingResponse(
            event_bus.subscribe(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/runs")
    async def list_runs(limit: int = 50) -> list[dict[str, Any]]:
        return store.list_runs(limit=limit)

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return run

    @app.get("/api/runs/{run_id}/preview")
    async def get_run_preview(run_id: str) -> Response:
        html_doc = store.get_preview_html(run_id)
        if html_doc is None:
            raise HTTPException(status_code=404, detail="No preview wireframe stored for this run")
        return HTMLResponse(
            html_doc,
            headers={
                "Content-Security-Policy": PREVIEW_CSP,
                "X-Frame-Options": "SAMEORIGIN",
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/actions/audit")
    async def run_audit_action(req: AuditActionRequest) -> dict[str, Any]:
        from nexus.brownfield.auditor import CodebaseAuditor

        target_path = Path(req.path).resolve()
        if not target_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Directory does not exist: {req.path}")

        started = time.perf_counter()
        event_bus.emit(AgentEvent(EventType.AGENT_STARTED, "Codebase Auditor", f"Auditing {target_path.name}..."))
        report = CodebaseAuditor(target_path).run_audit()
        duration = round(time.perf_counter() - started, 3)
        summary = report.model_dump()
        run_id = store.create_run(
            kind="audit",
            title=f"Audit: {report.project_name}",
            provider="static-ast",
            status="completed",
            duration_s=duration,
            output_path=str(target_path),
            summary=summary,
        )
        event_bus.emit(
            AgentEvent(
                EventType.RUN_COMPLETED,
                "Codebase Auditor",
                f"Audit complete: score {report.health_score}/100 ({len(report.findings)} findings)",
            )
        )
        return {"run_id": run_id, "report": summary}

    @app.post("/api/actions/blast-radius")
    async def run_blast_radius_action(req: BlastRadiusActionRequest) -> dict[str, Any]:
        from nexus.brownfield.analyzer import AstDependencyMapper

        target_path = Path(req.path).resolve()
        if not target_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Directory does not exist: {req.path}")

        started = time.perf_counter()
        event_bus.emit(AgentEvent(EventType.AGENT_STARTED, "AST Mapper", f"Computing blast radius for {req.target}..."))
        mapper = AstDependencyMapper(target_path)
        scan = mapper.scan_codebase()
        blast = mapper.compute_blast_radius(req.target)
        duration = round(time.perf_counter() - started, 3)
        summary = {"scan": scan, "blast_radius": blast.model_dump()}
        run_id = store.create_run(
            kind="blast-radius",
            title=f"Blast Radius: {req.target}",
            provider="static-ast",
            status="completed",
            duration_s=duration,
            output_path=str(target_path),
            summary=summary,
        )
        event_bus.emit(
            AgentEvent(
                EventType.RUN_COMPLETED,
                "AST Mapper",
                f"Blast radius [{blast.risk_tier}]: {blast.total_affected_files} files impacted.",
            )
        )
        return {"run_id": run_id, "scan": scan, "blast_radius": blast.model_dump()}

    @app.post("/api/actions/dream", status_code=202)
    async def run_dream_action(req: DreamActionRequest) -> dict[str, Any]:
        from nexus.providers.factory import create_provider
        from nexus.teams.it_pack.team import NexusITTeam

        try:
            provider = create_provider(req.provider, model=req.model)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        run_id = store.create_run(
            kind="dream",
            title=req.idea[:80],
            provider=provider.name,
            status="running",
            summary={"idea": req.idea, "target_cloud": req.target_cloud},
        )

        def _worker() -> None:
            started = time.perf_counter()
            try:
                team = NexusITTeam(
                    provider=provider,
                    max_budget_usd=req.max_budget_usd,
                    run_generated_tests=req.run_tests,
                    include_auth=req.with_auth,
                    include_ci=req.with_ci,
                )
                out_dir = Path(req.output_dir).resolve() if req.output_dir else None
                project = team.build_from_idea(
                    req.idea,
                    target_cloud=req.target_cloud,
                    output_dir=out_dir,
                )
                store.update_run(
                    run_id,
                    status="completed" if project.qa_passed else "warn",
                    cost_usd=project.cost_usd,
                    duration_s=round(time.perf_counter() - started, 3),
                    output_path=project.output_path or "",
                    preview_html=project.proposal.wireframe_preview_html,
                    summary={
                        "app_name": project.proposal.app_name,
                        "title": project.proposal.title,
                        "tagline": project.proposal.tagline,
                        "cloud": project.devops.cloud_target,
                        "tables": len(project.data_architecture.tables),
                        "qa_passed": project.qa_passed,
                        "cost_usd": project.cost_usd,
                    },
                )
            except Exception as exc:
                event_bus.emit(AgentEvent(EventType.RUN_COMPLETED, "Squad Orchestrator", f"Run {run_id} failed: {exc}"))
                store.update_run(
                    run_id,
                    status="failed",
                    duration_s=round(time.perf_counter() - started, 3),
                    summary={"error": str(exc)},
                )

        threading.Thread(target=_worker, name=f"nexus-dream-{run_id}", daemon=True).start()
        return {"run_id": run_id, "status": "running", "provider": provider.name}

    @app.get("/dashboard.css", include_in_schema=False)
    async def serve_css() -> Response:
        return Response(
            DASHBOARD_CSS,
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/dashboard.js", include_in_schema=False)
    async def serve_js() -> Response:
        return Response(
            DASHBOARD_JS,
            media_type="text/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/", response_class=HTMLResponse)
    async def serve_dashboard(request: Request, token: str | None = None) -> Response:
        """Serve the interactive local studio & observability HUD."""
        if token_matches(session_token, token):
            # Moves the token out of the address bar.
            home = f"{request.scope.get('root_path', '').rstrip('/')}/"
            redirect = RedirectResponse(home, status_code=303, headers={"Cache-Control": "no-store"})
            redirect.set_cookie(
                session_cookie_name(request.headers.get("host", "")),
                session_token,
                httponly=True,
                samesite="strict",
            )
            return redirect
        return HTMLResponse(DASHBOARD_HTML, headers={"Cache-Control": "no-cache"})

    return app


DASHBOARD_CSS = """\
:root {
  --nx-bg: #020617;
  --nx-surface: #0f172a;
  --nx-surface-soft: rgba(15, 23, 42, 0.55);
  --nx-surface-deep: rgba(2, 6, 23, 0.72);
  --nx-border: #1e293b;
  --nx-border-strong: #334155;
  --nx-ink: #f1f5f9;
  --nx-ink-muted: #94a3b8;
  --nx-ink-faint: #64748b;
  --nx-indigo: #818cf8;
  --nx-indigo-bg: rgba(99, 102, 241, 0.16);
  --nx-indigo-border: #6366f1;
  --nx-sky: #38bdf8;
  --nx-cyan: #22d3ee;
  --nx-teal: #2dd4bf;
  --nx-emerald: #34d399;
  --nx-emerald-bg: rgba(16, 185, 129, 0.15);
  --nx-emerald-border: rgba(16, 185, 129, 0.45);
  --nx-purple: #c084fc;
  --nx-amber: #fbbf24;
  --nx-rose: #fb7185;
  --nx-sans: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  --nx-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

*, *::before, *::after { box-sizing: border-box; }

body {
  margin: 0;
  min-height: 100vh;
  background: var(--nx-bg);
  color: var(--nx-ink);
  font-family: var(--nx-sans);
  line-height: 1.45;
  -webkit-font-smoothing: antialiased;
}

@keyframes pulse-fast {
  0%, 100% { opacity: 1; transform: scale(1); }
  50% { opacity: 0.5; transform: scale(1.03); }
}

.pulsing { animation: pulse-fast 1.5s infinite; }

.topbar {
  position: sticky;
  top: 0;
  z-index: 50;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.75rem 1.5rem;
  border-bottom: 1px solid var(--nx-border);
  background: rgba(15, 23, 42, 0.92);
}

.brand { display: flex; align-items: center; gap: 0.75rem; }

.brand-mark {
  width: 2rem;
  height: 2rem;
  border-radius: 0.5rem;
  background: var(--nx-indigo-border);
  color: #ffffff;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
}

.brand-title { margin: 0; font-size: 1rem; font-weight: 700; letter-spacing: -0.01em; color: #ffffff; }
.brand-sub { margin: 0; font-size: 0.75rem; color: var(--nx-ink-muted); }

.topbar-meta { display: flex; align-items: center; gap: 0.75rem; font-size: 0.75rem; }

.tabbar {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  padding: 0.75rem 1.5rem 0;
  max-width: 82rem;
  margin: 0 auto;
}

.tab-btn {
  appearance: none;
  border: 1px solid var(--nx-border);
  background: var(--nx-surface-soft);
  color: var(--nx-ink-muted);
  font: inherit;
  font-size: 0.8rem;
  font-weight: 600;
  padding: 0.45rem 0.9rem;
  border-radius: 0.5rem;
  cursor: pointer;
}

.tab-btn.is-active {
  border-color: var(--nx-indigo-border);
  background: var(--nx-indigo-bg);
  color: #ffffff;
}

.pill {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.25rem 0.75rem;
  border-radius: 9999px;
  font-size: 0.75rem;
  font-weight: 600;
  border: 1px solid var(--nx-border-strong);
  background: var(--nx-surface);
  color: var(--nx-ink-muted);
}

.pill-live {
  border-color: var(--nx-emerald-border);
  background: var(--nx-emerald-bg);
  color: var(--nx-emerald);
}

.pill-warn {
  border-color: rgba(251, 191, 36, 0.45);
  background: rgba(251, 191, 36, 0.14);
  color: var(--nx-amber);
}

.dot { width: 0.5rem; height: 0.5rem; border-radius: 9999px; background: currentColor; }

.layout {
  max-width: 82rem;
  margin: 0 auto;
  padding: 1.25rem 1.5rem 2rem;
  display: flex;
  flex-direction: column;
  gap: 1.25rem;
}

.panel-hidden { display: none; }

.card {
  border: 1px solid var(--nx-border);
  border-radius: 0.75rem;
  background: var(--nx-surface-soft);
  padding: 1.25rem;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  margin-bottom: 1rem;
}

.section-label {
  margin: 0;
  font-size: 0.75rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--nx-ink-muted);
}

.muted { font-size: 0.75rem; color: var(--nx-ink-faint); }

.pipeline-grid {
  display: grid;
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 0.75rem;
}

@media (max-width: 960px) {
  .pipeline-grid { grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); }
}

.agent-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 0.25rem;
  padding: 0.75rem 0.5rem;
  border-radius: 0.5rem;
  border: 1px solid var(--nx-border);
  background: var(--nx-surface-deep);
}

.agent-card.is-running {
  border-color: var(--nx-indigo-border);
  background: var(--nx-indigo-bg);
}

.agent-card.is-done {
  border-color: var(--nx-emerald-border);
  background: var(--nx-emerald-bg);
}

.agent-badge {
  width: 2rem;
  height: 2rem;
  border-radius: 9999px;
  background: var(--nx-border);
  color: var(--nx-ink);
  font-size: 0.7rem;
  font-weight: 700;
  font-family: var(--nx-mono);
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 0.25rem;
}

.agent-card.is-running .agent-badge { background: var(--nx-indigo-border); color: #ffffff; }
.agent-card.is-done .agent-badge { background: var(--nx-emerald); color: #022c22; }

.agent-name { font-size: 0.75rem; font-weight: 600; color: var(--nx-ink); }
.agent-status { font-size: 0.7rem; color: var(--nx-ink-faint); }
.agent-card.is-running .agent-status { color: var(--nx-indigo); }
.agent-card.is-done .agent-status { color: var(--nx-emerald); }

.lower-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
  gap: 1.25rem;
}

@media (max-width: 960px) {
  .lower-grid { grid-template-columns: 1fr; }
}

.studio-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 1.25rem;
}

.form-stack {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--nx-ink-muted);
}

.field-input, .field-select, .field-textarea {
  width: 100%;
  border: 1px solid var(--nx-border-strong);
  border-radius: 0.45rem;
  background: var(--nx-bg);
  color: var(--nx-ink);
  font: inherit;
  font-size: 0.82rem;
  padding: 0.5rem 0.65rem;
}

.btn {
  appearance: none;
  border: 1px solid var(--nx-indigo-border);
  border-radius: 0.45rem;
  background: var(--nx-indigo-border);
  color: #ffffff;
  font: inherit;
  font-size: 0.8rem;
  font-weight: 600;
  padding: 0.5rem 0.9rem;
  cursor: pointer;
}

.btn-secondary {
  border-color: var(--nx-border-strong);
  background: var(--nx-surface);
  color: var(--nx-ink);
}

.feed-card { display: flex; flex-direction: column; min-height: 28rem; max-height: 36rem; }

.event-feed {
  flex: 1 1 auto;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  font-family: var(--nx-mono);
  font-size: 0.75rem;
}

.event-row {
  padding: 0.55rem 0.7rem;
  border-radius: 0.375rem;
  border: 1px solid var(--nx-border);
  background: var(--nx-surface-deep);
}

.event-meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.5rem;
  margin-bottom: 0.2rem;
}

.event-agent { font-weight: 700; color: var(--nx-indigo); }
.event-agent.is-ba { color: var(--nx-indigo); }
.event-agent.is-sa { color: var(--nx-sky); }
.event-agent.is-da { color: var(--nx-cyan); }
.event-agent.is-ui { color: var(--nx-purple); }
.event-agent.is-fs { color: var(--nx-teal); }
.event-agent.is-devops { color: var(--nx-amber); }
.event-agent.is-qa { color: var(--nx-rose); }
.event-agent.is-orch { color: var(--nx-emerald); }

.event-time { font-size: 0.65rem; color: var(--nx-ink-faint); }
.event-msg { color: var(--nx-ink); word-break: break-word; }

.artifacts-list {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  max-height: 32rem;
  overflow-y: auto;
}

.artifact-item {
  padding: 0.65rem 0.75rem;
  border-radius: 0.5rem;
  border: 1px solid var(--nx-border);
  background: var(--nx-surface-deep);
}

.artifact-agent { font-size: 0.72rem; font-weight: 700; color: var(--nx-indigo); }
.artifact-msg { font-size: 0.75rem; color: var(--nx-ink); margin-top: 0.2rem; }
.artifact-snippet {
  margin: 0.4rem 0 0;
  padding: 0.45rem;
  border-radius: 0.375rem;
  background: var(--nx-bg);
  color: var(--nx-ink-muted);
  font-family: var(--nx-mono);
  font-size: 0.68rem;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 7rem;
  overflow: auto;
}

.runs-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.8rem;
}

.runs-table th, .runs-table td {
  text-align: left;
  padding: 0.6rem 0.75rem;
  border-bottom: 1px solid var(--nx-border);
}

.runs-table th {
  font-size: 0.7rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--nx-ink-muted);
}

.action-output {
  margin: 0.75rem 0 0;
  padding: 0.75rem;
  border-radius: 0.5rem;
  border: 1px solid var(--nx-border);
  background: var(--nx-bg);
  color: var(--nx-ink-muted);
  font-family: var(--nx-mono);
  font-size: 0.72rem;
  white-space: pre-wrap;
  max-height: 18rem;
  overflow: auto;
}

.preview-frame {
  width: 100%;
  height: 32rem;
  border: 1px solid var(--nx-border);
  border-radius: 0.5rem;
  background: #ffffff;
}

.empty-note { color: var(--nx-ink-faint); font-style: italic; font-size: 0.8rem; margin: 0; }
"""

DASHBOARD_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Nexus Squad Visualizer &amp; Local Studio</title>
  <link rel="stylesheet" href="/dashboard.css">
</head>
<body>
  <header class="topbar">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true">N</div>
      <div>
        <h1 class="brand-title">Nexus Squad Visualizer</h1>
        <p class="brand-sub">Interactive Local Studio &amp; Real-Time Telemetry</p>
      </div>
    </div>
    <div class="topbar-meta">
      <span id="spend-pill" class="pill">Spend: $0.0000</span>
      <div id="status-badge" class="pill pill-live">
        <span class="dot pulsing" aria-hidden="true"></span>
        <span id="status-text">Listening for telemetry</span>
      </div>
    </div>
  </header>

  <nav class="tabbar" aria-label="Studio sections">
    <button type="button" class="tab-btn is-active" data-tab="pipeline">Live Pipeline</button>
    <button type="button" class="tab-btn" data-tab="studio">Run Studio</button>
    <button type="button" class="tab-btn" data-tab="history">Run History</button>
    <button type="button" class="tab-btn" data-tab="preview">Wireframe Preview</button>
  </nav>

  <main class="layout">
    <div id="panel-pipeline">
      <section class="card" aria-label="Agent Squad Pipeline">
        <div class="card-head">
          <h2 class="section-label">Agent Squad Pipeline</h2>
          <span class="muted">7 specialists</span>
        </div>
        <div class="pipeline-grid">
          <div id="agent-ba" class="agent-card">
            <div class="agent-badge">BA</div>
            <div class="agent-name">Business Analyst</div>
            <div id="status-ba" class="agent-status">Idle</div>
          </div>
          <div id="agent-sa" class="agent-card">
            <div class="agent-badge">SA</div>
            <div class="agent-name">Solution Arch</div>
            <div id="status-sa" class="agent-status">Idle</div>
          </div>
          <div id="agent-da" class="agent-card">
            <div class="agent-badge">DA</div>
            <div class="agent-name">Data Arch</div>
            <div id="status-da" class="agent-status">Idle</div>
          </div>
          <div id="agent-ui" class="agent-card">
            <div class="agent-badge">UI</div>
            <div class="agent-name">UI/UX Designer</div>
            <div id="status-ui" class="agent-status">Idle</div>
          </div>
          <div id="agent-fs" class="agent-card">
            <div class="agent-badge">FS</div>
            <div class="agent-name">Full-Stack</div>
            <div id="status-fs" class="agent-status">Idle</div>
          </div>
          <div id="agent-devops" class="agent-card">
            <div class="agent-badge">DO</div>
            <div class="agent-name">DevOps / IaC</div>
            <div id="status-devops" class="agent-status">Idle</div>
          </div>
          <div id="agent-qa" class="agent-card">
            <div class="agent-badge">QA</div>
            <div class="agent-name">QA &amp; Security</div>
            <div id="status-qa" class="agent-status">Idle</div>
          </div>
        </div>
      </section>

      <div class="lower-grid">
        <section class="card feed-card" aria-label="Live Telemetry">
          <div class="card-head">
            <h2 class="section-label">Live Execution Telemetry</h2>
            <span id="event-count" class="muted">0 events</span>
          </div>
          <div id="event-feed" class="event-feed">
            <p class="empty-note">Waiting for agent execution events from CLI or Run Studio...</p>
          </div>
        </section>

        <section class="card" aria-label="Artifacts">
          <div class="card-head">
            <h2 class="section-label">Delivered Artifacts</h2>
          </div>
          <div id="artifacts-list" class="artifacts-list">
            <p class="empty-note">No artifacts generated yet.</p>
          </div>
        </section>
      </div>
    </div>

    <div id="panel-studio" class="panel-hidden">
      <div class="studio-grid">
        <section class="card" aria-label="Launch Dream Run">
          <div class="card-head">
            <h2 class="section-label">Dream: Generate Full-Stack App</h2>
          </div>
          <form id="form-dream" class="form-stack">
            <label class="field-label">
              App Idea
              <textarea id="dream-idea" class="field-textarea" rows="3" placeholder="Track second-hand watches with price alerts"></textarea>
            </label>
            <label class="field-label">
              Provider
              <select id="dream-provider" class="field-select">
                <option value="mock">mock (offline fast test)</option>
                <option value="vertex">vertex (GCP Vertex AI)</option>
                <option value="gemini">gemini (GEMINI_API_KEY)</option>
                <option value="openai">openai (OPENAI_API_KEY)</option>
                <option value="anthropic">anthropic (ANTHROPIC_API_KEY)</option>
                <option value="ollama">ollama (local)</option>
              </select>
            </label>
            <label class="field-label">
              Cloud Target
              <select id="dream-cloud" class="field-select">
                <option value="gcp">gcp (Cloud Run)</option>
                <option value="aws">aws (App Runner)</option>
                <option value="local">local (Docker Compose)</option>
              </select>
            </label>
            <button type="submit" class="btn">Launch Squad Run</button>
          </form>
        </section>

        <section class="card" aria-label="Run Codebase Audit">
          <div class="card-head">
            <h2 class="section-label">Brownfield Security Audit</h2>
          </div>
          <form id="form-audit" class="form-stack">
            <label class="field-label">
              Repository Path
              <input id="audit-path" class="field-input" value="." />
            </label>
            <button type="submit" class="btn">Run Audit</button>
          </form>
        </section>

        <section class="card" aria-label="Compute Blast Radius">
          <div class="card-head">
            <h2 class="section-label">Full-Stack Blast Radius</h2>
          </div>
          <form id="form-blast" class="form-stack">
            <label class="field-label">
              Repository Path
              <input id="blast-path" class="field-input" value="." />
            </label>
            <label class="field-label">
              Target File (Python or TypeScript)
              <input id="blast-target" class="field-input" value="src/nexus/api/app.py" />
            </label>
            <button type="submit" class="btn">Analyze Impact</button>
          </form>
        </section>
      </div>

      <section class="card">
        <div class="card-head">
          <h2 class="section-label">Studio Result</h2>
        </div>
        <pre id="studio-output" class="action-output">Run an action above to inspect structured output.</pre>
      </section>
    </div>

    <div id="panel-history" class="panel-hidden">
      <section class="card">
        <div class="card-head">
          <h2 class="section-label">Persisted Run History</h2>
          <button type="button" id="btn-refresh-runs" class="btn btn-secondary">Refresh</button>
        </div>
        <table class="runs-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>Kind</th>
              <th>Title</th>
              <th>Provider</th>
              <th>Status</th>
              <th>Cost</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody id="runs-tbody">
            <tr><td colspan="7" class="empty-note">No runs recorded yet.</td></tr>
          </tbody>
        </table>
      </section>
    </div>

    <div id="panel-preview" class="panel-hidden">
      <section class="card">
        <div class="card-head">
          <h2 class="section-label">Sandboxed Wireframe Preview</h2>
          <span id="preview-meta" class="muted">Select a completed Dream run from History</span>
        </div>
        <iframe id="preview-frame" class="preview-frame" sandbox="" title="Generated Wireframe Preview"></iframe>
      </section>
    </div>
  </main>

  <script src="/dashboard.js" defer></script>
</body>
</html>
"""

DASHBOARD_JS = """\
(() => {
  const feedEl = document.getElementById("event-feed");
  const countEl = document.getElementById("event-count");
  const artifactsEl = document.getElementById("artifacts-list");
  const statusBadgeEl = document.getElementById("status-badge");
  const statusTextEl = document.getElementById("status-text");
  const spendPillEl = document.getElementById("spend-pill");
  const runsTbodyEl = document.getElementById("runs-tbody");
  const studioOutEl = document.getElementById("studio-output");
  const previewFrameEl = document.getElementById("preview-frame");
  const previewMetaEl = document.getElementById("preview-meta");

  let eventCount = 0;

  const AGENT_MAP = {
    "Business Analyst": { id: "ba", cls: "is-ba" },
    "Solution Architect": { id: "sa", cls: "is-sa" },
    "Data Architect": { id: "da", cls: "is-da" },
    "UI/UX Designer": { id: "ui", cls: "is-ui" },
    "Full-Stack Engineer": { id: "fs", cls: "is-fs" },
    "DevOps Engineer": { id: "devops", cls: "is-devops" },
    "QA & Security Engineer": { id: "qa", cls: "is-qa" },
    "Squad Orchestrator": { id: null, cls: "is-orch" },
  };

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function switchTab(name) {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("is-active", btn.getAttribute("data-tab") === name);
    });
    ["pipeline", "studio", "history", "preview"].forEach((key) => {
      const panel = document.getElementById("panel-" + key);
      if (panel) {
        panel.classList.toggle("panel-hidden", key !== name);
      }
    });
    if (name === "history") {
      refreshRuns();
    }
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
  });

  function setStatus(live, label) {
    statusBadgeEl.className = live ? "pill pill-live" : "pill pill-warn";
    statusTextEl.textContent = label;
  }

  function updateAgentState(agentName, state) {
    const info = AGENT_MAP[agentName];
    if (!info || !info.id) return;
    const card = document.getElementById("agent-" + info.id);
    const status = document.getElementById("status-" + info.id);
    if (!card || !status) return;
    card.classList.remove("is-running", "is-done");
    if (state === "running") {
      card.classList.add("is-running");
      status.textContent = "Running...";
    } else if (state === "done") {
      card.classList.add("is-done");
      status.textContent = "Completed";
    }
  }

  function appendEvent(ev) {
    if (eventCount === 0) clearChildren(feedEl);
    eventCount += 1;
    countEl.textContent = eventCount + (eventCount === 1 ? " event" : " events");

    const info = AGENT_MAP[ev.agent_name] || { id: null, cls: "is-orch" };
    const row = document.createElement("div");
    row.className = "event-row";

    const meta = document.createElement("div");
    meta.className = "event-meta";

    const agent = document.createElement("span");
    agent.className = "event-agent " + info.cls;
    agent.textContent = "[" + (ev.agent_name || "Nexus") + "]";

    const time = document.createElement("span");
    time.className = "event-time";
    const parsed = ev.timestamp ? new Date(ev.timestamp) : new Date();
    time.textContent = Number.isNaN(parsed.getTime()) ? "" : parsed.toLocaleTimeString();

    meta.appendChild(agent);
    meta.appendChild(time);

    const msg = document.createElement("div");
    msg.className = "event-msg";
    msg.textContent = ev.message || "";

    row.appendChild(meta);
    row.appendChild(msg);
    feedEl.appendChild(row);
    feedEl.scrollTop = feedEl.scrollHeight;
  }

  function appendArtifact(ev) {
    if (artifactsEl.querySelector(".empty-note")) clearChildren(artifactsEl);

    const item = document.createElement("div");
    item.className = "artifact-item";

    const agent = document.createElement("div");
    agent.className = "artifact-agent";
    agent.textContent = ev.agent_name || "Artifact";

    const msg = document.createElement("div");
    msg.className = "artifact-msg";
    msg.textContent = ev.message || "";

    item.appendChild(agent);
    item.appendChild(msg);

    const snippet = ev.data && typeof ev.data.snippet === "string" ? ev.data.snippet : "";
    if (snippet) {
      const pre = document.createElement("pre");
      pre.className = "artifact-snippet";
      pre.textContent = snippet;
      item.appendChild(pre);
    }
    artifactsEl.prepend(item);
  }

  async function refreshStatus() {
    try {
      const res = await fetch("/api/status");
      if (res.status === 401) {
        setStatus(false, "Open the link that Nexus printed in the terminal");
        return;
      }
      if (!res.ok) return;
      const data = await res.json();
      const spend = typeof data.total_spend_usd === "number" ? data.total_spend_usd : 0;
      spendPillEl.textContent = "Spend: $" + spend.toFixed(4);
    } catch (_err) {
      // ignore transient network errors
    }
  }

  async function refreshRuns() {
    try {
      const res = await fetch("/api/runs");
      if (!res.ok) return;
      const runs = await res.json();
      clearChildren(runsTbodyEl);
      if (!runs.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 7;
        td.className = "empty-note";
        td.textContent = "No runs recorded yet.";
        tr.appendChild(td);
        runsTbodyEl.appendChild(tr);
        return;
      }
      runs.forEach((run) => {
        const tr = document.createElement("tr");
        [
          run.id,
          run.kind,
          run.title,
          run.provider || "-",
          run.status,
          "$" + Number(run.cost_usd || 0).toFixed(4),
        ].forEach((val) => {
          const td = document.createElement("td");
          td.textContent = String(val);
          tr.appendChild(td);
        });
        const actionTd = document.createElement("td");
        if (run.has_preview) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "btn btn-secondary";
          btn.textContent = "Preview";
          btn.addEventListener("click", () => {
            previewFrameEl.src = "/api/runs/" + encodeURIComponent(run.id) + "/preview";
            previewMetaEl.textContent = "Previewing run " + run.id + " (" + run.title + ")";
            switchTab("preview");
          });
          actionTd.appendChild(btn);
        } else {
          actionTd.textContent = "-";
        }
        tr.appendChild(actionTd);
        runsTbodyEl.appendChild(tr);
      });
    } catch (_err) {
      // ignore
    }
  }

  document.getElementById("btn-refresh-runs").addEventListener("click", refreshRuns);

  document.getElementById("form-dream").addEventListener("submit", async (e) => {
    e.preventDefault();
    const idea = document.getElementById("dream-idea").value.trim();
    const provider = document.getElementById("dream-provider").value;
    const target_cloud = document.getElementById("dream-cloud").value;
    if (!idea) return;
    studioOutEl.textContent = "Launching squad run...";
    const res = await fetch("/api/actions/dream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ idea, provider, target_cloud }),
    });
    const data = await res.json();
    studioOutEl.textContent = JSON.stringify(data, null, 2);
    switchTab("pipeline");
    refreshStatus();
  });

  document.getElementById("form-audit").addEventListener("submit", async (e) => {
    e.preventDefault();
    const path = document.getElementById("audit-path").value.trim() || ".";
    studioOutEl.textContent = "Running security audit...";
    const res = await fetch("/api/actions/audit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    studioOutEl.textContent = JSON.stringify(await res.json(), null, 2);
    refreshStatus();
  });

  document.getElementById("form-blast").addEventListener("submit", async (e) => {
    e.preventDefault();
    const path = document.getElementById("blast-path").value.trim() || ".";
    const target = document.getElementById("blast-target").value.trim();
    studioOutEl.textContent = "Computing full-stack blast radius...";
    const res = await fetch("/api/actions/blast-radius", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, target }),
    });
    studioOutEl.textContent = JSON.stringify(await res.json(), null, 2);
    refreshStatus();
  });

  const evtSource = new EventSource("/api/stream");
  evtSource.onopen = () => setStatus(true, "Listening for telemetry");
  evtSource.onerror = () => {
    if (evtSource.readyState === EventSource.CLOSED) refreshStatus();
    else setStatus(false, "Reconnecting...");
  };
  evtSource.onmessage = (msg) => {
    let ev;
    try {
      ev = JSON.parse(msg.data);
    } catch (_err) {
      return;
    }
    appendEvent(ev);
    if (ev.event_type === "agent_started") {
      updateAgentState(ev.agent_name, "running");
    } else if (ev.event_type === "step_completed") {
      updateAgentState(ev.agent_name, "done");
    } else if (ev.event_type === "artifact_generated") {
      appendArtifact(ev);
    } else if (ev.event_type === "run_completed") {
      refreshStatus();
      refreshRuns();
    }
  };

  refreshStatus();
})();
"""
