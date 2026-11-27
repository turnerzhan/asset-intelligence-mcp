from collections.abc import Callable
from pathlib import PurePosixPath
from urllib.parse import quote, urlencode, urlsplit
import asyncio
import re
import time

from .core import (
    AssetError, CC0, DownloadPlan, Format, RemoteFile, Resolution, Settings,
    Source, asset_id_parts, license_info, model,
)
from .http import Network

POLY = "https://api.polyhaven.com"
DEV = "https://3dassets.dev/api/v1"
SI = "https://3d-api.si.edu/api/v1.0/content/file/search"
SKETCH = "https://api.sketchfab.com/v3"
PIN = "https://api.pinterest.com/v5"
PIN_SEARCH_FALLBACK_CODES = {400, 401, 403, 404, 405}
POLY_CREDIT = "Powered by Poly Haven"
SI_ID = re.compile(r"(?:3d_package:)?([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")


def obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def rows(value) -> list[dict]:
    if not isinstance(value, list):
        raise AssetError("upstream_data", "数据源结果列表结构异常")
    return [item for item in value if isinstance(item, dict)]


def https(value) -> str | None:
    if isinstance(value, str) and value.startswith("https://"):
        return value
    return None


def positive_size(value) -> int | None:
    return value if type(value) is int and value > 0 else None


def poly_model(identifier: str, data: dict) -> dict:
    return model(
        "polyhaven", identifier, data.get("name"), f"https://polyhaven.com/a/{identifier}",
        license_info({"slug": "cc0", "url": CC0}, "https://polyhaven.com/license"),
        creator=", ".join(obj(data.get("authors"))) or None,
        description=data.get("description"), preview=https(data.get("thumbnail_url")),
        provider_credit=POLY_CREDIT,
    )


def dev_model(data: dict) -> dict:
    slug = data.get("slug")
    if not isinstance(slug, str):
        raise AssetError("upstream_data", "3DAssets.dev 响应缺少 slug")
    asset_id_parts(f"3dassets:{slug}")
    contributor = obj(data.get("contributor"))
    return model(
        "3dassets", slug, data.get("title"), f"https://3dassets.dev/assets/{slug}",
        license_info(obj(data.get("license")), "https://3dassets.dev/docs"),
        creator=contributor.get("name") or contributor.get("username"),
        description=data.get("summary"), preview=https(data.get("thumbnailUrl")),
        downloadable=bool(https(data.get("cdnUrl"))) and data.get("status") == "published",
        ai_generated=data.get("aiGenerated"),
    )


def si_model(identifier: str, row: dict) -> dict:
    params = urlencode({"model_url": f"3d_package:{identifier}", "file_type": "glb"})
    return model(
        "smithsonian", identifier, row.get("title"), f"{SI}?{params}",
        license_info({"slug": "cc0", "url": CC0}, "https://3d.si.edu/open-source-resources"),
        creator="Smithsonian Institution",
    )


def sketch_model(data: dict) -> dict:
    identifier = data.get("uid")
    if not isinstance(identifier, str):
        raise AssetError("upstream_data", "Sketchfab 响应缺少模型 UID")
    asset_id_parts(f"sketchfab:{identifier}")
    images = obj(data.get("thumbnails")).get("images") or []
    return model(
        "sketchfab", identifier, data.get("name"),
        https(data.get("viewerUrl")) or f"https://sketchfab.com/models/{identifier}",
        license_info(obj(data.get("license")), f"{SKETCH}/models/{identifier}"),
        creator=obj(data.get("user")).get("username"),
        description=data.get("description"),
        preview=next((u for x in rows(images) if (u := https(x.get("url")))), None),
        downloadable=data.get("isDownloadable") is True,
        requires_download_auth=True,
    )


def si_groups(data: dict) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for row in rows(data.get("rows")):
        content = obj(row.get("content"))
        match = SI_ID.fullmatch(str(content.get("model_url") or ""))
        if (match and content.get("file_type") == "glb"
                and content.get("usage") == "Download3D" and https(content.get("uri"))):
            groups.setdefault(match[1], []).append(row)
    return groups


def require_url(value, source: str) -> str:
    if url := https(value):
        return url
    raise AssetError("upstream_data", f"{source} 未返回 HTTPS 文件地址")


def require_format(request: Format, available: tuple[str, ...]) -> str:
    if request == "auto":
        return available[0]
    if request not in available:
        raise AssetError("unsupported_format", f"该资源支持的下载格式：{', '.join(available)}")
    return request


class Providers:
    def __init__(self, network: Network, settings: Settings):
        self.net = network
        self.settings = settings
        self._poly_lock = asyncio.Lock()
        self._poly_cache: tuple[float, dict] = (0, {})

    async def search(self, source: Source, query: str, limit: int) -> list[dict]:
        methods: dict[str, Callable] = {
            "polyhaven": self._poly_search, "3dassets": self._dev_search,
            "smithsonian": self._si_search, "sketchfab": self._sketch_search,
        }
        return await methods[source](query, limit)

    async def _poly_search(self, query: str, limit: int) -> list[dict]:
        async with self._poly_lock:
            if self._poly_cache[0] < time.monotonic():
                data = await self.net.json(f"{POLY}/assets", params={"t": "models"})
                self._poly_cache = (time.monotonic() + 300, data)
            catalog = self._poly_cache[1]

        terms = re.findall(r"\w+", query.casefold())
        matches = []
        for identifier, row in catalog.items():
            if not isinstance(row, dict) or row.get("type") != 2:
                continue
            title = str(row.get("name") or identifier).casefold()
            tags = row.get("tags") or []
            haystack = " ".join([title, identifier, *tags, str(row.get("category") or ""),
                                 str(row.get("description") or "")]).casefold()
            if terms and all(term in haystack for term in terms):
                score = sum(3 if term in title else 1 for term in terms)
                matches.append((-score, title, identifier, row))
        matches.sort(key=lambda row: row[:3])
        return [poly_model(identifier, row) for _, _, identifier, row in matches[:limit]]

    async def _dev_search(self, query: str, limit: int) -> list[dict]:
        data = await self.net.json(f"{DEV}/assets", params={"q": query, "limit": limit})
        return [dev_model(row) for row in rows(data.get("data"))[:limit]]

    async def _si_search(self, query: str, limit: int) -> list[dict]:
        params = {"q": query, "file_type": "glb", "rows": max(50, limit * 10)}
        data = await self.net.json(SI, params=params)
        return [si_model(identifier, group[0])
                for identifier, group in list(si_groups(data).items())[:limit]]

    async def _sketch_search(self, query: str, limit: int) -> list[dict]:
        data = await self.net.json(
            f"{SKETCH}/search", params={
                "q": query, "type": "models", "downloadable": "true", "count": limit,
            },
        )
        return [sketch_model(row) for row in rows(data.get("results"))[:limit]]

    async def detail(self, source: Source, identifier: str) -> tuple[dict, dict | list]:
        if source == "polyhaven":
            data = await self.net.json(f"{POLY}/info/{identifier}")
            if data.get("type") != 2:
                raise AssetError("not_model", "该 Poly Haven 条目不是 3D 模型")
            return poly_model(identifier, data), data
        if source == "3dassets":
            payload = await self.net.json(f"{DEV}/assets/{identifier}")
            data = obj(payload.get("data"))
            if data.get("slug") != identifier:
                raise AssetError("upstream_data", "3DAssets.dev 返回了不匹配的模型")
            return dev_model(data), data
        if source == "smithsonian":
            data = await self.net.json(
                SI, params={"model_url": f"3d_package:{identifier}", "file_type": "glb", "rows": 100}
            )
            group = si_groups(data).get(identifier)
            if not group:
                raise AssetError("not_found", "Smithsonian 未返回该模型可下载的 GLB")
            return si_model(identifier, group[0]), group
        data = await self.net.json(f"{SKETCH}/models/{identifier}")
        if data.get("uid") != identifier:
            raise AssetError("upstream_data", "Sketchfab 返回了不匹配的模型")
        return sketch_model(data), data

    async def plan(self, source: Source, identifier: str, data: dict | list,
                   fmt: Format, resolution: Resolution) -> DownloadPlan:
        if source == "polyhaven":
            files = await self.net.json(f"{POLY}/files/{identifier}")
            available = tuple(
                key for key in ("gltf", "blend")
                if obj(obj(obj(files.get(key)).get(resolution)).get(key)).get("url")
            )
            if not available:
                raise AssetError("unsupported_format", f"Poly Haven 未提供 {resolution} 的可用格式")
            selected = require_format(fmt, available)
            entry = files[selected][resolution][selected]
            primary = self._poly_file(entry)
            dependencies = tuple(self._poly_file(obj(value), path)
                                 for path, value in obj(entry.get("include")).items())
            return DownloadPlan(selected, resolution, primary, dependencies)
        if source == "3dassets":
            require_format(fmt, ("glb",))
            remote = RemoteFile(require_url(data.get("cdnUrl"), source), "model.glb",
                                positive_size(obj(data.get("stats")).get("fileSize")))
            return DownloadPlan("glb", remote.url, remote)
        if source == "smithsonian":
            require_format(fmt, ("glb",))
            entries = [row["content"] for row in data]
            entry = min(entries, key=lambda x: (
                positive_size(x.get("file_size")) is None,
                positive_size(x.get("file_size")) or 0,
            ))
            url = require_url(entry.get("uri"), source)
            remote = RemoteFile(url, "model.glb", positive_size(entry.get("file_size")))
            return DownloadPlan("glb", url, remote)

        if not self.settings.sketchfab_token:
            raise AssetError(
                "credentials_required",
                "Sketchfab 下载需要用户 OAuth 授权。请在本机运行 python -m asset_intelligence connect sketchfab",
            )
        payload = await self.net.json(
            f"{SKETCH}/models/{identifier}/download", token=self.settings.sketchfab_token
        )
        available = tuple(key for key in ("glb", "gltf") if obj(payload.get(key)).get("url"))
        if not available:
            raise AssetError("not_downloadable", "Sketchfab 未提供 GLB 或 glTF 下载")
        selected = require_format(fmt, available)
        entry = payload[selected]
        url = require_url(entry.get("url"), source)
        archived = selected == "gltf" or urlsplit(url).path.lower().endswith(".zip")
        remote = RemoteFile(url, "download.zip" if archived else "model.glb",
                            positive_size(entry.get("size")))
        return DownloadPlan(selected, str(data.get("updatedAt") or "default"), remote, archived=archived)

    @staticmethod
    def _poly_file(data: dict, path: str | None = None) -> RemoteFile:
        url = require_url(data.get("url"), "polyhaven")
        filename = path if path is not None else PurePosixPath(urlsplit(url).path).name
        return RemoteFile(url, filename, positive_size(data.get("size")), data.get("md5"))

    async def pinterest(self, query: str, limit: int, country: str,
                        mode: str, bookmark: str | None) -> dict:
        url = "https://www.pinterest.com/search/pins/?" + urlencode({"q": query})
        result = {"query": query, "browser_url": url, "scope": "browser", "pins": [],
                  "next_bookmark": None, "api_errors": []}
        if mode == "browser":
            return result
        token = self.settings.pinterest_token
        if not token:
            result["api_errors"].append({"code": "credentials_required",
                                         "message": "未配置有效的 Pinterest 访问令牌。请在本机运行 "
                                                    "python -m asset_intelligence connect pinterest"})
            return result

        endpoints = {
            "partner": ("/search/partner/pins", {
                "term": query, "country_code": country, "limit": min(limit, 10),
            }),
            "account": ("/search/pins", {"query": query}),
            "account_list": ("/pins", {"page_size": limit}),
        }
        scopes = ("partner", "account", "account_list") if mode == "auto" else (mode,)
        for scope in scopes:
            endpoint, params = endpoints[scope]
            if bookmark:
                params["bookmark"] = bookmark
            try:
                data = await self.net.json(f"{PIN}{endpoint}", params=params, token=token)
                items = rows(data.get("items"))
            except AssetError as error:
                result["api_errors"].append({"scope": scope, **error.as_dict()})
                if (scope != "account_list" and mode == "auto"
                        and error.status in PIN_SEARCH_FALLBACK_CODES):
                    continue
                return result
            if scope == "account_list":
                result["scanned_count"] = len(items)
                terms = query.casefold().split()
                items = [item for item in items if self._matches_pin(item, terms)]
            # Account search controls its own page size. Preserve the page so that
            # advancing with the provider bookmark does not skip any pins.
            result.update(scope=scope, pins=[self._pin(item) for item in items],
                          next_bookmark=data.get("bookmark") or None)
            return result
        return result

    @staticmethod
    def _matches_pin(item: dict, terms: list[str]) -> bool:
        text = " ".join(str(item.get(key) or "") for key in ("title", "description", "alt_text"))
        text = text.casefold()
        return all(term in text for term in terms)

    @staticmethod
    def _pin(row: dict) -> dict:
        identifier = str(row.get("id") or "")
        media = obj(row.get("media"))
        images = obj(media.get("images"))
        preview = next((u for image in images.values()
                        if (u := https(obj(image).get("url")))), None)
        return {
            "pin_id": identifier, "title": row.get("title") or "",
            "description": (row.get("description") or "")[:500],
            "pin_url": f"https://www.pinterest.com/pin/{quote(identifier, safe='')}/" if identifier else None,
            "preview_url": preview, "destination_url": https(row.get("link")),
            "use": "reference", "license": "UNKNOWN",
        }

