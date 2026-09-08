"""Unit coverage for the EVE-NG MCP HTTP session contract."""

import json

import httpx
import pytest

import net_lab_mcp_server as server


@pytest.mark.asyncio
async def test_login_uses_helper_compatible_json_headers_and_verifies_cookie(monkeypatch):
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/auth/login"):
            return httpx.Response(
                200,
                json={"status": "success"},
                headers={"set-cookie": "unetlab_session=verified; Path=/api/"},
            )
        assert request.url.path.endswith("/auth")
        assert request.headers.get("cookie") == "unetlab_session=verified"
        return httpx.Response(200, json={"status": "success", "data": {"username": "admin"}})

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://eve/api",
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    monkeypatch.setattr(server, "_base_url", lambda: "http://eve/api")
    monkeypatch.setenv("EVE_NG_USERNAME", "admin")
    monkeypatch.setenv("EVE_NG_PASSWORD", "eve")
    try:
        await server._login(client)
    finally:
        await client.aclose()

    login = requests[0]
    assert login.headers["accept"] == "application/json"
    assert login.headers["content-type"] == "application/json"
    assert json.loads(login.content) == {"username": "admin", "password": "eve", "html5": -1}


@pytest.mark.asyncio
async def test_read_412_refreshes_session_once(monkeypatch):
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(412, json={"code": 412, "status": "fail", "message": "Session is invalid"})
        return httpx.Response(200, json={"status": "success", "data": {"1": {"name": "R1"}}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    refreshes = []

    async def get_session():
        return client

    async def login(refreshed_client):
        assert refreshed_client is client
        refreshes.append(True)

    monkeypatch.setattr(server, "_get_session", get_session)
    monkeypatch.setattr(server, "_login", login)
    monkeypatch.setattr(server, "_base_url", lambda: "http://eve/api")
    try:
        result = await server._api("GET", "/labs/demo.unl/nodes")
    finally:
        await client.aclose()

    assert result["data"]["1"]["name"] == "R1"
    assert refreshes == [True]
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_mutating_412_is_not_retried(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(412, json={"code": 412, "message": "Precondition failed"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def get_session():
        return client

    async def login(_client):
        raise AssertionError("Mutating request must not be retried")

    monkeypatch.setattr(server, "_get_session", get_session)
    monkeypatch.setattr(server, "_login", login)
    monkeypatch.setattr(server, "_base_url", lambda: "http://eve/api")
    try:
        with pytest.raises(server.EvengAPIError, match="412: Precondition failed"):
            await server._api("POST", "/labs/demo.unl/nodes", json={"name": "new"})
    finally:
        await client.aclose()
