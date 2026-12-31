"""Nexus AI: Standardized Google Cloud Vertex AI & Gemini 3.8 Client."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from nexus._per_thread import PerThread
from nexus.ai.pricing import DEFAULT_MODEL, calculate_cost_usd

logger = logging.getLogger("nexus.ai")

# Cached access token: (token, time after which it must not be used). A token is only reused until
# shortly before it expires: the metadata server reports its lifetime; gcloud does not, and may
# hand out a token it minted up to an hour ago, so a gcloud token is reused for 5 minutes only
# (gcloud refreshes its own token when needed). A 401 also drops the cache (see GeminiClient).
_CACHED_TOKEN: tuple[str, float] | None = None
_TOKEN_TTL_SECONDS = 40 * 60  # environment supplied tokens (their lifetime is unknown)
_GCLOUD_TOKEN_TTL_SECONDS = 5 * 60
_EXPIRY_MARGIN_SECONDS = 5 * 60


def _inline_refs(node: Any, defs: dict[str, Any], open_refs: tuple[str, ...] = ()) -> Any:
    """Copy a JSON schema with every local reference replaced and unsupported keywords removed."""
    if isinstance(node, list):
        return [_inline_refs(n, defs, open_refs) for n in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref.removeprefix("#/$defs/")
        if name in open_refs:
            raise RecursiveSchemaError(f"The response model '{name}' contains itself.")
        rest = {k: v for k, v in node.items() if k != "$ref"}
        merged = {**_inline_refs(defs[name], defs, (*open_refs, name)), **_inline_refs(rest, defs, open_refs)}
        return merged
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):  # field names, not keywords
            out[key] = {k: _inline_refs(v, defs, open_refs) for k, v in value.items()}
        elif key not in ("title", "$defs", "$schema", "default"):
            out[key] = _inline_refs(value, defs, open_refs)
    return out


class RecursiveSchemaError(ValueError):
    """The response model contains itself, which Gemini schemas cannot express."""


def invalidate_gcp_access_token() -> None:
    """Forget the cached access token, so the next call fetches a fresh one."""
    global _CACHED_TOKEN
    _CACHED_TOKEN = None


T = TypeVar("T", bound=BaseModel)


class NexusConfigurationError(RuntimeError):
    """Raised when required Nexus runtime configuration (such as the GCP project) is missing."""


def find_gcp_project() -> str | None:
    """Resolve the active Google Cloud project ID, or return None when none is configured.

    Looks at ``GCP_PROJECT_ID``, then ``GOOGLE_CLOUD_PROJECT``, then ``gcloud config get-value project``.
    """
    proj = os.getenv("GCP_PROJECT_ID") or os.getenv("GOOGLE_CLOUD_PROJECT")
    if proj:
        return proj.strip()
    gcloud_bin = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    if gcloud_bin:
        try:
            res = subprocess.run(
                [gcloud_bin, "config", "get-value", "project"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            val = res.stdout.strip()
            if val and val != "(unset)":
                return val
        except Exception:
            pass
    return None


def get_gcp_project() -> str:
    """Resolve the active Google Cloud project ID.

    Raises:
        NexusConfigurationError: when no project is configured. Nexus never guesses a project.
    """
    proj = find_gcp_project()
    if not proj:
        raise NexusConfigurationError(
            "No Google Cloud project configured. Set GCP_PROJECT_ID (or GOOGLE_CLOUD_PROJECT), "
            "run 'gcloud config set project <PROJECT_ID>', or pass project_id explicitly."
        )
    return proj


def get_gcp_access_token() -> str | None:
    """Acquire an OAuth access token via IAM instance metadata or gcloud CLI."""
    global _CACHED_TOKEN
    now = time.time()
    if _CACHED_TOKEN and now < _CACHED_TOKEN[1]:
        return _CACHED_TOKEN[0]

    # 1. Environment token override
    env_token = os.getenv("GCP_ACCESS_TOKEN") or os.getenv("GOOGLE_OAUTH_ACCESS_TOKEN")
    if env_token:
        _CACHED_TOKEN = (env_token.strip(), now + _TOKEN_TTL_SECONDS)
        return env_token.strip()

    # 2. Check GCP Compute Engine / Cloud Run instance metadata server
    try:
        resp = httpx.get(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
            headers={"Metadata-Flavor": "Google"},
            timeout=1.5,
        )
        if resp.status_code == 200:
            payload = resp.json()
            token = payload.get("access_token")
            if token:
                lifetime = float(payload.get("expires_in", 0) or 0)
                _CACHED_TOKEN = (str(token), now + max(lifetime - _EXPIRY_MARGIN_SECONDS, 0.0))
                return str(token)
    except Exception:
        pass

    # 3. Local development fallback: gcloud auth print-access-token
    gcloud_bin = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    if gcloud_bin:
        try:
            res = subprocess.run(
                [gcloud_bin, "auth", "print-access-token"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            token = res.stdout.strip()
            if token and res.returncode == 0 and not token.startswith("ERROR"):
                _CACHED_TOKEN = (token, now + _GCLOUD_TOKEN_TTL_SECONDS)
                return token
        except Exception as exc:
            logger.debug("Local gcloud token lookup failed: %s", exc)

    return None


class GeminiResponse:
    """Normalized response from Gemini 3.8."""

    def __init__(
        self,
        text: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        model: str,
        raw: Mapping[str, Any],
    ) -> None:
        self.text = text
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.cost_usd = cost_usd
        self.model = model
        self.raw = raw

    def __repr__(self) -> str:
        return f"<GeminiResponse model={self.model} cost=${self.cost_usd:.6f} length={len(self.text)}>"


class GeminiClient:
    """
    Standardized client for Google Cloud Vertex AI & Gemini 3.8 Flash.
    Provides structured schema extraction, multimodal parsing, and multi-turn tool loops.
    """

    # (input_tokens, output_tokens, cost_usd, model) of this thread's latest structured() call.
    last_structured_usage = PerThread[tuple[int, int, float, str]]()

    def __init__(
        self,
        project_id: str | None = None,
        location: str = "global",
        api_key: str | None = None,
        default_model: str = DEFAULT_MODEL,
    ) -> None:
        # Resolved lazily: a BYOK / API key client never needs a project.
        self.project_id: str | None = project_id or find_gcp_project()
        self.location = location
        self._explicit_api_key = api_key
        self.api_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        self.default_model = default_model
        self._http = httpx.Client(timeout=httpx.Timeout(180.0, connect=30.0, read=180.0))

    def _post(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        max_retries: int = 3,
    ) -> httpx.Response:
        import time

        refreshed = False
        attempt = 0
        while attempt < max_retries:
            try:
                resp = self._http.post(url, headers=headers, json=body)
            except httpx.TransportError:
                # Timeouts, dropped connections ("server disconnected") and brief DNS or network
                # outages: retry with a growing pause (2 s, 4 s) before giving up.
                attempt += 1
                if attempt == max_retries:
                    raise
                time.sleep(2.0 * attempt)
                continue
            if resp.status_code == 401 and not refreshed and headers.get("Authorization", "").startswith("Bearer "):
                # The cached token expired (or was revoked): fetch a fresh one and retry once.
                refreshed = True
                invalidate_gcp_access_token()
                token = get_gcp_access_token()
                if token:
                    headers = {**headers, "Authorization": f"Bearer {token}"}
                    continue
            return resp
        raise RuntimeError("HTTP request failed after max retries")

    @staticmethod
    def _api_key_endpoint(model: str, api_key: str) -> tuple[str, dict[str, str]]:
        # The key travels in a header, never in the URL, so it cannot leak through
        # HTTP client logs, proxies or exception messages that echo the request URL.
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        return url, {"Content-Type": "application/json", "x-goog-api-key": api_key}

    def _build_url_and_headers(self, model: str) -> tuple[str, dict[str, str]]:
        # An explicitly provided BYOK key takes precedence over ambient Cloud Run IAM metadata.
        if self._explicit_api_key:
            return self._api_key_endpoint(model, self._explicit_api_key)

        token = get_gcp_access_token()
        if token and not self.project_id and self.api_key:
            # No project for Vertex AI, but an API key is available: use the Generative Language API.
            return self._api_key_endpoint(model, self.api_key)
        if token:
            if not self.project_id:
                raise NexusConfigurationError(
                    "Vertex AI needs a Google Cloud project. Set GCP_PROJECT_ID (or GOOGLE_CLOUD_PROJECT), "
                    "pass project_id to GeminiClient, or set GEMINI_API_KEY to use the Gemini API instead."
                )
            # Vertex AI global or regional publisher endpoint
            if self.location == "global":
                url = (
                    f"https://aiplatform.googleapis.com/v1/projects/{self.project_id}"
                    f"/locations/global/publishers/google/models/{model}:generateContent"
                )
            else:
                url = (
                    f"https://{self.location}-aiplatform.googleapis.com/v1/projects/{self.project_id}"
                    f"/locations/{self.location}/publishers/google/models/{model}:generateContent"
                )
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            }
            return url, headers

        if self.api_key:
            # Direct Google Generative Language API
            return self._api_key_endpoint(model, self.api_key)

        raise RuntimeError(
            "No Google Cloud authentication found. Provide GCP IAM credentials, run "
            "'gcloud auth application-default login', or set GEMINI_API_KEY."
        )

    def generate(
        self,
        prompt: str,
        system_instruction: str | None = None,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> GeminiResponse:
        """Execute a text completion turn."""
        chosen_model = model or self.default_model
        url, headers = self._build_url_and_headers(chosen_model)

        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "thinkingConfig": {"thinkingLevel": "low"},
            },
        }
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        resp = self._post(url, headers=headers, body=body)
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini API returned status {resp.status_code}: {resp.text}")

        data = resp.json()
        usage = data.get("usageMetadata", {})
        inp = int(usage.get("promptTokenCount", 0))
        # Thinking tokens are billed as output.
        out = int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0))
        cost = calculate_cost_usd(inp, out, chosen_model)

        candidates = data.get("candidates", [])
        text = ""
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            for p in parts:
                if "text" in p:
                    text += p["text"]

        return GeminiResponse(
            text=text.strip(),
            input_tokens=inp,
            output_tokens=out,
            cost_usd=cost,
            model=chosen_model,
            raw=data,
        )

    def structured(
        self,
        prompt: str,
        response_model: type[T],
        system_instruction: str | None = None,
        inline_pdf_bytes: bytes | None = None,
        model: str | None = None,
    ) -> T:
        """Extract a strongly typed Pydantic schema using constrained JSON generation."""
        chosen_model = model or self.default_model
        url, headers = self._build_url_and_headers(chosen_model)

        parts: list[dict[str, Any]] = []
        if inline_pdf_bytes:
            import base64

            b64 = base64.b64encode(inline_pdf_bytes).decode("ascii")
            parts.append({"inlineData": {"mimeType": "application/pdf", "data": b64}})
        parts.append({"text": prompt})

        # Generate JSON Schema from Pydantic model
        schema = response_model.model_json_schema()
        # Clean $defs / titles if needed for Gemini schema compatibility
        clean_schema = self._sanitize_schema(schema)

        body: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": clean_schema,
                "thinkingConfig": {"thinkingLevel": "low"},
            },
        }
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        resp = self._post(url, headers=headers, body=body)
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini structured output failed {resp.status_code}: {resp.text}")

        data = resp.json()
        usage = data.get("usageMetadata", {})
        inp = int(usage.get("promptTokenCount", 0))
        # Thinking tokens are billed as output, so count them for spend tracking.
        out = int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0))
        self.last_structured_usage = (inp, out, calculate_cost_usd(inp, out, chosen_model), chosen_model)

        candidates = data.get("candidates", [])
        if not candidates:
            raise RuntimeError(f"No candidates returned in structured output: {data}")

        parts_out = candidates[0].get("content", {}).get("parts", [])
        raw_text = "".join(p.get("text", "") for p in parts_out).strip()
        parsed_json = json.loads(raw_text)
        return response_model.model_validate(parsed_json)

    def converse(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[Callable[..., Any]] | Sequence[dict[str, Any]],
        system_instruction: str | None = None,
        max_turns: int = 5,
        model: str | None = None,
    ) -> GeminiResponse:
        """Multi-turn tool-calling loop executing tools locally without hallucinations."""
        chosen_model = model or self.default_model
        url, headers = self._build_url_and_headers(chosen_model)

        # Convert tools to function declarations
        func_declarations: list[dict[str, Any]] = []
        tool_dispatch: dict[str, Callable[..., Any]] = {}
        for t in tools:
            if callable(t):
                fn_name = getattr(t, "__name__", "tool")
                doc = getattr(t, "__doc__", "") or f"Execute {fn_name}"
                tool_dispatch[fn_name] = t
                func_declarations.append(
                    {
                        "name": fn_name,
                        "description": doc.strip(),
                        "parameters": {"type": "object", "properties": {}},
                    }
                )
            elif isinstance(t, dict):
                func_declarations.append(t)

        current_contents = list(messages)
        total_inp = 0
        total_out = 0

        for _ in range(max_turns):
            body: dict[str, Any] = {
                "contents": current_contents,
                "generationConfig": {
                    "temperature": 0.1,
                    "thinkingConfig": {"thinkingLevel": "low"},
                },
            }
            if func_declarations:
                body["tools"] = [{"functionDeclarations": func_declarations}]
            if system_instruction:
                body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

            resp = self._post(url, headers=headers, body=body)
            if resp.status_code != 200:
                raise RuntimeError(f"Gemini converse error {resp.status_code}: {resp.text}")

            data = resp.json()
            usage = data.get("usageMetadata", {})
            total_inp += int(usage.get("promptTokenCount", 0))
            total_out += int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0))

            candidate = (data.get("candidates") or [{}])[0]
            content = candidate.get("content", {})
            parts = content.get("parts", [])

            # Check if model requested tool call
            function_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not function_calls:
                # Text answer completed
                text = "".join(p.get("text", "") for p in parts).strip()
                cost = calculate_cost_usd(total_inp, total_out, chosen_model)
                return GeminiResponse(text, total_inp, total_out, cost, chosen_model, data)

            # Append model turn to conversation
            current_contents.append({"role": "model", "parts": parts})

            # Execute tool and append functionResponse
            response_parts = []
            for call in function_calls:
                name = call.get("name", "")
                args = call.get("args", {})
                fn = tool_dispatch.get(name)
                try:
                    result = fn(**args) if fn else {"status": "error", "message": f"Tool {name} not found"}
                except Exception as exc:
                    result = {"status": "error", "message": str(exc)}

                response_parts.append(
                    {
                        "functionResponse": {
                            "name": name,
                            "response": {"output": result if isinstance(result, (dict, list)) else str(result)},
                        }
                    }
                )
            current_contents.append({"role": "user", "parts": response_parts})

        raise RuntimeError(f"Gemini converse exceeded max_turns={max_turns}")

    @staticmethod
    def _sanitize_schema(schema: dict[str, Any]) -> dict[str, Any]:
        """Inline references and strip keywords unsupported by Gemini JSON Schema parser."""
        return dict(_inline_refs(schema, schema.get("$defs", {})))
