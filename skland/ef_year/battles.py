# Adapted from Billtranscend/Priestess-QQbot (8dbe332), © 2026 Billtranscend.
# SPDX-License-Identifier: AGPL-3.0-only. See PRIESTESS.md.
"""Choose fastest teams per stage and difficulty across seasons and weekly rotations."""
from __future__ import annotations

import re

from ..schemas.endfield.war_echoes import WarEchoes
from .models import Monuments
from .story import END, this_year

TIERS = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ"
TIER = re.compile(f"([{TIERS}])$")


def _seconds(value):
    return int(value) if str(value).isdecimal() else 0


def _add(records, name, level, dungeon):
    if not name or not dungeon or not dungeon.isPass or not dungeon.bestRecord:
        return
    best = dungeon.bestRecord
    team = [c.charId for c in best.chars if c.charId]
    stamp = _seconds(best.ts)
    if not team or (stamp and not this_year(stamp)):
        return
    row = dict(time=_seconds(best.passTs), at=stamp, team=team)
    key = f"{name}|{level}"
    if key not in records or _rank(row) < _rank(records[key]):
        records[key] = row


def _rank(row):
    return row["time"] or float("inf"), row["at"] or float("inf")


def merge_records(*snapshots: dict) -> dict:
    """Preserve completed rotations when the next response contains only newer seasons."""
    merged = {}
    for records in snapshots:
        for key, row in records.items():
            if key not in merged or _rank(row) < _rank(merged[key]):
                merged[key] = row
    return merged


def war_records(data: WarEchoes) -> dict:
    records = {}
    for season in data.seasons:
        for week in season.weeks:
            if _seconds(week.startTs) >= END:
                continue
            for group in week.dungeonGroups:
                for level, dungeon in (("普通", group.normalDungeon), ("困难", group.hardDungeon),
                                       ("残酷", group.cruelDungeon)):
                    _add(records, group.name or dungeon.name, level, dungeon)
    return records


def split_stage_name(name: str) -> tuple[str, str]:
    """游戏的关卡名 -> (关卡, 级别)。

    分级的丰碑写成「凶行揭明·三位一体Ⅷ」：关卡是带级别的那一段去掉级别，即「三位一体」。
    其他关卡名「·」后面是难度之类的后缀（森空岛的「关一·苦难」），关卡取第一段，级别为空。
    """
    parts = [part.strip() for part in name.split("·")]
    for i, part in enumerate(parts):
        if tier := TIER.search(part):
            return part[: tier.start()].strip() or (parts[i - 1] if i else ""), tier.group(1)
    return parts[0], ""


def monument_records(data: Monuments) -> dict:
    records = {}
    for series in data.indieHardGroups:
        for group in series.dungeonGroups:
            for level, dungeon in (("普通", group.normalDungeon), ("苦难", group.hardDungeon)):
                if dungeon:
                    stage, tier = split_stage_name(dungeon.name)
                    _add(records, stage or group.name, tier or level, dungeon)
            for pos, dungeon in enumerate(group.dungeons, 1):
                stage, tier = split_stage_name(dungeon.name)
                number = _seconds(dungeon.difficultyLevel or dungeon.level or dungeon.difficulty) or pos
                if not tier:
                    stage = group.name or stage
                    tier = TIERS[number - 1] if number <= len(TIERS) else str(number)
                _add(records, stage, tier, dungeon)
    return records
