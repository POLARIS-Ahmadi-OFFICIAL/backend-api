"""The POLARIS MCP server served over streamable HTTP at /mcp, behind bearer auth.

Each test builds a small FastAPI app with the mount and the session-manager
lifespan (not the full `app.main` app, whose lifespan starts the checkpointer).
TestClient requests use Host "localhost:8000" and the uvicorn test uses
"127.0.0.1:<port>"; the default `mcp_allowed_hosts` allows both.
"""
from __future__ import annotations

import asyncio
import socket
import subprocess
from contextlib import asynccontextmanager

import jwt
import pytest
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.auth import AuthUser
from app.core.config import Settings
from app.literature.profiles import load_profile
from app.mcp.http import create_mcp_http_app

BASE_URL = "http://localhost:8000"
SECRET = "test-secret-at-least-32-bytes-long!!"
STRONG_QUERY = "MAPbI3 humidity stability"
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def _host_app(settings: Settings) -> FastAPI:
    """A minimal FastAPI app that mounts /mcp the same way app.main does."""
    mcp_app = create_mcp_http_app(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_app.session_manager.run():
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/mcp", mcp_app)
    return app


@asynccontextmanager
async def _serve(app: FastAPI):
    """Run `app` (lifespan included) under uvicorn on a free local port."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():  # startup failed; surface the error
            await task
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def _settings(**overrides) -> Settings:
    values = {"auth_disabled": False, "supabase_jwt_secret": SECRET, **overrides}
    return Settings(**values)


@pytest.fixture
def client():
    with TestClient(_host_app(_settings()), base_url=BASE_URL) as test_client:
        yield test_client


def test_missing_token_401(client):
    response = client.post("/mcp/", json=INIT, headers=MCP_HEADERS)
    assert response.status_code == 401
    assert response.json() == {"detail": "Missing bearer token"}


def test_bad_token_401_not_500(client, monkeypatch):
    import app.mcp.http as http_module

    def raise_http_exception(token, settings):
        raise HTTPException(status_code=401, detail="Invalid token")

    def raise_jwt_error(token, settings):
        raise jwt.InvalidSignatureError("bad signature")

    for fake in (raise_http_exception, raise_jwt_error):
        monkeypatch.setattr(http_module, "verify_supabase_jwt", fake)
        response = client.post("/mcp/", json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer x"})
        assert response.status_code == 401, fake.__name__
        assert "detail" in response.json()


def test_unverifiable_token_401_with_real_verifier(client):
    response = client.post("/mcp/", json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer not-a-jwt"})
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid token"}


def test_valid_token_reaches_mcp(client):
    token = jwt.encode({"sub": "u1", "aud": "authenticated"}, SECRET, algorithm="HS256")
    response = client.post("/mcp/", json=INIT, headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert "polaris" in response.text  # serverInfo.name in the initialize result


def test_disallowed_host_rejected():
    app = _host_app(_settings(auth_disabled=True))
    with TestClient(app, base_url="http://evil.example.com") as test_client:
        response = test_client.post("/mcp/", json=INIT, headers=MCP_HEADERS)
    assert response.status_code == 421


def test_configured_host_allowed(monkeypatch):
    import app.mcp.http as http_module

    monkeypatch.setattr(http_module, "verify_supabase_jwt", lambda token, settings: AuthUser(id="u1", email="u@x"))
    app = _host_app(_settings(mcp_allowed_hosts="polaris.example.com"))
    headers = {**MCP_HEADERS, "Authorization": "Bearer stub"}
    with TestClient(app, base_url="https://polaris.example.com") as test_client:
        response = test_client.post("/mcp/", json=INIT, headers=headers)
    assert response.status_code == 200


def test_auth_disabled_rejects_configured_non_loopback_host(caplog):
    app = _host_app(_settings(auth_disabled=True, mcp_allowed_hosts="polaris.example.com"))
    with TestClient(app, base_url="https://polaris.example.com") as test_client:
        response = test_client.post("/mcp/", json=INIT, headers=MCP_HEADERS)
    assert response.status_code == 421
    warnings = [r for r in caplog.records if r.name == "app.mcp.http" and r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "loopback" in warnings[0].getMessage()


@pytest.mark.parametrize("auth_disabled", [True, False])
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_bare_loopback_host_allowed(auth_disabled, host):
    app = _host_app(_settings(auth_disabled=auth_disabled))
    token = jwt.encode({"sub": "u1", "aud": "authenticated"}, SECRET, algorithm="HS256")
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
    with TestClient(app, base_url=f"http://{host}") as test_client:
        response = test_client.post("/mcp/", json=INIT, headers=headers)
    assert response.status_code == 200


def test_allowed_hosts_setting_parses_list():
    settings = Settings(mcp_allowed_hosts=" a.example.com , localhost:* ,")
    assert settings.mcp_allowed_hosts_list == ["a.example.com", "localhost:*"]
    assert Settings().mcp_allowed_hosts_list == ["localhost", "127.0.0.1", "localhost:*", "127.0.0.1:*"]


async def test_external_call_uses_in_process_path_and_spawns_nothing(svc, tmp_path, monkeypatch):
    import app.literature.service as service_module

    started: list[tuple] = []

    def no_subprocess(*args, **kwargs):
        started.append(args)
        raise AssertionError("external HTTP calls must not start a subprocess")

    monkeypatch.setattr(service_module.subprocess, "run", no_subprocess)
    monkeypatch.setattr(subprocess, "Popen", no_subprocess)

    # A real uvicorn server, so the client's SSE streams behave as in production.
    async with _serve(_host_app(_settings(auth_disabled=True))) as base_url:
        # terminate_on_close=False: SDK 1.30.0 logs a harmless ClosedResourceError from
        # its standalone SSE writer when a session is DELETEd; server shutdown cleans up.
        url = f"{base_url}/mcp/"
        async with streamable_http_client(url, terminate_on_close=False) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("literature_get_evidence", {"query": STRONG_QUERY})

    assert not result.isError, result.content
    via = result.structuredContent
    assert started == []
    assert not (tmp_path / "work" / "evidence_packets").exists()
    assert "in-process search used (no controller run)" in via["warnings"]

    direct = svc.evidence_packet(STRONG_QUERY, limit=5)
    direct["formatted_context"] = direct["formatted_context"][: load_profile("hypothesis_support").max_chars]
    assert direct["papers"], "fixture should produce papers"
    assert via["papers"] == direct["papers"]
    assert via["claims"] == direct["claims"]
    assert via["formatted_context"] == direct["formatted_context"]


def test_api_routes_still_mounted():
    from app.main import app

    # FastAPI keeps included routers nested, so check routing with a real request:
    # an empty body is a validation error (422) from the orchestrate route, not a 404.
    response = TestClient(app).post("/api/v1/mcp/orchestrate", json={})  # no lifespan
    assert response.status_code == 422
    assert "/mcp" in {getattr(route, "path", None) for route in app.routes}
