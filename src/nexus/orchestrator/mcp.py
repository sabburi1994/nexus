"""Nexus Orchestrator: Embedded Model Context Protocol (MCP) Server (stdio + Streamable HTTP)."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, TextIO

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from nexus import __version__
from nexus.orchestrator.protocol import OrchestratorProtocol
from nexus.tools.base import Tool


@dataclass(frozen=True)
class McpResource:
    """Read-only resource exposed via ``resources/list`` and ``resources/read``."""

    uri: str
    name: str
    description: str
    mime_type: str = "application/json"
    reader: Callable[[], str] = field(default=lambda: "{}")


@dataclass(frozen=True)
class McpPromptArgument:
    """Named argument accepted by an MCP prompt template."""

    name: str
    description: str
    required: bool = False


@dataclass(frozen=True)
class McpPrompt:
    """Prompt workflow exposed via ``prompts/list`` and ``prompts/get``."""

    name: str
    description: str
    arguments: tuple[McpPromptArgument, ...] = ()
    renderer: Callable[[Mapping[str, Any]], list[dict[str, Any]]] = field(default=lambda _args: [])


class NexusMcpServer:
    """
    Embedded MCP Server for Nexus.
    Allows Claude Code, Cursor, Codex, and Gemini to interact with Nexus tools, resources,
    and prompts over stdio JSON-RPC or Streamable HTTP.
    """

    def __init__(self, name: str = "nexus-mcp", version: str | None = None) -> None:
        self.name = name
        self.version = version if version is not None else __version__
        self.tools: dict[str, Tool] = {}
        self.resources: dict[str, McpResource] = {}
        self.prompts: dict[str, McpPrompt] = {}

    def register_tool(self, tool: Tool) -> None:
        """Register a Nexus Tool with the MCP server."""
        self.tools[tool.name] = tool

    def register_resource(self, resource: McpResource) -> None:
        """Register a read-only MCP Resource."""
        self.resources[resource.uri] = resource

    def register_prompt(self, prompt: McpPrompt) -> None:
        """Register a reusable MCP Prompt template."""
        self.prompts[prompt.name] = prompt

    def handle_request(self, request_json: Mapping[str, Any]) -> dict[str, Any] | None:
        """Process an MCP JSON-RPC 2.0 request.

        Returns ``None`` for notifications (messages without an ``id``), which must
        not receive a JSON-RPC response per the MCP specification.
        """
        is_notification = "id" not in request_json
        req_id = request_json.get("id")
        method = request_json.get("method")

        if not isinstance(method, str) or not method:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32600, "message": "Invalid Request: missing method"},
            }

        if is_notification:
            return None

        raw_params = request_json.get("params")
        if raw_params is None:
            params: Mapping[str, Any] = {}
        elif isinstance(raw_params, Mapping):
            params = raw_params
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: expected an object"},
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "initialize":
            capabilities: dict[str, Any] = {"tools": {}}
            if self.resources:
                capabilities["resources"] = {}
            if self.prompts:
                capabilities["prompts"] = {}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": capabilities,
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            }

        if method == "tools/list":
            tool_list = [OrchestratorProtocol.to_mcp_tool(t) for t in self.tools.values()]
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": tool_list},
            }

        if method == "tools/call":
            name = params.get("name")
            raw_arguments = params.get("arguments")
            if raw_arguments is None:
                arguments: Mapping[str, Any] = {}
            elif isinstance(raw_arguments, Mapping):
                arguments = raw_arguments
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32602,
                        "message": "Invalid params: 'arguments' must be an object",
                    },
                }

            if not isinstance(name, str) or name not in self.tools:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32601,
                        "message": f"Tool '{name}' not found in Nexus",
                    },
                }

            tool = self.tools[name]
            try:
                res = tool.execute(**arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(res, default=str)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error executing {name}: {exc}"}],
                        "isError": True,
                    },
                }

        if method == "resources/list":
            res_list = [
                {
                    "uri": r.uri,
                    "name": r.name,
                    "description": r.description,
                    "mimeType": r.mime_type,
                }
                for r in self.resources.values()
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": res_list}}

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or uri not in self.resources:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Resource '{uri}' not found"},
                }
            resource = self.resources[uri]
            try:
                text = resource.reader()
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32603, "message": f"Failed reading resource '{uri}': {exc}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [
                        {
                            "uri": resource.uri,
                            "mimeType": resource.mime_type,
                            "text": text,
                        }
                    ]
                },
            }

        if method == "prompts/list":
            prompt_list = [
                {
                    "name": p.name,
                    "description": p.description,
                    "arguments": [
                        {
                            "name": a.name,
                            "description": a.description,
                            "required": a.required,
                        }
                        for a in p.arguments
                    ],
                }
                for p in self.prompts.values()
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": prompt_list}}

        if method == "prompts/get":
            name = params.get("name")
            raw_args = params.get("arguments")
            if raw_args is None:
                p_args: Mapping[str, Any] = {}
            elif isinstance(raw_args, Mapping):
                p_args = raw_args
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid params: 'arguments' must be an object"},
                }
            if not isinstance(name, str) or name not in self.prompts:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Prompt '{name}' not found"},
                }
            prompt = self.prompts[name]
            messages = prompt.renderer(p_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "description": prompt.description,
                    "messages": messages,
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method '{method}' not implemented"},
        }

    def run_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """Run stdio JSON-RPC loop for Claude Code and Cursor CLI integrations."""
        in_stream = sys.stdin if stdin is None else stdin
        out_stream = sys.stdout if stdout is None else stdout

        for line in in_stream:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err_resp) + "\n")
                out_stream.flush()
                continue

            if not isinstance(req, Mapping):
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
                }
                out_stream.write(json.dumps(err_resp) + "\n")
                out_stream.flush()
                continue

            resp = self.handle_request(req)
            if resp is not None:
                out_stream.write(json.dumps(resp) + "\n")
                out_stream.flush()

    def create_http_app(self, cors_origins: list[str] | None = None, *, allow_remote: bool = False) -> Any:
        """Build a FastAPI app serving MCP JSON-RPC 2.0 over Streamable HTTP (``POST /mcp``).

        It has no login. Web pages are refused unless their origin is in ``cors_origins``; ``allow_remote``
        accepts requests that name another host than this machine.
        """
        from nexus.api import SecurityHeadersConfig, create_nexus_app
        from nexus.api.local_guard import LocalServerGuard

        app = create_nexus_app(
            title=f"{self.name} (Streamable HTTP)",
            description="Nexus Model Context Protocol server over HTTP",
            version=self.version,
            cors_origins=cors_origins,
            security_headers=SecurityHeadersConfig(no_store_prefixes=("/mcp",)),
            docs=False,
            ready_path=None,
        )
        app.add_middleware(
            LocalServerGuard,
            any_host=allow_remote,
            allowed_origins=tuple(cors_origins or ()),
            local_origins_only=True,
        )

        @app.post("/mcp")
        async def handle_mcp_http(request: Request) -> Response:
            media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
            if media_type != "application/json":
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Content-Type must be application/json"},
                    },
                    status_code=415,
                )
            try:
                payload = await request.json()
            except Exception as exc:
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    },
                    status_code=400,
                )
            if not isinstance(payload, Mapping):
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
                    },
                    status_code=400,
                )
            resp = self.handle_request(payload)
            if resp is None:
                return Response(status_code=202)
            return JSONResponse(resp, status_code=200)

        return app

    def run_http(self, host: str = "127.0.0.1", port: int = 8765, *, allow_remote: bool = False) -> None:
        """Serve the MCP server over Streamable HTTP via uvicorn."""
        import uvicorn

        from nexus.api.local_guard import require_loopback

        require_loopback(host, allow_remote=allow_remote)
        uvicorn.run(self.create_http_app(allow_remote=allow_remote), host=host, port=port, log_level="info")
