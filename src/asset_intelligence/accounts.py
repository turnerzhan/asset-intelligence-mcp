"""Validate provider account identity and capabilities using official APIs."""
from dataclasses import dataclass
import re

from .core import AssetError, Settings, asset_id_parts
from .credentials import AccountSource, valid_token
from .http import Network
from .providers import PIN, SKETCH


@dataclass(frozen=True)
class AccountCheck:
    username: str
    capability: str
    allowed: bool
    http_status: int | None = None


def configured_token(provider: AccountSource) -> str:
    settings = Settings.from_env()
    return settings.pinterest_token if provider == "pinterest" else settings.sketchfab_token


async def check_account(network: Network, provider: AccountSource, token: str,
                        model_id: str | None = None) -> AccountCheck:
    if not valid_token(token):
        raise ValueError("访问令牌缺失或格式无效。请运行 connect 连接自己的账号")
    identity = f"{PIN}/user_account" if provider == "pinterest" else f"{SKETCH}/me"
    data = await network.json(identity, token=token)
    username = data.get("username")
    if not isinstance(username, str) or not re.fullmatch(r"[\w.-]{1,120}", username):
        raise ValueError("官方接口未返回可核对的用户名，无法确认该令牌属于哪个账号")
    if provider == "pinterest":
        endpoint, params = f"{PIN}/pins", {"page_size": 1}
        capability = "list_own_pins"
    elif model_id:
        source, identifier = asset_id_parts(model_id if ":" in model_id else f"sketchfab:{model_id}")
        if source != "sketchfab":
            raise ValueError("请提供 Sketchfab 的模型 UID")
        endpoint, params = f"{SKETCH}/models/{identifier}/download", None
        capability = "model_download"
    else:
        return AccountCheck(username, "identity", True)

    try:
        capability_data = await network.json(endpoint, params=params, token=token)
    except AssetError as error:
        if error.status in (400, 401, 403, 404):
            return AccountCheck(username, capability, False, error.status)
        raise
    if provider == "pinterest":
        allowed = isinstance(capability_data.get("items"), list)
    else:
        allowed = any(isinstance(details, dict) and bool(details.get("url"))
                      for key, details in capability_data.items() if key in ("glb", "gltf"))
    return AccountCheck(username, capability, allowed, 200)
