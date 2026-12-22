"""HTTP transport for the POLARIS MCP server. This module owns
`create_mcp_http_app()`, which turns the shared `polaris` server into the ASGI app
that `app.main` mounts at /mcp, so outside agent apps (Claude Desktop, Claude Code,
CrewAI) can reach it over streamable HTTP. It applies the same bearer check as the
REST API (Supabase JWT, `auth_disabled` honored) and the SDK's DNS-rebinding
protection, with allowed Host headers taken from `settings.mcp_allowed_hosts`.
With auth disabled it accepts only loopback Host and Origin values.
"""

from __future__ import annotations

import logging

import jwt
from fastapi import HTTPException
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.auth import AuthUser, verify_supabase_jwt
from app.core.config import Settings, get_settings
from app.mcp.server import polaris

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = ["localhost", "127.0.0.1", "localhost:*", "127.0.0.1:*"]


class BearerAuthMiddleware:
    """Reject HTTP requests without a valid Supabase bearer token with 401 JSON.

    The verified user is stored in `scope["state"]["user"]`. `session_manager` is
    the MCP session manager behind this app; run it in the host app's lifespan.
    """

    def __init__(self, app: ASGIApp, settings: Settings, session_manager: StreamableHTTPSessionManager):
        self.app = app
        self.settings = settings
        self.session_manager = session_manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            try:
                user = self._authenticate(Headers(scope=scope))
            except (HTTPException, jwt.PyJWTError) as exc:
                detail = exc.detail if isinstance(exc, HTTPException) else "Invalid token"
                await JSONResponse({"detail": detail}, status_code=401)(scope, receive, send)
                return
            scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)

    def _authenticate(self, headers: Headers) -> AuthUser:
        if self.settings.auth_disabled:
            return AuthUser(id="dev-user", email="dev@local")  # same as the REST API
        scheme, _, token = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise HTTPException(status_code=401, detail="Missing bearer token")
        return verify_supabase_jwt(token.strip(), self.settings)


def _transport_security(settings: Settings) -> TransportSecuritySettings:
    # Without auth, ignore MCP_ALLOWED_HOSTS so a configured public domain stays closed.
    hosts = _LOOPBACK_HOSTS if settings.auth_disabled else settings.mcp_allowed_hosts_list
    # Browsers send Origin as scheme://host[:port]; allow both schemes for each host.
    origins = [f"{scheme}://{host}" for host in hosts for scheme in ("http", "https")]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins
    )


def create_mcp_http_app(settings: Settings | None = None) -> BearerAuthMiddleware:
    """Build the /mcp ASGI app: `polaris` over streamable HTTP, behind bearer auth.

    Each call gets a new session manager (the SDK runs one only once), exposed as
    `.session_manager`. The caller must run it in its lifespan:
    `async with mcp_app.session_manager.run(): yield`.
    """
    settings = settings or get_settings()
    if settings.auth_disabled:
        logger.warning("/mcp is loopback-only because auth is disabled (MCP_ALLOWED_HOSTS is ignored)")
    polaris.settings.transport_security = _transport_security(settings)
    # streamable_http_app() creates the session manager only when none exists, so
    # clear the previous one to give this app its own.
    polaris._session_manager = None
    starlette_app = polaris.streamable_http_app()
    return BearerAuthMiddleware(starlette_app, settings, polaris.session_manager)
