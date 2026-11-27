from dataclasses import dataclass
from pathlib import Path
from typing import Literal
import os
import re

from .credentials import read_pinterest_token, read_token

Source = Literal["polyhaven", "3dassets", "smithsonian", "sketchfab"]
SOURCES = ("polyhaven", "3dassets", "smithsonian", "sketchfab")
Purpose = Literal["personal", "commercial"]
Format = Literal["auto", "glb", "gltf", "blend"]
Resolution = Literal["1k", "2k", "4k"]
ENV_NAMES = (
    "ASSET_INTELLIGENCE_HOME", "BLENDER_EXECUTABLE",
    "SKETCHFAB_ACCESS_TOKEN", "PINTEREST_ACCESS_TOKEN",
    "ASSET_MAX_DOWNLOAD_MB", "ASSET_BLENDER_TIMEOUT",
    "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
)


class AssetError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status

    def as_dict(self) -> dict:
        result = {"code": self.code, "message": str(self)}
        if self.status is not None:
            result["http_status"] = self.status
        return result


@dataclass(frozen=True)
class Settings:
    root: Path
    pinterest_token: str = ""
    sketchfab_token: str = ""
    blender: str = "blender"
    max_bytes: int = 256 * 1024 * 1024
    blender_timeout: int = 240

    @classmethod
    def from_env(cls):
        root = os.environ.get("ASSET_INTELLIGENCE_HOME") or Path.home() / ".asset-intelligence"
        return cls(
            Path(root).expanduser().resolve(),
            os.environ.get("PINTEREST_ACCESS_TOKEN", "").strip() or read_pinterest_token(),
            os.environ.get("SKETCHFAB_ACCESS_TOKEN", "").strip() or read_token("sketchfab"),
            os.environ.get("BLENDER_EXECUTABLE") or "blender",
            bounded_env("ASSET_MAX_DOWNLOAD_MB", 256, 1, 4096) * 1024 * 1024,
            bounded_env("ASSET_BLENDER_TIMEOUT", 240, 10, 3600),
        )


def bounded_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        value = 0
    if not low <= value <= high:
        raise AssetError("configuration", f"{name} 须为 {low} 至 {high} 的整数")
    return value


CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
CC_MODELS = {
    "by": "CC-BY", "by-sa": "CC-BY-SA", "by-nd": "CC-BY-ND",
    "by-nc": "CC-BY-NC", "by-nc-sa": "CC-BY-NC-SA", "by-nc-nd": "CC-BY-NC-ND",
}
CC_LABELS = {
    "cc attribution": "by", "cc attribution-sharealike": "by-sa",
    "cc attribution-noderivs": "by-nd", "cc attribution-noncommercial": "by-nc",
    "cc attribution-noncommercial-sharealike": "by-nc-sa",
    "cc attribution-noncommercial-noderivs": "by-nc-nd",
    "cc0": "cc0", "cc0 1.0 universal": "cc0",
}


def license_info(raw: dict, evidence: str) -> dict:
    slug = str(raw.get("slug") or "").lower()
    label = str(raw.get("fullName") or raw.get("name") or raw.get("label") or "")
    url = str(raw.get("url") or "")
    declared = set()
    if slug:
        declared.add("cc0" if slug == "cc0-1.0" else slug)
    if label.lower() in CC_LABELS:
        declared.add(CC_LABELS[label.lower()])
    if re.fullmatch(r"https?://creativecommons\.org/publicdomain/zero/1\.0/?", url):
        declared.add("cc0")
    match = re.fullmatch(
        r"https?://creativecommons\.org/licenses/([a-z-]+)/([1-4]\.0)/?", url
    )
    if match:
        declared.add(match[1])
    key = next(iter(declared)) if len(declared) == 1 else ""
    code = "CC0-1.0" if key == "cc0" else CC_MODELS.get(key, "UNKNOWN")
    known = code != "UNKNOWN"
    return {
        "code": code, "label": label or code, "url": url or (CC0 if key == "cc0" else None),
        "evidence": evidence, "commercial_use": "nc" not in key.split("-") if known else None,
        "attribution_required": (key != "cc0" or raw.get("attributionRequired") is True) if known else None,
        "share_alike": "sa" in key.split("-") if known else None,
        "share_adaptations": "nd" not in key.split("-") if known else None,
        "attribution_text": raw.get("attributionText"),
        "provider_requirements": raw.get("requirements"),
    }


def assessment(asset: dict, purpose: Purpose, share_adaptations: bool) -> dict:
    lic = asset["license"]
    reasons = []
    if lic["code"] == "UNKNOWN":
        reasons.append("许可证未知、未受支持或来源字段冲突")
    if purpose == "commercial" and lic["commercial_use"] is False:
        reasons.append("许可证限制商业使用")
    if share_adaptations and lic["share_adaptations"] is False:
        reasons.append("许可证限制分发改编版本")
    if lic["attribution_required"] and not asset.get("creator"):
        reasons.append("缺少许可证要求的作者署名")
    return {
        "allowed": not reasons, "purpose": purpose, "share_adaptations": share_adaptations,
        "reasons": reasons,
    }


def asset_id_parts(value: str) -> tuple[Source, str]:
    source, sep, identifier = value.partition(":")
    if not sep or source not in SOURCES:
        raise AssetError("invalid_id", "资产 ID 应为 搜索结果中的 数据源:ID")
    patterns = {
        "polyhaven": r"[A-Za-z0-9_-]{1,120}",
        "3dassets": r"[a-z0-9][a-z0-9-]{0,159}",
        "smithsonian": r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
        "sketchfab": r"[0-9a-f]{32}",
    }
    if not re.fullmatch(patterns[source], identifier):
        raise AssetError("invalid_id", f"{source} 资产 ID 格式无效")
    return source, identifier


def model(source: Source, identifier: str, title: str, page: str, license: dict, *,
          creator: str | None = None, description: str = "", preview: str | None = None,
          downloadable: bool = True, **extra) -> dict:
    if not isinstance(title, str) or not title:
        title = identifier
    attribution = license["attribution_text"] or (
        f"{title} — {creator or source} ({page}) · {license['label']}"
        + (f" ({license['url']})" if license["url"] else "")
    )
    return {
        "asset_id": f"{source}:{identifier}", "source": source, "title": title,
        "page_url": page, "preview_url": preview, "description": (description or "")[:800],
        "creator": creator, "license": license, "downloadable": downloadable,
        "attribution": attribution, **extra,
    }


@dataclass(frozen=True)
class RemoteFile:
    url: str
    path: str
    size: int | None = None
    md5: str | None = None


@dataclass(frozen=True)
class DownloadPlan:
    format: str
    variant: str
    primary: RemoteFile
    dependencies: tuple[RemoteFile, ...] = ()
    archived: bool = False

