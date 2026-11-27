import argparse
import asyncio
from datetime import datetime
from getpass import GetPassWarning, getpass
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import sys
import warnings

import httpx
import tomlkit

from .accounts import check_account, configured_token
from .core import AssetError, ENV_NAMES
from .credentials import write_pinterest_token, write_token
from .http import Network
from .oauth import DEFAULT_REDIRECT, browser_code, exchange_code

SERVER_KEY = "asset-intelligence"


def configure(path: Path, python: str, replace: bool, blender: Path | None = None) -> str:
    raw = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    doc = tomlkit.parse(raw)
    servers = doc.setdefault("mcp_servers", tomlkit.table())
    entry = {
        "command": python, "args": ["-m", "asset_intelligence", "serve"],
        "env_vars": list(ENV_NAMES), "startup_timeout_sec": 20, "tool_timeout_sec": 420,
    }
    existing = servers.get(SERVER_KEY)
    if blender is not None:
        env = dict(existing.get("env", {})) if isinstance(existing, dict) else {}
        env["BLENDER_EXECUTABLE"] = str(blender)
        entry["env"] = env
    if existing is not None and not replace:
        same_command = existing.get("command") == entry["command"] and existing.get("args") == entry["args"]
        same_blender = blender is None or existing.get("env", {}).get("BLENDER_EXECUTABLE") == str(blender)
        if same_command and same_blender:
            return "already_configured"
        raise ValueError("已存在同名 MCP 项。使用 --replace 更新该项，或手动合并。")
    if isinstance(existing, dict):
        existing.update(entry)
    else:
        servers[SERVER_KEY] = tomlkit.item(entry)

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                prefix=".asset-mcp-", dir=path.parent) as handle:
            temporary = Path(handle.name)
            handle.write(tomlkit.dumps(doc))
        if path.exists():
            temporary.chmod(path.stat().st_mode)
        if (path.read_text(encoding="utf-8-sig") if path.exists() else "") != raw:
            raise ValueError("配置在写入期间发生变化，请重试")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return "configured"


def _secret(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass(prompt).strip()


async def _account_command(args) -> bool:
    provider = args.provider
    variable = f"{provider.upper()}_ACCESS_TOKEN"
    connecting = args.action == "connect"
    if args.model_id and provider != "sketchfab":
        raise ValueError("--model-id 只适用于 Sketchfab")
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        expiry = None
        if not connecting:
            token = configured_token(provider)
        elif args.token:
            expiry = datetime.fromisoformat(args.expires_at) if args.expires_at else None
            token = _secret("请输入该账号的官方 OAuth 访问令牌：")
        else:
            if args.expires_at:
                raise ValueError("--expires-at 只用于导入已有令牌，OAuth 模式采用平台返回的有效期")
            redirect = args.redirect_uri or DEFAULT_REDIRECT[provider]
            print(f"请在你自己的开发者应用中登记此完整回调地址：{redirect}")
            client_id = input("应用 Client ID（Pinterest 为 App ID）：").strip()
            secret = _secret("应用 Client Secret（Pinterest 为 App Secret）：")
            if not client_id or not secret:
                raise ValueError("Client ID 和 Client Secret 均为必要的应用凭据")
            code = browser_code(provider, client_id, redirect)
            token, expiry = await exchange_code(client, provider, client_id, secret, code, redirect)
            del secret, code

        account = await check_account(Network(client), provider, token, args.model_id)
    print(f"已验证 {provider} 账号 {account.username}")
    print(f"{account.capability} {'可用' if account.allowed else '未通过'}"
          + (f"（HTTP {account.http_status}）" if account.http_status else ""))
    if not connecting:
        origin = f"环境变量 {variable}" if os.environ.get(variable, "").strip() else "系统凭据存储"
        print(f"令牌来源为{origin}")
        return account.allowed
    if not account.allowed:
        return False
    if input("确认这是你要连接的账号并保存令牌？[y/N] ").strip().casefold() not in ("y", "yes"):
        print("已取消保存")
        return False
    write_token(provider, token, expiry)
    print("令牌已保存在当前用户的系统凭据存储中。请重新启动 MCP 服务。")
    if os.environ.get(variable, "").strip():
        print(f"当前 {variable} 环境变量优先。移除旧变量后，新保存的令牌才会生效。")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(prog="asset-intelligence-mcp")
    commands = parser.add_subparsers(dest="action")
    commands.add_parser("serve", help="启动 MCP stdio 服务")
    cfg = commands.add_parser("configure-codex", help="配置本地 Codex MCP")
    cfg.add_argument("--config", type=Path, help="指定 config.toml 路径")
    cfg.add_argument("--replace", action="store_true", help="更新已有的同名服务器项")
    cfg.add_argument("--blender-executable", type=Path, help="Blender 可执行文件路径")
    cred = commands.add_parser("store-pinterest-token", help="将令牌保存到 Windows 凭据管理器")
    cred.add_argument("--expires-at", help="令牌到期时间，ISO 8601 格式且包含时区")
    connect = commands.add_parser("connect", help="使用自己的应用 OAuth 授权，或导入并验证已有令牌")
    check = commands.add_parser("check-account", help="核对当前配置的账号和 API 能力")
    for command in (connect, check):
        command.add_argument("provider", choices=("pinterest", "sketchfab"))
        command.add_argument("--model-id", help="用指定的 Sketchfab 模型 UID 验证下载权限")
    connect.add_argument("--token", action="store_true", help="通过隐藏输入导入已有 OAuth 访问令牌")
    connect.add_argument("--redirect-uri", help="开发者平台登记的完整本机回调地址")
    connect.add_argument("--expires-at", help="已有令牌的 ISO 8601 到期时间，须包含时区")
    args = parser.parse_args()
    if args.action == "configure-codex":
        codex_path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        path = (args.config or codex_path / "config.toml").expanduser().resolve()
        try:
            blender = args.blender_executable.expanduser().resolve() if args.blender_executable else None
            if blender is not None and not blender.is_file():
                raise ValueError("指定的 Blender 可执行文件不存在")
            state = configure(path, sys.executable, args.replace, blender)
        except (OSError, ValueError, TypeError, tomlkit.exceptions.TOMLKitError) as exc:
            parser.exit(2, f"配置失败：{exc}\n")
        print(f"{state}  {path}")
        return

    if args.action == "store-pinterest-token":
        try:
            expires_at = datetime.fromisoformat(args.expires_at) if args.expires_at else None
            token = _secret("Pinterest 访问令牌：")
            write_pinterest_token(token, expires_at)
        except (ValueError, EOFError, GetPassWarning) as exc:
            parser.exit(2, f"无法保存令牌：{exc}\n")
        print("已保存 Pinterest 令牌")
        return

    if args.action in ("connect", "check-account"):
        try:
            success = asyncio.run(_account_command(args))
        except (AssetError, ValueError, EOFError, GetPassWarning) as exc:
            parser.exit(2, f"账号配置或验证失败：{exc}\n")
        raise SystemExit(0 if success else 2)

    from .server import mcp
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

