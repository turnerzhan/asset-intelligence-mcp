import asyncio
import base64
import socket
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from asset_intelligence.accounts import check_account
from asset_intelligence.http import Network
from asset_intelligence.oauth import (
    DEFAULT_REDIRECT, _authorization_url, _callback_value, _loopback, browser_code, exchange_code,
)

TOKEN = "sample-token-for-local-tests"


@pytest.mark.parametrize("provider", ["pinterest", "sketchfab"])
def test_provider_oauth_code_exchange(provider):
    redirect = DEFAULT_REDIRECT[provider]
    url = urlsplit(_authorization_url(provider, "sample-id", redirect, "state-value"))
    assert url.scheme == "https"
    assert parse_qs(url.query)["redirect_uri"] == [redirect]
    assert parse_qs(url.query)["state"] == ["state-value"]

    def reply(request):
        form = parse_qs(request.content.decode())
        assert form["code"] == ["sample-code"]
        assert form["redirect_uri"] == [redirect]
        if provider == "pinterest":
            assert request.url == "https://api.pinterest.com/v5/oauth/token"
            assert request.headers["Authorization"] == (
                "Basic " + base64.b64encode(b"sample-id:sample-secret").decode()
            )
        else:
            assert request.url == "https://sketchfab.com/oauth2/token/"
            assert form["client_secret"] == ["sample-secret"]
        return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 3600})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            return await exchange_code(client, provider, "sample-id", "sample-secret", "sample-code", redirect)

    token, expiry = asyncio.run(run())
    assert token == TOKEN and expiry.utcoffset() is not None


def test_callback_requires_matching_state_and_loopback():
    path = "/pinterest/callback"
    assert _callback_value(f"{path}?code=x&state=bad", path, "expected") == (None, False)
    assert _callback_value(f"{path}?code=x&state=expected", path, "expected") == ("x", True)
    with pytest.raises(PermissionError):
        _callback_value(f"{path}?error=access_denied&state=expected", path, "expected")
    for redirect in ("https://localhost:4567/callback", "http://example.com:4567/callback",
                     "http://localhost:4567/callback?url=secret"):
        with pytest.raises(ValueError):
            _loopback(redirect)


def test_browser_callback_receives_code_on_loopback(monkeypatch):
    with socket.socket() as seed:
        seed.bind(("127.0.0.1", 0))
        port = seed.getsockname()[1]
    target = f"http://127.0.0.1:{port}/oauth/callback"
    threads = []

    def launch(url):
        state = parse_qs(urlsplit(url).query)["state"][0]

        def callback():
            with httpx.Client(timeout=5, trust_env=False) as client:
                for supplied in ("wrong-state", state):
                    query = urlencode({"code": "sample-code", "state": supplied})
                    statuses.append(client.get(f"{target}?{query}").status_code)

        thread = Thread(target=callback, daemon=True)
        threads.append(thread)
        thread.start()
        return True

    statuses = []
    monkeypatch.setattr("asset_intelligence.oauth.webbrowser.open", launch)
    assert browser_code("sketchfab", "sample-id", target) == "sample-code"
    threads[0].join(timeout=5)
    assert statuses == [400, 200]


@pytest.mark.parametrize(("provider", "status", "expected"), [
    ("pinterest", 200, True), ("pinterest", 403, False), ("sketchfab", 200, True),
    ("sketchfab", 403, False),
])
def test_account_identity_and_feature_verified_separately(provider, status, expected):
    model = "sketchfab:" + "a" * 32 if provider == "sketchfab" else None
    paths = []

    def reply(request):
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        paths.append(request.url.path)
        if len(paths) == 1:
            return httpx.Response(200, json={"username": "sample-user"})
        if provider == "pinterest":
            assert request.url.params["page_size"] == "1"
            data = {"items": []}
        else:
            assert request.url.path == f"/v3/models/{'a' * 32}/download"
            data = {"glb": {"url": "https://example.invalid/signed-path"}}
        return httpx.Response(status, json=data)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            return await check_account(Network(client), provider, TOKEN, model)

    result = asyncio.run(run())
    assert result.username == "sample-user"
    assert result.allowed is expected and result.http_status == status
    assert paths[0] == ("/v5/user_account" if provider == "pinterest" else "/v3/me")


def test_account_without_credential_does_not_call_api():
    async def run():
        with pytest.raises(ValueError, match="connect"):
            await check_account(None, "sketchfab", "")
    asyncio.run(run())
