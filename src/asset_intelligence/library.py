from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile, BadZipFile, is_zipfile
import asyncio
import hashlib
import json
import re
import stat
import struct

from .core import AssetError, DownloadPlan
from .http import Network

MANIFEST = "manifest.json"
ATTRIBUTION = "ATTRIBUTION.txt"
LOCAL_ID = re.compile(r"[a-f0-9]{32}")
WINDOWS_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?", re.I)
GLTF_JSON_LIMIT = 32 * 1024 * 1024


def safe_path(root: Path, name: str) -> Path:
    parts = name.split("/")
    if any(
        not part or part in (".", "..") or part.endswith((".", " "))
        or WINDOWS_RESERVED.fullmatch(part) or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
        for part in parts
    ):
        raise AssetError("unsafe_path", "资产文件路径不安全")
    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise AssetError("unsafe_path", "资产文件路径超出工作目录")
    return target


def digest_file(path: Path) -> dict:
    with path.open("rb") as file:
        return {"size": path.stat().st_size, "sha256": hashlib.file_digest(file, "sha256").hexdigest()}


def unpack_archive(archive: Path, root: Path, fmt: str, limit: int) -> tuple[str, dict]:
    files = {}
    seen = set()
    try:
        with ZipFile(archive) as source:
            entries = source.infolist()
            if len(entries) > 2048 or sum(x.file_size for x in entries) > limit:
                raise AssetError("size_limit", "模型压缩包解压后超出上限")
            total = 0
            for entry in entries:
                name = entry.filename.removesuffix("/") if entry.is_dir() else entry.filename
                target = safe_path(root, name)
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if (name.casefold() in seen or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                        or entry.flag_bits & 1):
                    raise AssetError("invalid_archive", "压缩包有重复路径、特殊文件或加密条目")
                seen.add(name.casefold())
                if entry.is_dir():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as inp, target.open("xb") as out:
                    while chunk := inp.read(65536):
                        total += len(chunk)
                        if total > limit:
                            raise AssetError("size_limit", "模型压缩包解压后超出上限")
                        out.write(chunk)
                files[name] = digest_file(target)
    except (BadZipFile, OSError, RuntimeError, NotImplementedError) as error:
        raise AssetError("invalid_archive", "无法安全解压模型") from error
    candidates = [name for name in files if name.lower().endswith(f".{fmt}")]
    preferred = [name for name in candidates if name.rsplit("/", 1)[-1].lower() == f"scene.{fmt}"]
    candidates = preferred or candidates
    if len(candidates) != 1:
        raise AssetError("invalid_archive", "模型压缩包缺少唯一的入口文件")
    return candidates[0], files


def validate_model(primary: Path, root: Path, fmt: str) -> None:
    try:
        with primary.open("rb") as handle:
            if fmt == "blend":
                signature = handle.read(8)
                if not (signature.startswith(b"BLENDER") or signature.startswith(b"\x28\xb5\x2f\xfd")
                        or signature.startswith(b"\x1f\x8b")):
                    raise AssetError("invalid_file", "文件不是支持的 Blender 文件")
                return
            if fmt == "glb":
                magic, version, total, length, chunk_type = struct.unpack("<4sIII4s", handle.read(20))
                if (magic != b"glTF" or version != 2 or total != primary.stat().st_size
                        or length > total - 20 or chunk_type != b"JSON"):
                    raise ValueError("invalid GLB header")
            else:
                length = primary.stat().st_size
            if length > GLTF_JSON_LIMIT:
                raise AssetError("size_limit", "glTF JSON 数据超出解析上限")
            data = json.loads(handle.read(length))
        if not isinstance(data, dict) or data.get("asset", {}).get("version") != "2.0":
            raise ValueError("invalid glTF version")
        for field in ("buffers", "images"):
            for item in data.get(field, []):
                uri = item.get("uri")
                if uri is None or (isinstance(uri, str) and uri.startswith("data:")):
                    continue
                parsed = urlsplit(uri)
                if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
                    raise AssetError("unsafe_path", "glTF 包含外部资源地址")
                target = safe_path(primary.parent, unquote(parsed.path))
                if not target.is_relative_to(root) or not target.is_file():
                    raise AssetError("missing_dependency", "glTF 缺少声明的本地依赖")
    except (ValueError, TypeError, AttributeError, OSError, struct.error, RecursionError) as error:
        raise AssetError("invalid_file", "文件不是有效的 glTF 2.0 或 GLB") from error


class Library:
    def __init__(self, home: Path):
        self.root = home / "library"
        self.exports = home / "blender"

    def get(self, local_id: str, verify: bool = False) -> dict:
        if not LOCAL_ID.fullmatch(local_id):
            raise AssetError("invalid_id", "本地 ID 应为 32 位小写十六进制值")
        directory = safe_path(self.root, local_id)
        try:
            entry = json.loads(safe_path(directory, MANIFEST).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise AssetError("not_found", "本地资产不存在") from None
        except (ValueError, OSError):
            raise AssetError("library_error", "无法读取本地资产清单") from None
        try:
            primary = safe_path(directory, entry["primary"])
            attribution = safe_path(directory, ATTRIBUTION)
            if not primary.is_file() or not attribution.is_file():
                raise AssetError("missing_file", "本地入口文件或署名文件缺失")
            entry.update(path=str(primary), attribution_path=str(attribution))
            if verify:
                for name, expected in entry["files"].items():
                    path = safe_path(directory, name)
                    if not path.is_file() or digest_file(path) != expected:
                        raise AssetError("checksum", f"本地文件校验失败：{name}")
                entry["verified"] = True
            return entry
        except (KeyError, TypeError):
            raise AssetError("library_error", "本地资产清单结构异常") from None

    def list(self, source: str | None, query: str, limit: int, offset: int) -> dict:
        entries = []
        errors = []
        for manifest in self.root.glob(f"*/{MANIFEST}"):
            local_id = manifest.parent.name
            if not LOCAL_ID.fullmatch(local_id):
                continue
            try:
                entry = self.get(local_id)
            except AssetError as error:
                errors.append({"local_id": local_id, **error.as_dict()})
                continue
            asset = entry["asset"]
            if source and asset["source"] != source:
                continue
            if query.casefold() not in f"{asset['title']} {asset['asset_id']}".casefold():
                continue
            entries.append({key: entry[key] for key in
                            ("local_id", "asset", "format", "path", "downloaded_at", "attribution_path")})
        entries.sort(key=lambda entry: (entry["downloaded_at"], entry["local_id"]), reverse=True)
        return {"items": entries[offset:offset + limit], "total": len(entries), "errors": errors}

    async def store(self, net: Network, asset: dict, plan: DownloadPlan, limit: int) -> dict:
        identity = [asset["asset_id"], plan.format, plan.variant, asset["license"], asset["attribution"]]
        if asset["source"] == "polyhaven":
            identity.extend(x.md5 or x.url for x in (plan.primary, *plan.dependencies))
        local_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]
        self.root.mkdir(parents=True, exist_ok=True)
        destination = self.root / local_id
        if destination.exists():
            return {**await asyncio.to_thread(self.get, local_id, True), "reused": True}
        with TemporaryDirectory(prefix=".stage-", dir=self.root) as temp:
            staging = Path(temp)
            payload = staging / "payload"
            remaining = limit
            files = {}
            names = {MANIFEST.casefold(), ATTRIBUTION.casefold()}
            for item in (plan.primary, *plan.dependencies):
                path = safe_path(payload, item.path)
                if item.path.casefold() in names:
                    raise AssetError("invalid_file", "文件名与其他资产文件冲突")
                names.add(item.path.casefold())
                info = await net.download(asset["source"], item, path, remaining)
                files[item.path] = info
                remaining -= info["size"]

            primary = plan.primary.path
            candidate = safe_path(payload, primary)
            if plan.archived or (asset["source"] == "sketchfab" and is_zipfile(candidate)):
                archive = staging / "model.zip"
                candidate.rename(archive)
                extracted = staging / "extracted"
                extracted.mkdir()
                primary, files = unpack_archive(archive, extracted, plan.format, limit)
                payload = extracted
                if {MANIFEST.casefold(), ATTRIBUTION.casefold()} & {x.casefold() for x in files}:
                    raise AssetError("invalid_archive", "压缩包包含冲突的清单或署名文件")
            validate_model(safe_path(payload, primary), payload, plan.format)
            credit = asset.get("provider_credit")
            license_text = "\n".join(filter(None, [
                asset["attribution"], f"Source: {asset['page_url']}",
                f"License evidence: {asset['license']['evidence']}", credit,
            ]))
            attribution = payload / ATTRIBUTION
            attribution.write_text(license_text + "\n", encoding="utf-8")
            files[ATTRIBUTION] = digest_file(attribution)
            manifest = {
                "schema_version": 1, "local_id": local_id, "asset": asset, "format": plan.format,
                "primary": primary, "files": files, "downloaded_at": datetime.now(timezone.utc).isoformat(),
            }
            (payload / MANIFEST).write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            try:
                payload.rename(destination)
            except OSError:
                if destination.is_dir():
                    return {**await asyncio.to_thread(self.get, local_id, True), "reused": True}
                raise
        return {**self.get(local_id), "reused": False}

