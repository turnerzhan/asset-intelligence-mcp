from pathlib import Path
import asyncio
import os
import subprocess
import sys

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from asset_intelligence.blender import blender_executable
from asset_intelligence.core import Settings
from asset_intelligence.service import AssetService

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("ASSET_RUN_LIVE") != "1", reason="设置 ASSET_RUN_LIVE=1 启用联网测试"),
]


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_INTELLIGENCE_HOME", str(tmp_path))
    settings = Settings.from_env()

    def execute(operation):
        async def run():
            async with httpx.AsyncClient(timeout=httpx.Timeout(25, connect=10)) as client:
                return await operation(AssetService(settings, client))
        return asyncio.run(run())

    return settings, execute


@pytest.mark.parametrize(("source", "query"), [
    ("polyhaven", "wooden table"), ("3dassets", "bench"),
    ("smithsonian", "crab"), ("sketchfab", "chair"),
])
def test_live_search_and_detail(live, source, query):
    _, execute = live

    async def run(service):
        result = await service.search(query, [source], 5, None, False)
        assert result["sources"][source]["error"] is None, result
        assert result["items"], result
        asset = result["items"][0]
        detail = await service.check(asset["asset_id"], "personal", False)
        assert detail["asset"]["asset_id"] == asset["asset_id"]
        assert detail["asset"]["license"]["code"] != "UNKNOWN", detail

    execute(run)


@pytest.mark.parametrize(("source", "query", "fmt"), [
    ("polyhaven", "wooden table", "gltf"),
    ("3dassets", "bench", "glb"),
    ("smithsonian", "crab", "glb"),
])
def test_live_public_download(live, source, query, fmt):
    _, execute = live

    async def run(service):
        result = await service.search(query, [source], 2, "commercial", True)
        assert result["items"], result
        entry = await service.download(result["items"][0]["asset_id"], "commercial", True, fmt, "1k")
        assert entry["format"] == fmt
        assert Path(entry["path"]).stat().st_size > 100
        assert service.library.get(entry["local_id"], verify=True)["verified"]
        assert service.library.list(source, "", 5, 0)["total"] == 1

    execute(run)


def test_live_mcp_download_pipeline(tmp_path):
    env = {"ASSET_INTELLIGENCE_HOME": str(tmp_path)}
    executable = blender_executable(Settings.from_env())
    if executable:
        env["BLENDER_EXECUTABLE"] = executable
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "asset_intelligence", "serve"],
        env=env,
    )

    async def run():
        async with asyncio.timeout(120):
            async with stdio_client(server) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()

                    async def call(name, arguments):
                        response = await session.call_tool(name, arguments)
                        assert not response.isError, response
                        result = response.structuredContent
                        assert "error" not in result, result
                        return result

                    search = await call("search_assets", {
                        "query": "bench", "sources": ["3dassets"],
                        "limit_per_source": 1, "purpose": "commercial",
                    })
                    assert search["items"], search
                    asset_id = search["items"][0]["asset_id"]
                    checked = await call("check_license", {"asset_id": asset_id})
                    assert checked["assessment"]["allowed"]
                    downloaded = await call("download_asset", {"asset_id": asset_id})
                    local_id = downloaded["local_id"]
                    asset = await call("get_local_asset", {"local_id": local_id})
                    assert asset["verified"] and Path(asset["path"]).is_file()
                    listed = await call("list_local_assets", {"source": "3dassets"})
                    assert [item["local_id"] for item in listed["items"]] == [local_id]
                    if executable:
                        exported = await call("import_to_blender", {"local_id": local_id})
                        assert Path(exported["blend_path"]).is_file()

    asyncio.run(run())


@pytest.mark.parametrize("fmt", ["gltf", "blend", "glb"])
def test_live_blender(live, fmt, tmp_path):
    settings, execute = live
    executable = blender_executable(settings)
    if not executable:
        pytest.skip("设置 BLENDER_EXECUTABLE 后可验证真实 Blender")

    async def run(service):
        asset_id = "polyhaven:wooden_table_02"
        if fmt == "glb":
            search = await service.search("bench", ["3dassets"], 1, "commercial", True)
            assert search["items"], search
            asset_id = search["items"][0]["asset_id"]
        entry = await service.download(asset_id, "commercial", True, fmt, "1k")
        return await service.blender(entry["local_id"], "commercial", True)

    result = execute(run)
    path = Path(result["blend_path"])
    assert path.is_file() and path.stat().st_size > 10000
    script = tmp_path / "inspect_blend.py"
    script.write_text(
        "import bpy\n"
        "assert any(o.type == 'MESH' for o in bpy.context.scene.objects)\n"
        "texts = [t for t in bpy.data.texts if t.name.startswith('Asset Intelligence - Attribution')]\n"
        "assert any('License evidence:' in t.as_string() for t in texts)\n"
        "images = [i for i in bpy.data.images if i.source == 'FILE' and i.filepath]\n"
        "assert all(i.packed_file for i in images), [i.name for i in images if not i.packed_file]\n",
        encoding="utf-8",
    )
    inspected = subprocess.run(
        [executable, "--background", "--disable-autoexec", str(path), "--python-exit-code", "17",
         "--python", str(script)], capture_output=True, timeout=60,
    )
    assert inspected.returncode == 0, inspected.stdout.decode(errors="replace")


def test_live_pinterest_credentials(live):
    settings, execute = live
    if not settings.pinterest_token:
        pytest.skip("设置 PINTEREST_ACCESS_TOKEN 后可验证官方授权 API")

    async def run(service):
        output = await service.providers.pinterest("wooden chair", 5, "US", "auto", None)
        assert output["scope"] in ("partner", "account", "account_list"), output
        expected = os.environ.get("PINTEREST_EXPECT_SCOPE")
        if expected:
            assert output["scope"] == expected, output

    execute(run)


def test_live_sketchfab_download(live):
    settings, execute = live
    if not settings.sketchfab_token:
        pytest.skip("设置 SKETCHFAB_ACCESS_TOKEN 后可验证授权下载")

    async def run(service):
        identifier = os.environ.get("SKETCHFAB_TEST_ASSET_ID")
        if not identifier:
            output = await service.search("low poly wooden chair", ["sketchfab"], 12, "commercial", True)
            assert output["items"], output
            identifier = output["items"][0]["asset_id"]
        entry = await service.download(identifier, "commercial", True, "auto", "1k")
        assert Path(entry["path"]).stat().st_size > 100
        assert service.library.get(entry["local_id"], verify=True)["verified"]

    execute(run)

