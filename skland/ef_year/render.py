# Adapted from Billtranscend/Priestess-QQbot (8dbe332), © 2026 Billtranscend.
# SPDX-License-Identifier: AGPL-3.0-only. See PRIESTESS.md.
"""Render at the original 1000 CSS pixels and 1.25 DPR. Cache only public artwork."""
from __future__ import annotations

import asyncio
from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image

from .. import config as paths
from ..image_cache import write_cached_image
from ..renderer import template_to_pic
from .font_cache import ensure_fonts
from .models import index
from .story import Story

SPRITES = "https://data.akedata.wiki/public/images/assets/beyond/dynamicassets/gameplay/ui/sprites"
COLORS = {6: "#fe5a00", 5: "#ffbb03", 4: "#9451f9", 3: "#26bafb"}
FONTS = Path(__file__).resolve().parent / "fonts"
MAX_IMAGE = 10 * 1024 * 1024


def _road(newcomers):
    kept = set()
    for stars in sorted({one.stars for one in newcomers}, reverse=True):
        more = {one for one in newcomers if one.stars == stars}
        if kept and len(kept) + len(more) > 78:
            break
        kept |= more
    came = Counter(one.day.month for one in newcomers)
    cells = []
    for month in range(1, 13):
        heads = sorted((n for n in kept if n.day.month == month), key=lambda n: (-n.stars, n.joined, n.name))
        if came[month] and len(cells) % 13 == 12:
            cells.append(None)
        cells.append(month if came[month] else -month)
        cells.extend(heads)
        if left := came[month] - len(heads):
            cells.append(f"+{left}")
    return cells


def _fonts():
    local = paths.DATA_DIR / "ef_year/fonts"
    for weight, suffix, face in ((400, "", "Regular"), (500, " Medium", "Medium"),
                                 (600, " Semibold", "Bold"), ("700 900", " Bold", "Bold")):
        path = local / f"HarmonyOS_Sans_SC_{face}.ttf"
        yield weight, suffix, path.resolve().as_uri() if path.is_file() else ""


def _cache_path(url: str) -> Path:
    return paths.CACHE_DIR / "ef_year" / (sha256(url.encode()).hexdigest() + ".png")


async def _download(client, url, path):
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        content = bytearray()
        async for chunk in response.aiter_bytes():
            content.extend(chunk)
            if len(content) > MAX_IMAGE:
                return
        await asyncio.to_thread(write_cached_image, path, bytes(content))


async def _picture(client, limit, unreachable, *urls):
    for url in filter(None, urls):
        try:
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            if parsed.scheme != "https" or not (host == "data.akedata.wiki" or
                    host.endswith((".hycdn.cn", ".hycdn.net", ".skland.com", ".skport.com", ".hypergryph.com"))):
                continue
            path = _cache_path(url)
            if not path.exists():
                async with limit:
                    if host in unreachable:
                        continue
                    await asyncio.wait_for(_download(client, url, path), 12)
            if path.is_file():
                return path.resolve().as_uri()
        except (httpx.ConnectError, httpx.TimeoutException, asyncio.TimeoutError):
            unreachable.add(host)
        except (OSError, ValueError, httpx.HTTPError, Image.DecompressionBombError):
            continue
    return ""


async def _images(story):
    limit = asyncio.Semaphore(8)
    people = {n.name: n for n in story.newcomers}
    # A pull may refer to a hidden operator which is missing from the public roster.
    for panel in story.panels:
        for moment in panel.moments:
            people.setdefault(moment.who.name, moment.who)
    ids = {op["name"]: cid for cid, op in index()["operators"].items()}
    portrait = f"{SPRITES}/characterportrait/{story.cover_id}.png" if story.cover_id else ""
    async with httpx.AsyncClient(timeout=8) as client:
        unreachable = set()
        pictures = [
            _picture(client, limit, unreachable, f"{SPRITES}/charremoteicon/icon_{cid}.png"
                     if (cid := n.game_id or ids.get(n.name)) else "", n.avatar)
            for n in people.values()
        ]
        art, *avatars = await asyncio.gather(_picture(client, limit, unreachable, story.art, portrait), *pictures)
    return art, dict(zip(people, avatars))


def _webp(png):
    with Image.open(BytesIO(png)) as image:
        output = BytesIO()
        image.save(output, "WEBP", quality=80, method=2)
        return output.getvalue()


async def render_ef_year(story: Story) -> bytes:
    (art, faces), _ = await asyncio.gather(_images(story), ensure_fonts())
    digits = [(weight, (FONTS / f"BarlowCondensed-{face}.ttf").as_uri())
              for weight, face in ((500, "Medium"), (600, "SemiBold"), (700, "Bold"))]
    png = await template_to_pic(
        template_path=str(paths.TEMPLATES_DIR), template_name="ef_year.html.jinja2",
        templates=dict(story=story, colors=COLORS, art=art, faces=faces, road=_road(story.newcomers),
                       long=sum(2 if ord(c) > 255 else 1 for c in story.name) > 22,
                       fonts=list(_fonts()), digits=digits),
        pages={"viewport": {"width": 1000, "height": 1}}, device_scale_factor=1.25,
        screenshot_timeout=paths.config.render_timeout, readiness="resources",
    )
    return await asyncio.to_thread(_webp, png)
