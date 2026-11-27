from pathlib import Path
import asyncio
import sys
import tomllib

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from asset_intelligence.__main__ import configure

TOOLS = {"source_status", "search_assets", "search_pinterest", "check_license",
         "download_asset", "list_local_assets", "get_local_asset", "import_to_blender"}


def test_config_preserves_existing_settings(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('# keep this comment\nmodel = "local"\n[mcp_servers.other]\ncommand = "other"\n',
                    encoding="utf-8")
    assert configure(path, sys.executable, False) == "configured"
    assert configure(path, sys.executable, False) == "already_configured"
    original = path.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="同名"):
        configure(path, "another", False)
    assert path.read_text(encoding="utf-8") == original
    assert configure(path, "another", True) == "configured"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert "keep this comment" in original
    assert data["model"] == "local" and data["mcp_servers"]["other"]["command"] == "other"
    entry = data["mcp_servers"]["asset-intelligence"]
    assert entry["command"] == "another" and entry["args"] == ["-m", "asset_intelligence", "serve"]
    assert "PINTEREST_ACCESS_TOKEN" in entry["env_vars"]
    assert "env" not in entry


def test_invalid_toml_is_preserved(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("invalid = [", encoding="utf-8")
    with pytest.raises(ValueError):
        configure(path, sys.executable, False)
    assert path.read_text(encoding="utf-8") == "invalid = ["


def test_config_sets_blender_without_removing_other_environment(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[mcp_servers.asset-intelligence.env]\nHTTP_PROXY = "http://local"\n',
                    encoding="utf-8")
    blender = tmp_path / "Blender" / "blender.exe"
    assert configure(path, sys.executable, True, blender) == "configured"
    assert configure(path, sys.executable, False, blender) == "already_configured"
    entry = tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"]["asset-intelligence"]
    assert entry["env"] == {"HTTP_PROXY": "http://local", "BLENDER_EXECUTABLE": str(blender)}


def test_stdio_client_roundtrip(tmp_path):
    server = StdioServerParameters(command=sys.executable, args=["-m", "asset_intelligence", "serve"],
                                   env={"ASSET_INTELLIGENCE_HOME": str(tmp_path)})

    async def run():
        async with asyncio.timeout(30):
            async with stdio_client(server) as (read, write):
                async with ClientSession(read, write) as session:
                    info = await session.initialize()
                    assert info.serverInfo.name == "Asset Intelligence"
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    assert set(tools) == TOOLS
                    assert tools["download_asset"].annotations.readOnlyHint is False
                    status = await session.call_tool("source_status", {})
                    assert Path(status.structuredContent["library_root"]) == tmp_path / "library"
                    library = await session.call_tool("list_local_assets", {})
                    assert library.structuredContent["items"] == []
                    pins = await session.call_tool("search_pinterest", {"query": "木椅", "mode": "browser"})
                    assert pins.structuredContent["scope"] == "browser"
                    error = await session.call_tool("check_license", {"asset_id": "not an id"})
                    assert error.structuredContent["error"]["code"] == "invalid_id"
                    rejected = await session.call_tool("search_assets", {"query": "chair", "limit_per_source": 100})
                    assert rejected.isError

    asyncio.run(run())

