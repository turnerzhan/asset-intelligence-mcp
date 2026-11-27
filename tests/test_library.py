from io import BytesIO
from zipfile import ZipFile, ZipInfo
import asyncio
import hashlib
import json
import stat
import struct

import httpx
import pytest

from asset_intelligence.core import AssetError, Settings
from asset_intelligence.library import unpack_archive
from asset_intelligence.service import AssetService


def glb(data=None):
    payload = json.dumps(data or {"asset": {"version": "2.0"}}).encode()
    payload += b" " * (-len(payload) % 4)
    return struct.pack("<4sIII4s", b"glTF", 2, 20 + len(payload), len(payload), b"JSON") + payload


def archive(files):
    obj = BytesIO()
    with ZipFile(obj, "w") as output:
        for path, data in files:
            output.writestr(path, data)
    return obj.getvalue()


def run_service(root, mock, operation, *, token="", limit=1024 * 1024):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
            service = AssetService(Settings(root, sketchfab_token=token, max_bytes=limit), client)
            return await operation(service)

    return asyncio.run(run())


def test_3dassets_download_reuse_and_integrity(tmp_path):
    data = glb()
    calls = []

    def mock(request):
        calls.append(request.url.host)
        if request.url.host == "3dassets.dev":
            return httpx.Response(200, json={"data": {
                "slug": "bench", "title": "Bench", "status": "published",
                "license": {"slug": "cc0-1.0"}, "contributor": {"username": "maker"},
                "cdnUrl": "https://cdn.3dassets.dev/assets/1/v1/model.glb", "stats": {"fileSize": len(data)},
            }})
        return httpx.Response(200, content=data)

    async def scenario(service):
        result = await service.download("3dassets:bench", "commercial", True, "auto", "1k")
        repeated = await service.download("3dassets:bench", "commercial", True, "glb", "1k")
        assert not result["reused"] and repeated["reused"]
        assert repeated["local_id"] == result["local_id"]
        assert repeated["verified"]
        assert service.library.list("3dassets", "bench", 30, 0)["total"] == 1
        assert service.library.list("polyhaven", "", 30, 0)["total"] == 0
        assert service.library.list(None, "", 30, 1)["items"] == []
        return result

    result = run_service(tmp_path, mock, scenario)
    assert calls.count("cdn.3dassets.dev") == 1
    primary = tmp_path / "library" / result["local_id"] / "model.glb"
    assert result["files"]["model.glb"]["sha256"] == hashlib.sha256(data).hexdigest()
    primary.write_bytes(b"tampered")
    with pytest.raises(AssetError) as error:
        run_service(tmp_path, mock, scenario)
    assert error.value.code == "checksum"


def test_polyhaven_dependency_hash_and_atomicity(tmp_path):
    main = json.dumps({"asset": {"version": "2.0"},
                       "buffers": [{"uri": "buffers/scene.bin"}]}).encode()
    dependency = b"buffer"
    work = {"broken": True}

    def record(name, data):
        return {"url": f"https://dl.polyhaven.org/{name}", "size": len(data),
                "md5": hashlib.md5(data, usedforsecurity=False).hexdigest()}

    def mock(request):
        path = request.url.path
        if path.startswith("/info"):
            return httpx.Response(200, json={"type": 2, "name": "Table"})
        if path.startswith("/files"):
            return httpx.Response(200, json={"gltf": {"1k": {"gltf": {
                **record("table.gltf", main),
                "include": {"buffers/scene.bin": record("scene.bin", dependency)},
            }}}})
        if path == "/table.gltf":
            return httpx.Response(200, content=main)
        return httpx.Response(200, content=b"broken" if work["broken"] else dependency)

    async def operation(service):
        return await service.download("polyhaven:table", "commercial", True, "auto", "1k")

    with pytest.raises(AssetError) as error:
        run_service(tmp_path, mock, operation)
    assert error.value.code == "checksum"
    assert list((tmp_path / "library").iterdir()) == []
    work["broken"] = False
    result = run_service(tmp_path, mock, operation)
    assert "buffers/scene.bin" in result["files"]
    assert result["asset"]["provider_credit"] == "Powered by Poly Haven"


def test_concurrent_download_has_one_library_entry(tmp_path):
    data = glb()

    async def mock(request):
        if request.url.host == "cdn.3dassets.dev":
            await asyncio.sleep(0.01)
            return httpx.Response(200, content=data)
        return httpx.Response(200, json={"data": {
            "slug": "bench", "title": "Bench", "status": "published", "license": {"slug": "cc0-1.0"},
            "cdnUrl": "https://cdn.3dassets.dev/model.glb",
        }})

    async def operation(service):
        async def download():
            return await service.download("3dassets:bench", "commercial", True, "auto", "1k")
        first, second = await asyncio.gather(download(), download())
        assert first["local_id"] == second["local_id"]
        assert sorted([first["reused"], second["reused"]]) == [False, True]
        assert service.library.list(None, "", 10, 0)["total"] == 1

    run_service(tmp_path, mock, operation)


@pytest.mark.parametrize("case", ["blocked", "no_token", "gltf_zip", "glb_zip"])
def test_sketchfab_authenticated_download_paths(tmp_path, case):
    uid = "f" * 32
    authenticated = []
    fmt = "gltf" if case == "gltf_zip" else "glb"
    entry = "scene." + fmt
    payload = glb() if fmt == "glb" else b'{"asset":{"version":"2.0"}}'
    zipped = archive([(entry, payload)])
    signed = "https://sketchfab-prod-media.s3.amazonaws.com/archive?signature=secret"

    def mock(request):
        if request.url.path.endswith("/download"):
            authenticated.append(True)
            assert request.headers["Authorization"] == "Bearer private"
            return httpx.Response(200, json={fmt: {"url": signed, "size": len(zipped)}})
        if request.url.host.endswith("amazonaws.com"):
            assert "Authorization" not in request.headers
            return httpx.Response(200, content=zipped)
        return httpx.Response(200, json={
            "uid": uid, "name": "Chair", "isDownloadable": True,
            "user": {"username": "artist"}, "license": {"slug": "by-nc" if case == "blocked" else "by"},
        })

    async def operation(service):
        return await service.download("sketchfab:" + uid, "commercial", True, "auto", "1k")

    if case in ("blocked", "no_token"):
        with pytest.raises(AssetError) as error:
            run_service(tmp_path, mock, operation, token="" if case == "no_token" else "private")
        assert error.value.code == ("license_blocked" if case == "blocked" else "credentials_required")
        assert not authenticated
    else:
        outcome = run_service(tmp_path, mock, operation, token="private")
        assert authenticated == [True]
        assert outcome["primary"] == entry and outcome["format"] == fmt
        assert "signature" not in str(outcome)


@pytest.mark.parametrize(("case", "code"), [
    ("redirect", "invalid_download_url"), ("large", "size_limit"),
    ("external", "unsafe_path"), ("dependency", "missing_dependency"),
    ("invalid", "invalid_file"),
])
def test_reject_suspicious_download(tmp_path, case, code):
    def mock(request):
        if request.url.host == "3dassets.dev":
            return httpx.Response(200, json={"data": {
                "slug": "bench", "status": "published", "license": {"slug": "cc0-1.0"},
                "cdnUrl": "https://cdn.3dassets.dev/model.glb",
            }})
        assert request.url.host == "cdn.3dassets.dev"
        if case == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.org/model.glb"})
        if case == "large":
            return httpx.Response(200, content=b"x" * 2048)
        if case == "invalid":
            return httpx.Response(200, content=b"invalid")
        uri = "https://example.org/assets/file.bin" if case == "external" else "missing.bin"
        return httpx.Response(200, content=glb({"asset": {"version": "2.0"}, "buffers": [{"uri": uri}]}))

    async def operation(service):
        return await service.download("3dassets:bench", "personal", False, "auto", "1k")

    with pytest.raises(AssetError) as error:
        run_service(tmp_path, mock, operation, limit=1024)
    assert error.value.code == code
    assert not list((tmp_path / "library").iterdir())


@pytest.mark.parametrize("entry", ["../outside", "C:/absolute", "folder\\escape", "NUL.txt", "link"])
def test_archive_rejects_unsafe_entries(tmp_path, entry):
    info = ZipInfo(entry)
    if entry == "link":
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
    path = tmp_path / "bad.zip"
    path.write_bytes(archive([(info, b"outside")]))
    with pytest.raises(AssetError):
        unpack_archive(path, tmp_path / "extracted", "gltf", 1024)

