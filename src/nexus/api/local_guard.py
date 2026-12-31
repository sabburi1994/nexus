"""Protection for the web servers that Nexus runs on a developer's own machine.

A server on ``127.0.0.1`` can still be reached by web pages open in the same browser: with a cross-site
request, or by pointing a host name of their own at ``127.0.0.1`` (DNS rebinding). ``LocalServerGuard``
checks the ``Host`` and ``Origin`` headers and, when a token is set, asks for it on the protected paths.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
from collections.abc import Sequence
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_HOST_RE = re.compile(r"(\[[0-9a-f:.]+\]|[a-z0-9._-]+)(?::(\d{1,5}))?")


def is_loopback_host(host: str) -> bool:
    """Whether a bind address only accepts connections from this machine."""
    name = host.strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def require_loopback(host: str, *, allow_remote: bool) -> None:
    """Refuse an address that other machines can reach, unless the user asked for that."""
    if not allow_remote and not is_loopback_host(host):
        raise ValueError(f"{host} can be reached from other machines. Add --allow-remote if you want that.")


def _host_name(host_header: str) -> str:
    """``127.0.0.1:8000`` -> ``127.0.0.1``, or an empty string for anything but a plain name and port."""
    match = _HOST_RE.fullmatch(host_header)
    return match.group(1) if match else ""


def _route_path(scope: Scope) -> str:
    """The path that the router matches: without the prefix under which the app is mounted.

    ``request.url`` will not do. Older Starlette versions build it from the ``Host`` header, so a request could
    choose the path that is checked here.
    """
    path, root_path = str(scope["path"]), str(scope.get("root_path", "")).rstrip("/")
    return path[len(root_path) :] if root_path and path.startswith(f"{root_path}/") else path


def session_cookie_name(host_header: str) -> str:
    """One cookie per port, because browsers share cookies between the ports of a host."""
    port = host_header.strip().rpartition(":")[2]
    return f"nexus_session_{port if port.isdigit() else 'default'}"


class LocalServerGuard:
    """ASGI middleware that refuses requests from other sites and, with a token, from other programs.

    ``Host`` must name this machine, unless ``any_host`` is set for servers that are deliberately reachable from
    others. ``local_origins_only`` accepts just loopback origins there, because without a token a matching
    ``Host`` and ``Origin`` prove nothing.

    Browsers send a cookie to every port of a host, so another local server that is open in the same browser can
    read the token. The guard stops its pages, not the server itself.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        any_host: bool = False,
        allowed_origins: Sequence[str] = (),
        token: str | None = None,
        token_prefix: str = "/api/",
        local_origins_only: bool = False,
    ) -> None:
        self.app = app
        self.any_host = any_host
        self.allowed_origins = {o.rstrip("/").lower() for o in allowed_origins}
        self.token = token
        self.token_prefix = token_prefix
        self.local_origins_only = local_origins_only

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refusal = self._refusal(HTTPConnection(scope), str(scope["method"]))
        if refusal is None:
            await self.app(scope, receive, send)
            return
        status, message = refusal
        await JSONResponse({"detail": message}, status_code=status, headers={"Cache-Control": "no-store"})(
            scope, receive, send
        )

    def _refusal(self, request: HTTPConnection, method: str) -> tuple[int, str] | None:
        hosts = request.headers.getlist("host")
        host = hosts[0].strip().lower() if len(hosts) == 1 else ""
        name = _host_name(host)
        if not name or not (self.any_host or is_loopback_host(name)):
            return 403, "This host name is not allowed."
        origins = request.headers.getlist("origin")
        if not all(self._origin_allowed(origin, host) for origin in origins):
            return 403, "Requests from this origin are not allowed."
        if self.token is None or not _route_path(request.scope).startswith(self.token_prefix):
            return None
        # Browsers name no origin for a plain GET from another page, for example an image.
        if not origins and request.headers.get("sec-fetch-site") in ("same-site", "cross-site"):
            return 403, "Requests from other pages are not allowed."
        # A preflight carries no credentials and runs no endpoint.
        if method != "OPTIONS" and not self._has_token(request, host):
            return 401, "Open the link that Nexus printed in the terminal."
        return None

    def _origin_allowed(self, origin: str, host: str) -> bool:
        value = origin.strip().rstrip("/").lower()
        if value in self.allowed_origins or "*" in self.allowed_origins:
            return True
        netloc = urlsplit(value).netloc
        if self.local_origins_only and not is_loopback_host(_host_name(netloc)):
            return False
        return bool(netloc) and netloc == host

    def _has_token(self, request: HTTPConnection, host: str) -> bool:
        scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
        given = [request.cookies.get(session_cookie_name(host), "")]
        if scheme.lower() == "bearer":
            given.append(bearer.strip())
        return any(token_matches(self.token, value) for value in given)


def token_matches(expected: str | None, given: str | None) -> bool:
    """Compare two tokens in constant time; an empty one never matches."""
    if not expected or not given:
        return False
    return secrets.compare_digest(expected.encode(), given.encode())
