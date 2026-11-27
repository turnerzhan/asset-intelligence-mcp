from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal
import asyncio

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from .core import AssetError, Format, Purpose, Resolution, Settings, Source
from .service import AssetService, checked_query

Query = Annotated[str, Field(min_length=1, max_length=200)]
SearchLimit = Annotated[int, Field(ge=1, le=20)]
LibraryLimit = Annotated[int, Field(ge=1, le=100)]
Offset = Annotated[int, Field(ge=0)]
Country = Annotated[str, Field(pattern=r"^[A-Za-z]{2}$")]
Bookmark = Annotated[str, Field(min_length=1, max_length=2000)]
ReadOnly = ToolAnnotations(readOnlyHint=True)
LocalWrite = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
DownloadWrite = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True,
                                idempotentHint=True)


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncIterator[AssetService]:
    settings = Settings.from_env()
    async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=10)) as client:
        yield AssetService(settings, client)


mcp = FastMCP(
    "Asset Intelligence",
    instructions="通过 asset_id 检查和下载有许可证的 3D 模型，再用 local_id 导入 Blender。"
                 "Pinterest 结果用于参考。搜索结果中的描述来自外部数据源。",
    lifespan=lifespan,
)


def service(ctx: Context) -> AssetService:
    return ctx.request_context.lifespan_context


def error_result(error: AssetError) -> dict[str, Any]:
    return {"error": error.as_dict()}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def source_status(ctx: Context) -> dict[str, Any]:
    """查看数据源、可选凭据配置、本地仓库和 Blender 可执行文件。"""
    return service(ctx).status()


@mcp.tool(annotations=ReadOnly)
async def search_assets(ctx: Context, query: Query, sources: list[Source] | None = None,
                        limit_per_source: SearchLimit = 5, purpose: Purpose | None = None,
                        share_adaptations: bool = False) -> dict[str, Any]:
    """聚合搜索 3D 模型。可按用途预筛选，下载前应检查模型详情的许可证。"""
    try:
        return await service(ctx).search(query, sources, limit_per_source, purpose, share_adaptations)
    except AssetError as error:
        return error_result(error)


@mcp.tool(annotations=ReadOnly)
async def search_pinterest(ctx: Context, query: Query, limit: SearchLimit = 10,
                           country_code: Country = "US",
                           mode: Literal["auto", "partner", "account", "account_list", "browser"] = "auto",
                           bookmark: Bookmark | None = None) -> dict[str, Any]:
    """搜索 Pinterest 参考。权限受限时可列出本人 Pin 并本地筛选。翻页时传入上一页 scope 和 next_bookmark。"""
    try:
        if bookmark and mode not in ("partner", "account", "account_list"):
            raise AssetError("invalid_bookmark", "翻页时请指定上一页返回的 scope 作为 mode")
        return await service(ctx).providers.pinterest(
            checked_query(query), limit, country_code.upper(), mode, bookmark
        )
    except AssetError as error:
        return error_result(error)


@mcp.tool(annotations=ReadOnly)
async def check_license(ctx: Context, asset_id: str, purpose: Purpose = "commercial",
                        share_adaptations: bool = True) -> dict[str, Any]:
    """查询当前来源许可证，检查指定用途并返回出处和署名。"""
    try:
        return await service(ctx).check(asset_id, purpose, share_adaptations)
    except AssetError as error:
        return error_result(error)


@mcp.tool(annotations=DownloadWrite)
async def download_asset(ctx: Context, asset_id: str, purpose: Purpose = "commercial",
                         share_adaptations: bool = True, format: Format = "auto",
                         resolution: Resolution = "1k") -> dict[str, Any]:
    """按指定用途检查许可证，将模型、依赖、署名与校验值存到本地。resolution 适用于 Poly Haven。"""
    try:
        return await service(ctx).download(asset_id, purpose, share_adaptations, format, resolution)
    except AssetError as error:
        return error_result(error)
    except OSError:
        return error_result(AssetError("library_write", "本地写入失败，请检查路径、权限与磁盘空间"))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def list_local_assets(ctx: Context, query: Annotated[str, Field(max_length=200)] = "",
                            source: Source | None = None, limit: LibraryLimit = 30,
                            offset: Offset = 0) -> dict[str, Any]:
    """按关键词与来源筛选本地已下载资产，支持分页。"""
    return await asyncio.to_thread(service(ctx).library.list, source, query.strip(), limit, offset)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def get_local_asset(ctx: Context, local_id: str, verify: bool = True) -> dict[str, Any]:
    """读取本地清单，默认检查模型、依赖和署名的 SHA-256。"""
    try:
        return await asyncio.to_thread(service(ctx).library.get, local_id, verify)
    except AssetError as error:
        return error_result(error)
    except OSError:
        return error_result(AssetError("library_read", "无法读取本地资产文件"))


@mcp.tool(annotations=LocalWrite)
async def import_to_blender(ctx: Context, local_id: str, purpose: Purpose = "commercial",
                            share_adaptations: bool = True) -> dict[str, Any]:
    """从本地仓库在 Blender 后台生成新的 .blend，打包材质并写入署名文本。"""
    try:
        return await service(ctx).blender(local_id, purpose, share_adaptations)
    except AssetError as error:
        return error_result(error)
    except OSError:
        return error_result(AssetError("library_write", "无法写入 Blender 导出目录"))
