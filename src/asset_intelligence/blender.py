from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import asyncio
import os
import shutil
import subprocess

from .core import AssetError, Settings
from .library import Library, validate_model

JOB = Path(__file__).with_name("blender_job.py")


def blender_executable(settings: Settings) -> str | None:
    return shutil.which(settings.blender)


async def import_asset(settings: Settings, library: Library, entry: dict) -> dict:
    executable = blender_executable(settings)
    if not executable:
        raise AssetError("blender_missing", "找不到 Blender，请设置 BLENDER_EXECUTABLE")
    library.exports.mkdir(parents=True, exist_ok=True)
    name = f"{entry['local_id']}-{uuid4().hex[:12]}.blend"
    destination = library.exports / name
    child_env = {key: value for key, value in os.environ.items()
                 if key.upper() not in ("SKETCHFAB_ACCESS_TOKEN", "PINTEREST_ACCESS_TOKEN")
                 and not key.upper().startswith("BLENDER_USER_")}
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    with TemporaryDirectory(prefix=".import-", dir=library.exports) as temp:
        staged = Path(temp) / name
        args = [
            executable, "--background", "--factory-startup", "--disable-autoexec",
            "--python-exit-code", "17", "--python", str(JOB), "--",
            entry["path"], str(staged), entry["attribution_path"],
        ]
        with (Path(temp) / "blender.log").open("w+b") as log:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *args, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    env=child_env, **flags,
                )
            except OSError:
                raise AssetError("blender_launch", "无法启动 Blender 可执行文件") from None
            try:
                await asyncio.wait_for(proc.wait(), timeout=settings.blender_timeout)
            except (TimeoutError, asyncio.CancelledError) as exc:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                await proc.wait()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise AssetError("blender_timeout", "Blender 导入超时") from None
            if proc.returncode or not staged.is_file():
                log.seek(max(0, log.seek(0, os.SEEK_END) - 2400))
                tail = log.read().decode("utf-8", errors="replace").strip()
                raise AssetError("blender_failed", f"Blender 退出代码 {proc.returncode}\n{tail}")
        validate_model(staged, staged.parent, "blend")
        staged.rename(destination)
    return {"local_id": entry["local_id"], "blend_path": str(destination),
            "attribution_path": entry["attribution_path"], "asset": entry["asset"]}

