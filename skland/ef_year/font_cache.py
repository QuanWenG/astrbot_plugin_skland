"""Load the matching Chinese typeface from the publisher into this plugin's data directory."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

import httpx

from .. import config as paths

URL = "https://developer.huawei.com/images/download/general/HarmonyOS-Sans.zip"
SHA256 = "fb02c86e358cd9aad8d4dfa957ee502381e7ee2e94499a9133add4324b6ce69a"
FACES = ("Regular", "Medium", "Bold")
_FILES = tuple(f"HarmonyOS_Sans_SC_{face}.ttf" for face in FACES)
_LOCK = asyncio.Lock()
_retry_at = 0.0


def _extract(folder: Path, archive: bytes) -> None:
    if hashlib.sha256(archive).hexdigest() != SHA256:
        raise ValueError("HarmonyOS Sans archive changed")
    folder.mkdir(parents=True, exist_ok=True)
    with ZipFile(BytesIO(archive)) as package:
        for name in ("LICENSE.txt", *_FILES):
            target = folder / name
            if target.exists():
                continue
            content = package.read("HarmonyOS Sans/HarmonyOS_Sans_SC/" + name)
            tmp = folder / f".{name}.{uuid4().hex}.tmp"
            try:
                tmp.write_bytes(content)
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)


async def _download(folder: Path) -> None:
    archive = bytearray()
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
        async with client.stream("GET", URL) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                archive.extend(chunk)
                if len(archive) > 55 * 1024 * 1024:
                    raise ValueError("unexpected font archive size")
    await asyncio.to_thread(_extract, folder, archive)


async def ensure_fonts() -> None:
    global _retry_at
    if not paths.config.ef_year_download_fonts:
        return
    folder = paths.DATA_DIR / "ef_year/fonts"
    async with _LOCK:
        if time.monotonic() < _retry_at or all((folder / name).is_file() for name in _FILES):
            return
        try:
            await asyncio.wait_for(_download(folder), 30)
        except (OSError, ValueError, httpx.HTTPError, asyncio.TimeoutError, BadZipFile, KeyError) as exc:
            _retry_at = time.monotonic() + 3600
            logging.getLogger("astrbot").warning("终末地年报字体暂不可用，使用本机字体 (%s)", type(exc).__name__)
