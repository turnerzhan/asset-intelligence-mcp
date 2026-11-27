import asyncio

import httpx
import pytest

from asset_intelligence.core import AssetError, Settings, assessment, asset_id_parts, license_info
from asset_intelligence.providers import Providers
from asset_intelligence.service import AssetService


@pytest.mark.parametrize(("slug", "commercial", "share"), [
    ("cc0-1.0", True, True), ("by", True, True), ("by-sa", True, True),
    ("by-nc", False, True), ("by-nc-sa", False, True), ("by-nd", True, False),
    ("by-nc-nd", False, False), ("editorial", None, None),
])
def test_license_matrix(slug, commercial, share):
    value = license_info({"slug": slug}, "test")
    assert value["commercial_use"] == commercial
    assert value["share_adaptations"] == share
    assert assessment({"license": value, "creator": "artist"}, "commercial", True)["allowed"] == (
        commercial is True and share is True
    )


def test_license_conflict_and_attribution():
    conflict = license_info({
        "slug": "by-nc", "url": "https://creativecommons.org/licenses/by/4.0/",
    }, "test")
    assert conflict["code"] == "UNKNOWN"
    license = license_info({"slug": "by-sa"}, "test")
    assert license["share_alike"]
    assert not assessment({"license": license, "creator": None}, "commercial", False)["allowed"]


@pytest.mark.parametrize("asset_id", ["bad", "polyhaven:../a", "3dassets:https://a", "smithsonian:1",
                                      "sketchfab:a?token=1", "pinterest:123"])
def test_invalid_id(asset_id):
    with pytest.raises(AssetError, match="ID"):
        asset_id_parts(asset_id)


@pytest.mark.parametrize(("status", "token", "mode", "expected", "routes"), [
    (200, "secret", "auto", "partner", ["/v5/search/partner/pins"]),
    (403, "secret", "auto", "account", ["/v5/search/partner/pins", "/v5/search/pins"]),
    (429, "secret", "auto", "browser", ["/v5/search/partner/pins"]),
    (403, "secret", "partner", "browser", ["/v5/search/partner/pins"]),
    (200, "", "auto", "browser", []),
    (200, "secret", "browser", "browser", []),
])
def test_pinterest_fallback(tmp_path, status, token, mode, expected, routes):
    seen = []

    def mock(request):
        path = request.url.path
        seen.append(path)
        assert request.headers["Authorization"] == "Bearer secret"
        if path.endswith("partner/pins"):
            assert request.url.params["term"] == "古董 chair & bench"
            assert request.url.params["country_code"] == "CN"
            assert request.url.params["limit"] == "10"
            if status != 200:
                return httpx.Response(status, json={"message": "secret"})
        else:
            assert request.url.params["query"] == "古董 chair & bench"
        return httpx.Response(200, json={"items": [{
            "id": "123", "title": "Chair", "link": "https://example.org",
            "media": {"images": {"600x": {"url": "https://i.pinimg.com/chair.jpg"}}},
        }], "bookmark": "cursor"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
            service = AssetService(Settings(tmp_path, pinterest_token=token), client)
            return await service.providers.pinterest("古董 chair & bench", 12, "CN", mode, None)

    result = asyncio.run(run())
    assert seen == routes
    assert result["scope"] == expected and "%26" in result["browser_url"]
    assert "secret" not in str(result)
    if expected != "browser":
        assert result["pins"][0]["preview_url"].endswith("chair.jpg")
        assert result["pins"][0]["license"] == "UNKNOWN"
        assert result["next_bookmark"] == "cursor"
    else:
        assert not result["pins"]


def test_pinterest_empty_beta_keeps_scope_and_cursor(tmp_path):
    def mock(request):
        assert request.url.path == "/v5/search/partner/pins"
        assert request.url.params["bookmark"] == "previous"
        return httpx.Response(200, json={"items": [], "bookmark": "following"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
            service = AssetService(Settings(tmp_path, pinterest_token="access"), client)
            return await service.providers.pinterest("chair", 5, "US", "partner", "previous")

    result = asyncio.run(run())
    assert result["scope"] == "partner" and result["next_bookmark"] == "following"


def test_pinterest_account_preserves_entire_provider_page(tmp_path):
    def mock(request):
        assert request.url.path == "/v5/search/pins"
        assert request.url.params["bookmark"] == "previous"
        return httpx.Response(200, json={"items": [{"id": "1"}, {"id": "2"}], "bookmark": "next-page"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
            service = AssetService(Settings(tmp_path, pinterest_token="access"), client)
            return await service.providers.pinterest("chair", 1, "US", "account", "previous")

    result = asyncio.run(run())
    assert [pin["pin_id"] for pin in result["pins"]] == ["1", "2"]
    assert result["next_bookmark"] == "next-page"


def test_pinterest_falls_back_to_list_and_filters_owned_pins(tmp_path):
    calls = []

    def mock(request):
        path = request.url.path
        calls.append(path)
        assert request.headers["Authorization"] == "Bearer access"
        if path != "/v5/pins":
            return httpx.Response(401, json={"code": 3, "message": "Missing scope"})
        assert request.url.params["page_size"] == "2"
        assert "query" not in request.url.params and "term" not in request.url.params
        if request.url.params.get("bookmark") == "next-page":
            return httpx.Response(200, json={"items": [{"id": "3", "title": "Ceramic bowl"}]})
        return httpx.Response(200, json={"items": [
            {"id": "1", "title": "WOODEN", "alt_text": "side chair"},
            {"id": "2", "title": "Wooden table"},
        ], "bookmark": "next-page"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
            service = AssetService(Settings(tmp_path, pinterest_token="access"), client)
            first = await service.providers.pinterest("wooden chair", 2, "US", "auto", None)
            second = await service.providers.pinterest(
                "wooden chair", 2, "US", first["scope"], first["next_bookmark"]
            )
            return first, second

    first, second = asyncio.run(run())
    assert calls == ["/v5/search/partner/pins", "/v5/search/pins", "/v5/pins", "/v5/pins"]
    assert first["scope"] == second["scope"] == "account_list"
    assert [pin["pin_id"] for pin in first["pins"]] == ["1"]
    assert first["scanned_count"] == 2 and second["scanned_count"] == 1
    assert first["next_bookmark"] == "next-page" and second["next_bookmark"] is None
    assert [entry["scope"] for entry in first["api_errors"]] == ["partner", "account"]
    assert second["api_errors"] == [] and second["pins"] == []


def test_aggregated_partial_failure_and_license_filter(tmp_path):
    uid = "a" * 32
    si_id = "451bcb49-01f9-4030-9d89-6f976b64572b"
    seen = []

    def mock(request):
        host = request.url.host
        seen.append(host)
        if host == "api.polyhaven.com":
            assert request.url.params["t"] == "models"
            assert request.headers["User-Agent"] == "AssetIntelligenceMCP/1.0"
            return httpx.Response(200, json={
                "chair_1": {"type": 2, "name": "Wood Chair"},
                "texture": {"type": 1, "name": "Chair Finish"},
                "irrelevant": {"type": 2, "name": "Bed"},
            })
        if host == "3dassets.dev":
            return httpx.Response(503, json={})
        if host == "3d-api.si.edu":
            result = {"title": "Wood Chair", "content": {
                "model_url": f"3d_package:{si_id}", "file_type": "glb", "usage": "Download3D",
                "uri": "https://3d-api.si.edu/example.glb",
            }}
            return httpx.Response(200, json={"rows": [result, result]})
        assert request.url.params["downloadable"] == "true"
        return httpx.Response(200, json={"results": [{
            "uid": uid, "name": "Chair", "isDownloadable": True,
            "license": {"label": "CC Attribution-NonCommercial"}, "user": {"username": "creator"},
        }]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
            service = AssetService(Settings(tmp_path), client)
            result = await service.search("chair", None, 5, "commercial", False)
            cached = await service.search("wood chair", ["polyhaven"], 5, None, False)
            return result, cached

    result, cached = asyncio.run(run())
    assert [x["source"] for x in result["items"]] == ["polyhaven", "smithsonian"]
    assert result["sources"]["3dassets"]["error"]["http_status"] == 503
    assert result["sources"]["sketchfab"]["error"] is None
    assert cached["items"][0]["asset_id"] == "polyhaven:chair_1"
    assert seen.count("api.polyhaven.com") == 1
    assert seen.count("3dassets.dev") == 2

