import asyncio
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import hashlib

import httpx

from .core import AssetError, RemoteFile

USER_AGENT = "AssetIntelligenceMCP/1.0"
DOWNLOAD_HOSTS = {
    "polyhaven": {"dl.polyhaven.org", "cdn.polyhaven.com"},
    "3dassets": {"cdn.3dassets.dev"},
    "smithsonian": {"3d-api.si.edu", "3d.si.edu", "svs.si.edu", "ids.si.edu"},
    "sketchfab": {
        "media.sketchfab.com", "static.sketchfab.com", "sketchfab-prod-media.s3.amazonaws.com",
        "sketchfab-prod-media.s3.us-east-1.amazonaws.com",
    },
}
RETRYABLE = {429, 500, 502, 503, 504}


def permitted_url(url: str, source: str) -> None:
    try:
        parsed = urlsplit(url)
        if (parsed.scheme == "https" and parsed.hostname in DOWNLOAD_HOSTS[source]
                and parsed.port in (None, 443) and parsed.username is None
                and parsed.password is None and not parsed.fragment):
            return
    except ValueError:
        pass
    raise AssetError("invalid_download_url", "下载地址或重定向不在该数据源的 HTTPS 主机列表中")


def remote_error(status: int) -> AssetError:
    return AssetError("upstream_http", f"数据源返回 HTTP {status}", status)


class Network:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def json(self, url: str, *, params: dict | None = None, token: str = "") -> dict:
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        for attempt in range(2):
            try:
                response = await self.client.get(
                    url, params=params, headers=headers, follow_redirects=False
                )
            except httpx.RequestError:
                if attempt == 0:
                    await asyncio.sleep(0.3)
                    continue
                raise AssetError("upstream_network", "连接数据源失败或请求超时") from None
            if response.status_code in RETRYABLE and attempt == 0:
                retry_after = response.headers.get("retry-after", "")
                if response.status_code == 429 and (not retry_after.isdigit() or int(retry_after) > 2):
                    raise remote_error(response.status_code)
                await asyncio.sleep(int(retry_after) if retry_after.isdigit() and len(retry_after) < 2 else 0.4)
                continue
            if not response.is_success:
                raise remote_error(response.status_code)
            try:
                data = response.json()
            except ValueError:
                raise AssetError("upstream_data", "数据源未返回有效 JSON") from None
            if not isinstance(data, dict):
                raise AssetError("upstream_data", "数据源 JSON 顶层结构异常")
            return data

    async def download(self, source: str, remote: RemoteFile, target: Path, maximum: int) -> dict:
        if remote.size is not None and remote.size > maximum:
            raise AssetError("size_limit", "下载超出配置的体积上限")
        url = remote.url
        for _ in range(5):
            permitted_url(url, source)
            try:
                async with self.client.stream(
                    "GET", url, follow_redirects=False, headers={"User-Agent": USER_AGENT}
                ) as response:
                    if response.is_redirect and response.headers.get("location"):
                        url = urljoin(url, response.headers["location"])
                        continue
                    if not response.is_success:
                        raise remote_error(response.status_code)
                    if response.headers.get("content-type", "").split(";")[0].lower() == "text/html":
                        raise AssetError("invalid_file", "下载端点返回了网页")
                    size_header = response.headers.get("content-length", "")
                    if size_header.isdigit() and int(size_header) > maximum:
                        raise AssetError("size_limit", "下载超出配置的体积上限")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    total = 0
                    digest = hashlib.sha256()
                    md5 = hashlib.md5(usedforsecurity=False) if remote.md5 else None
                    with target.open("xb") as output:
                        async for chunk in response.aiter_bytes(65536):
                            total += len(chunk)
                            if total > maximum:
                                raise AssetError("size_limit", "下载超出配置的体积上限")
                            digest.update(chunk)
                            if md5:
                                md5.update(chunk)
                            output.write(chunk)
                    if not total or (remote.size is not None and remote.size != total):
                        raise AssetError("invalid_file", "文件为空或体积与数据源声明不符")
                    if md5 and md5.hexdigest() != remote.md5.lower():
                        raise AssetError("checksum", "文件的 MD5 与数据源声明不符")
                    return {"size": total, "sha256": digest.hexdigest()}
            except httpx.RequestError:
                raise AssetError("upstream_network", "下载连接失败或超时") from None
        raise AssetError("redirect_limit", "下载重定向次数过多")

