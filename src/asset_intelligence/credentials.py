"""Keep supported OAuth tokens in the current user's OS credential store."""
from datetime import datetime, timezone
import json
import sys
from typing import Literal

AccountSource = Literal["pinterest", "sketchfab"]
SERVICE_NAME = "Asset Intelligence MCP"
PINTEREST_TARGET = f"{SERVICE_NAME}/Pinterest"


def _windows_store():
    if sys.platform != "win32":
        return None
    try:
        import win32cred
        from pywintypes import error
    except ImportError:
        return None
    return win32cred, error


def valid_token(token: object) -> bool:
    return (isinstance(token, str) and 16 <= len(token) <= 2000
            and token.isascii() and token.isprintable()
            and not any(character.isspace() for character in token))


def _system_keyring():
    try:
        from keyring.errors import KeyringError
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
        elif sys.platform.startswith("linux"):
            from keyring.backends.SecretService import Keyring
        else:
            return None
        return Keyring(), KeyringError
    except ImportError:
        return None


def _target(provider: AccountSource) -> str:
    return PINTEREST_TARGET if provider == "pinterest" else f"{SERVICE_NAME}/Sketchfab"


def write_token(provider: AccountSource, token: str, expires_at: datetime | None = None) -> None:
    if not valid_token(token):
        raise ValueError("访问令牌格式无效")
    if expires_at is not None and (
        expires_at.utcoffset() is None or expires_at <= datetime.now(timezone.utc)
    ):
        raise ValueError("到期时间必须带时区并晚于当前时间")
    blob = json.dumps({
        "token": token,
        "expires_at": expires_at.astimezone(timezone.utc).isoformat() if expires_at else None,
    })
    if backend := _windows_store():
        store, store_error = backend
        try:
            store.CredWrite({
                "Type": store.CRED_TYPE_GENERIC, "TargetName": _target(provider),
                "UserName": f"{provider} OAuth", "CredentialBlob": blob,
                "Persist": store.CRED_PERSIST_LOCAL_MACHINE,
            }, 0)
            return
        except (OSError, store_error):
            raise ValueError("无法写入 Windows 凭据管理器") from None
    if backend := _system_keyring():
        store, store_error = backend
        try:
            store.set_password(SERVICE_NAME, provider, blob)
            return
        except (OSError, RuntimeError, store_error):
            raise ValueError("无法保存令牌。请启动并解锁系统钥匙串，或通过环境变量配置") from None
    raise ValueError("系统凭据存储不可用，请通过环境变量配置")


def _read_blob(provider: AccountSource) -> str | bytes | None:
    if backend := _windows_store():
        store, store_error = backend
        try:
            return store.CredRead(_target(provider), store.CRED_TYPE_GENERIC, 0)["CredentialBlob"]
        except (OSError, store_error, KeyError):
            return None
    if backend := _system_keyring():
        store, store_error = backend
        try:
            return store.get_password(SERVICE_NAME, provider)
        except (OSError, RuntimeError, store_error):
            return None
    return None


def read_token(provider: AccountSource) -> str:
    try:
        data = json.loads(_read_blob(provider) or "")
        if not isinstance(data, dict) or not valid_token(data.get("token")):
            return ""
        if expiry := data.get("expires_at"):
            expires_at = datetime.fromisoformat(expiry)
            if expires_at.utcoffset() is None or expires_at <= datetime.now(timezone.utc):
                return ""
        return data["token"]
    except (TypeError, ValueError):
        return ""


def write_pinterest_token(token: str, expires_at: datetime | None = None) -> None:
    write_token("pinterest", token, expires_at)


def read_pinterest_token() -> str:
    return read_token("pinterest")
