"""The dashboard and the MCP web server only answer the person who started them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from nexus.api.local_guard import is_loopback_host
from nexus.cli.main import main, run_dashboard_cmd
from nexus.dashboard.server import DreamActionRequest, create_dashboard_app
from nexus.orchestrator.mcp import NexusMcpServer

LOCAL = "http://127.0.0.1:8000"
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


@pytest.fixture
def dashboard(tmp_path: Path) -> TestClient:
    return TestClient(create_dashboard_app(db_path=tmp_path / "runs.db", token="secret"), base_url=LOCAL)


def _bearer(token: str = "secret") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_the_api_needs_the_token(dashboard: TestClient, tmp_path: Path) -> None:
    for path in ("/api/status", "/api/events", "/api/runs"):
        assert dashboard.get(path).status_code == 401
        assert dashboard.get(path, headers=_bearer("wrong")).status_code == 401
        assert dashboard.get(path, headers=_bearer()).status_code == 200
    audit = {"path": str(tmp_path)}
    assert dashboard.post("/api/actions/audit", json=audit).status_code == 401
    assert dashboard.post("/api/actions/audit", json=audit, headers=_bearer()).status_code == 200


def test_the_link_signs_the_browser_in(dashboard: TestClient) -> None:
    refused = dashboard.get("/", params={"token": "wrong"}, follow_redirects=False)
    assert refused.status_code == 200 and "set-cookie" not in refused.headers

    signed_in = dashboard.get("/", params={"token": "secret"}, follow_redirects=False)
    assert signed_in.status_code == 303 and signed_in.headers["location"] == "/"
    cookie = signed_in.headers["set-cookie"].lower()
    assert cookie.startswith("nexus_session_8000=") and "httponly" in cookie and "samesite=strict" in cookie
    assert dashboard.get("/api/status").status_code == 200


@pytest.mark.parametrize(
    "host",
    ["evil.example:8000", "127.0.0.1.evil.example", "localhost@evil.example", "[::2]:8000"]
    + ["127.0.0.1:8000/x", "127.0.0.1:8000?x", "127.0.0.1#x", "[::1]/x", "[::1]x/y", "", "127.0.0.1:port"],
)
def test_a_foreign_host_name_is_refused(dashboard: TestClient, host: str) -> None:
    for path in ("/", "/api/status"):
        assert dashboard.get(path, headers={**_bearer(), "Host": host}).status_code == 403


@pytest.mark.parametrize("origin", ["https://evil.example", "http://127.0.0.1:5173", "null"])
def test_a_page_from_elsewhere_is_refused_even_with_the_token(dashboard: TestClient, origin: str) -> None:
    resp = dashboard.get("/api/status", headers={**_bearer(), "Origin": origin})
    assert resp.status_code == 403
    assert dashboard.get("/api/status", headers={**_bearer(), "Origin": LOCAL}).status_code == 200


def test_every_start_has_its_own_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEXUS_DASHBOARD_TOKEN", raising=False)
    tokens = {create_dashboard_app(db_path=tmp_path / "runs.db").state.dashboard_token for _ in range(2)}
    assert len(tokens) == 2 and all(len(token) >= 32 for token in tokens)


def test_a_request_cannot_choose_where_the_api_key_goes() -> None:
    assert "base_url" not in DreamActionRequest.model_fields


def test_the_mcp_server_refuses_web_pages() -> None:
    client = TestClient(NexusMcpServer().create_http_app(), base_url="http://127.0.0.1:8765")
    assert client.post("/mcp", json=PING).status_code == 200
    assert client.post("/mcp", json=PING, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/mcp", json=PING, headers={"Host": "evil.example"}).status_code == 403
    plain = client.post(
        "/mcp", content='{"jsonrpc":"2.0","id":1,"method":"ping"}', headers={"Content-Type": "text/plain"}
    )
    assert plain.status_code == 415


def test_a_remote_mcp_server_still_refuses_web_pages() -> None:
    client = TestClient(NexusMcpServer().create_http_app(allow_remote=True), base_url="http://192.168.1.5:8765")
    assert client.post("/mcp", json=PING).status_code == 200
    rebound = {"Host": "evil.example", "Origin": "http://evil.example"}
    assert client.post("/mcp", json=PING, headers=rebound).status_code == 403


@pytest.mark.parametrize("command", [["ui", "--no-browser"], ["mcp", "--transport", "http"]])
def test_an_address_open_to_others_must_be_asked_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    started: list[Any] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **_kwargs: started.append(app))
    monkeypatch.setattr("sys.argv", ["nexus", *command, "--host", "0.0.0.0"])
    with pytest.raises(SystemExit, match="--allow-remote"):
        main()
    assert started == []

    monkeypatch.setattr("sys.argv", ["nexus", *command, "--host", "0.0.0.0", "--allow-remote"])
    main()
    assert TestClient(started[0], base_url="http://192.168.1.5:8000").get("/health").status_code == 200


def test_the_mcp_class_refuses_an_open_address_too() -> None:
    with pytest.raises(ValueError, match="--allow-remote"):
        NexusMcpServer().run_http(host="0.0.0.0")


def test_two_host_headers_are_refused(dashboard: TestClient) -> None:
    headers = [("Host", "127.0.0.1:8000"), ("Host", "127.0.0.1:8000"), ("Authorization", "Bearer secret")]
    assert dashboard.get("/api/status", headers=headers).status_code == 403


def test_a_mounted_dashboard_needs_the_token_too(tmp_path: Path) -> None:
    outer = FastAPI()
    outer.mount("/nexus", create_dashboard_app(db_path=tmp_path / "runs.db", token="secret"))
    client = TestClient(outer, base_url=LOCAL)
    assert client.get("/nexus/api/runs").status_code == 401
    assert client.get("/nexus/api/runs", headers=_bearer()).status_code == 200
    link = client.get("/nexus/", params={"token": "secret"}, follow_redirects=False)
    assert link.headers["location"] == "/nexus/"


@pytest.mark.parametrize("site", ["same-site", "cross-site"])
def test_a_plain_request_from_another_page_is_refused(dashboard: TestClient, site: str) -> None:
    assert dashboard.get("/api/runs", headers={**_bearer(), "Sec-Fetch-Site": site}).status_code == 403
    assert dashboard.get("/api/runs", headers={**_bearer(), "Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert dashboard.get("/", headers={"Sec-Fetch-Site": site}).status_code == 200


@pytest.mark.parametrize("host", ["127.0.0.2:8000", "[::1]:8000", "localhost", "LOCALHOST:8000"])
def test_every_name_of_this_machine_works(dashboard: TestClient, host: str) -> None:
    assert dashboard.get("/api/status", headers={**_bearer(), "Host": host}).status_code == 200


def test_the_token_can_come_from_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_DASHBOARD_TOKEN", "from-env")
    assert create_dashboard_app(db_path=tmp_path / "runs.db").state.dashboard_token == "from-env"


def test_the_dashboard_command_prints_a_working_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    apps: list[Any] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **_kwargs: apps.append(app))
    run_dashboard_cmd(port=8123, open_browser=False)
    link = next(word for word in capsys.readouterr().out.split() if word.startswith("http://"))
    client = TestClient(apps[0], base_url="http://127.0.0.1:8123")
    assert client.get(link).status_code == 200
    assert client.get("/api/status").status_code == 200


@pytest.mark.parametrize(
    ("host", "expected"),
    [("127.0.0.1", True), ("127.0.0.9", True), ("::1", True), ("localhost", True), ("0.0.0.0", False), ("::", False)]
    + [("192.168.1.5", False), ("example.com", False), ("", False)],
)
def test_loopback_addresses(host: str, expected: bool) -> None:
    assert is_loopback_host(host) is expected
