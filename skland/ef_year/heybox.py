# Adapted from Billtranscend/Priestess-QQbot (8dbe332), © 2026 Billtranscend.
# SPDX-License-Identifier: AGPL-3.0-only. See PRIESTESS.md.
"""Optional Heybox import for the report only. Never write estimates to official gacha history."""
from __future__ import annotations

import asyncio
import os
import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from ..models import Character, GachaRecord
from ..renderer import renderer
from ..schemas.endfield.gacha.base import EndfieldPoolType
from ..schemas.endfield.gacha.pool import EfGachaPoolInfo
from .models import index
from .story import START

_PAGE = "https://www.xiaoheihe.cn/game/endfield/card_statistic?user_id="
_LOCK = asyncio.Lock()


def _overview(response) -> bool:
    url = urlsplit(response.url)
    host = url.hostname or ""
    return (url.scheme == "https" and (host == "xiaoheihe.cn" or host.endswith(".xiaoheihe.cn"))
            and url.path.rstrip("/") == "/game/endfield/player/overview" and response.status == 200)


async def _public_result(number: str) -> dict:
    from playwright.async_api import async_playwright, Error

    # Dedicated unauthenticated browser. Never reuse the local template renderer's file access.
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(executable_path=renderer.executable_path)
        except Error:
            if os.name != "nt":
                raise
            browser = await playwright.chromium.launch(channel="msedge")
        try:
            page = await browser.new_page(**playwright.devices["iPhone 13"])
            async with page.expect_response(_overview, timeout=20000) as capture:
                await page.goto(_PAGE + number, wait_until="domcontentloaded", timeout=15000)
            payload = await (await capture.value).json()
            if payload.get("status") != "ok":
                return {}
            return payload.get("result") or {}
        finally:
            await browser.close()


async def fetch(number: str, uid: str) -> dict:
    if not re.fullmatch(r"[0-9]{1,20}", number):
        raise ValueError("请填写数字小黑盒 ID")
    try:
        async with _LOCK:
            result = await asyncio.wait_for(_public_result(number), timeout=35)
    except Exception as exc:
        raise ValueError("小黑盒公开页面暂不可用，请稍后重试") from exc
    try:
        return snapshot(result, uid)
    except (AttributeError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("小黑盒数据格式异常，未导入") from exc


def snapshot(result: dict, uid: str) -> dict:
    """Keep only the minimum paid-pull summary, not the profile or the Heybox ID."""
    if not uid or not result.get("is_bind") or not result.get("user_info"):
        raise ValueError("请先在小黑盒的终末地抽卡分析里登录并更新记录")
    if str(result["user_info"].get("uid")) != uid:
        raise ValueError("小黑盒绑定的终末地 UID 与所选角色不符，未导入")
    start = int((result.get("statistic_info") or {}).get("count_time") or 0) // 1000
    latest = result.get("gacha_type_latest_seq_id") or {}
    pools = {}
    budget = 50000
    for group in result.get("gacha_record") or []:
        if group.get("gacha_type") == "weapon":
            continue
        for item in group.get("pool_records") or []:
            key = str(item.get("pool_id") or "")
            kind = EfGachaPoolInfo.classify(key)
            if kind == "weapon":
                continue
            if not key or key in pools:
                raise ValueError("卡池标识缺失或重复，未导入")
            sixes = []
            for row in item.get("records") or []:
                if not row.get("name") or row.get("is_free_potential") or row.get("is_free_weapon_or_box"):
                    continue
                parts = str(row["id"]).split("_")
                if len(parts) < 2 or parts[0] != uid:
                    raise ValueError("抽卡记录中含有其他角色，未导入")
                pos = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                diff, stamp = int(row["diff"]), int(row["timestamp"])
                if not 0 <= pos < 10 or diff < 1 or not START <= stamp // 1000 < 10**10:
                    raise ValueError("抽卡记录的时间或序号无效，未导入")
                sixes.append([stamp, pos, str(row["name"]), diff])
            count, pity = int(item.get("total_count") or 0), int(item.get("current_pity") or 0)
            budget -= count
            if budget < 0 or count < 0 or pity < 0 or pity + sum(s[3] for s in sixes) != count:
                raise ValueError("小黑盒六星间隔与总抽数不符，请更新后再导入")
            if count:
                window = index()["windows"].get(key)
                opened = int((item.get("pool_info") or {}).get("start_time") or 0)
                opened = opened // 1000 if opened > 10**11 else opened
                if window and not window[0] <= opened < window[1]:
                    opened = window[0]
                pools[key] = dict(sixes=sorted(sixes), pity=pity, opened=opened or start,
                                  seq=int(latest.get(EndfieldPoolType[kind.upper()].value) or 0))
    if not pools:
        raise ValueError("小黑盒中没有可导入的角色寻访记录")
    return pools


def _spread(count: int, after: int | None, before: int | None) -> list[int]:
    """Non-six-stars have no exact timestamp. Distribute them in ten-pull batches."""
    groups = (count + 9) // 10
    stamps = []
    for i in range(groups):
        if after is None:
            ts = before - 60 * (groups - i)
        elif before is None:
            ts = after + 60 * (i + 1)
        else:
            gap = before - after
            ts = after + max(1, gap * (i + 1) // (groups + 1)) if gap > 1 else after
        stamps += [ts] * (10 if i else count - 10 * (groups - 1))
    return stamps


def _older(pool: dict, paid: list[GachaRecord]) -> list[tuple[int, str]] | None:
    """Return the paid prefix only if the overlapping six-stars agree, or None on conflict."""
    sixes, missing = pool["sixes"], pool["pity"]
    before = None
    if paid:
        before = paid[0].gacha_ts
        stored = sum(p.gacha_ts == before for p in paid)
        first = (before, 10 - stored if 1 < stored < 10 else 0)
        older = [s for s in sixes if (s[0] // 1000, s[1]) < first]
        overlap = sixes[len(older):]
        ours = Counter((p.gacha_ts, p.char_name) for p in paid if p.rarity == 6)
        theirs = Counter((ts // 1000, name) for ts, _, name, _ in overlap)
        if theirs - ours:
            return None
        if not older and sum(s[3] for s in sixes) + missing <= len(paid):
            return []
        if ours != theirs:
            return None
        if overlap:
            missing = overlap[0][3] - next(i for i, p in enumerate(paid, 1) if p.rarity == 6)
        else:
            missing -= len(paid)
        if missing < 0:
            return None
        sixes = older
    if not sixes and not paid:
        if not pool["opened"]:
            return None
        return [(ts, "") for ts in _spread(missing, pool["opened"], None)]
    rows = []
    after, remaining = None, 0
    for stamp, pos, name, diff in sixes:
        ts = stamp // 1000
        same = min(remaining, diff - 1)
        head = min(pos, diff - 1 - same)
        rows.extend([(after, "")] * same)
        rows.extend((t, "") for t in _spread(diff - 1 - same - head, after, ts))
        rows.extend([(ts, "")] * head)
        rows.append((ts, name))
        after, remaining = ts, 9 - pos if pos else 0
    same = min(remaining, missing)
    rows.extend([(after, "")] * same)
    rows.extend((ts, "") for ts in _spread(missing - same, after, before))
    return rows


def supplement(char: Character, pools: dict, official: list[GachaRecord]) -> tuple[list[GachaRecord], int]:
    paid = defaultdict(list)
    for p in official:
        if p.item_type == "char" and not p.is_free and p.pos >= 0:
            paid[p.pool_id].append(p)
    rows, skipped = [], 0
    for key, pool in pools.items():
        known = [p for p in paid[key] if not pool["seq"] or p.pos <= pool["seq"]]
        prefix = _older(pool, sorted(known, key=lambda p: (p.gacha_ts, p.pos)))
        if prefix is None:
            skipped += 1
            continue
        rows.extend((ts, key, i, name) for i, (ts, name) in enumerate(prefix))
    return [
        GachaRecord(char.owner_id, char.uid, char.app_code, "char", key, key, "", name, 6 if name else 4,
                    False, False, ts, pos, character_id=char.id)
        for pos, (ts, key, _, name) in enumerate(sorted(rows), -len(rows))
    ], skipped
