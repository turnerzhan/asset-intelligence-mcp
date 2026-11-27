import asyncio

import httpx

from .blender import blender_executable, import_asset
from .core import AssetError, Format, Purpose, Resolution, Settings, Source, SOURCES, assessment, asset_id_parts
from .http import Network
from .library import Library
from .providers import POLY_CREDIT, Providers


class AssetService:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.settings = settings
        self.net = Network(client)
        self.providers = Providers(self.net, settings)
        self.library = Library(settings.root)

    def status(self) -> dict:
        return {
            "sources": list(SOURCES), "library_root": str(self.library.root),
            "pinterest_token_configured": bool(self.settings.pinterest_token),
            "sketchfab_token_configured": bool(self.settings.sketchfab_token),
            "blender_executable": blender_executable(self.settings),
            "max_download_bytes": self.settings.max_bytes,
            "polyhaven_credit": POLY_CREDIT,
        }

    async def search(self, query: str, sources: list[Source] | None, limit: int,
                     purpose: Purpose | None, share_adaptations: bool) -> dict:
        query = checked_query(query)
        selected = list(dict.fromkeys(sources or SOURCES))

        async def search_source(source):
            try:
                items = await self.providers.search(source, query, limit)
            except AssetError as error:
                return source, [], error.as_dict()
            if purpose is not None:
                items = [item for item in items if assessment(item, purpose, share_adaptations)["allowed"]]
            return source, items, None

        results = await asyncio.gather(*(search_source(source) for source in selected))
        return {
            "query": query,
            "items": [item for _, items, _ in results for item in items],
            "sources": {source: {"count": len(items), "error": error}
                        for source, items, error in results},
        }

    async def check(self, asset_id: str, purpose: Purpose, share_adaptations: bool) -> dict:
        source, identifier = asset_id_parts(asset_id)
        asset, _ = await self.providers.detail(source, identifier)
        return {"asset": asset, "assessment": assessment(asset, purpose, share_adaptations)}

    async def download(self, asset_id: str, purpose: Purpose, share_adaptations: bool,
                       fmt: Format, resolution: Resolution) -> dict:
        source, identifier = asset_id_parts(asset_id)
        asset, raw = await self.providers.detail(source, identifier)
        check = assessment(asset, purpose, share_adaptations)
        if not check["allowed"]:
            raise AssetError("license_blocked", "；".join(check["reasons"]))
        if not asset["downloadable"]:
            raise AssetError("not_downloadable", "数据源未开放此模型的下载")
        plan = await self.providers.plan(source, identifier, raw, fmt, resolution)
        entry = await self.library.store(self.net, asset, plan, self.settings.max_bytes)
        # Keep current provider terms visible even when the local bytes were reusable.
        return {**entry, "current_asset": asset, "assessment": check}

    async def blender(self, local_id: str, purpose: Purpose, share_adaptations: bool) -> dict:
        entry = await asyncio.to_thread(self.library.get, local_id, True)
        check = assessment(entry["asset"], purpose, share_adaptations)
        if not check["allowed"]:
            raise AssetError("license_blocked", "；".join(check["reasons"]))
        return await import_asset(self.settings, self.library, entry)


def checked_query(query: str) -> str:
    cleaned = query.strip()
    if not 1 <= len(cleaned) <= 200:
        raise AssetError("invalid_query", "搜索词应包含 1 至 200 个字符")
    return cleaned

