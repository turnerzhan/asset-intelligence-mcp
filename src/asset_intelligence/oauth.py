"""Authorization-code flow for an OAuth app owned by the operator."""
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit
import re
import secrets
import time
import webbrowser

import httpx

from .credentials import AccountSource, valid_token

DEFAULT_REDIRECT = {
    "pinterest": "http://localhost:53682/pinterest/callback",
    "sketchfab": "http://127.0.0.1:48731/sketchfab/callback",
}


def _loopback(redirect: str):
    url = urlsplit(redirect)
    if (url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1")
            or not url.port or url.username is not None or url.password is not None
            or url.query or url.fragment or not re.fullmatch(r"/[a-zA-Z0-9_/-]+", url.path)):
        raise ValueError("回调地址必须为带端口和路径的 HTTP localhost 或 127.0.0.1 地址")
    return url


def _authorization_url(provider: AccountSource, client_id: str,
                       redirect: str, state: str) -> str:
    params = {"client_id": client_id, "redirect_uri": redirect, "state": state,
              "response_type": "code"}
    if provider == "pinterest":
        params["scope"] = "pins:read,boards:read,user_accounts:read"
        endpoint = "https://www.pinterest.com/oauth/"
    else:
        endpoint = "https://sketchfab.com/oauth2/authorize/"
    return f"{endpoint}?{urlencode(params)}"


def _callback_value(target: str, path: str, state: str) -> tuple[str | None, bool]:
    url = urlsplit(target)
    if url.path != path:
        return None, False
    args = parse_qs(url.query, max_num_fields=12)
    if args.get("state") != [state]:
        return None, False
    if args.get("error"):
        raise PermissionError
    codes = args.get("code", [])
    if len(codes) == 1 and 1 <= len(codes[0]) <= 2048:
        return codes[0], True
    return None, False


def browser_code(provider: AccountSource, client_id: str, redirect: str) -> str:
    url = _loopback(redirect)
    state = secrets.token_urlsafe(32)
    received: list[str | ValueError] = []

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(4)

        def do_GET(self):
            try:
                code, accepted = _callback_value(self.path, url.path, state) if (
                    self.headers.get("Host", "").lower() == url.netloc.lower()
                ) else (None, False)
            except PermissionError:
                received.append(ValueError("账号授权已取消或平台拒绝授权"))
                code, accepted = None, False
            except ValueError:
                code, accepted = None, False
            if accepted and code:
                received.append(code)
            message = (b"Authorization code received. Return to the terminal to confirm your account."
                       if accepted else b"OAuth callback not accepted. Check the terminal.")
            self.send_response(200 if accepted else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            self.wfile.write(message)

    try:
        server = HTTPServer(("127.0.0.1", url.port), Callback)
    except OSError:
        raise ValueError("无法启动回调监听。请关闭占用端口的程序，或登记并使用其他回调地址") from None
    with server:
        server.timeout = 0.5
        auth_url = _authorization_url(provider, client_id, redirect, state)
        print("请在平台页面登录并授权。等待本机回调，最多 5 分钟。", flush=True)
        if not webbrowser.open(auth_url):
            print(auth_url, flush=True)
        deadline = time.monotonic() + 300
        while not received and time.monotonic() < deadline:
            server.handle_request()
    if not received:
        raise ValueError("未收到授权回调。请核对平台登记的回调地址并重试")
    if isinstance(received[0], ValueError):
        raise received[0]
    return received[0]


async def exchange_code(client: httpx.AsyncClient, provider: AccountSource, client_id: str,
                        secret: str, code: str, redirect: str) -> tuple[str, datetime | None]:
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect}
    if provider == "pinterest":
        endpoint, auth = "https://api.pinterest.com/v5/oauth/token", (client_id, secret)
    else:
        endpoint, auth = "https://sketchfab.com/oauth2/token/", None
        form.update(client_id=client_id, client_secret=secret)
    try:
        response = await client.post(endpoint, data=form, auth=auth, follow_redirects=False)
    except httpx.RequestError:
        raise ValueError("无法连接官方 OAuth 令牌接口") from None
    if not response.is_success:
        raise ValueError(f"令牌兑换失败（HTTP {response.status_code}）。请核对应用凭据和回调地址")
    try:
        data = response.json()
        token = data.get("access_token") if isinstance(data, dict) else None
        if not valid_token(token):
            raise ValueError
        seconds = data.get("expires_in")
        expiry = datetime.now(timezone.utc) + timedelta(seconds=int(seconds)) if seconds else None
    except (TypeError, ValueError, OverflowError):
        raise ValueError("官方 OAuth 接口未返回有效的访问令牌") from None
    return token, expiry
