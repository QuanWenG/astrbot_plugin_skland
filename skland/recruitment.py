"""Recruitment matching, BOX projection, catalog cache and long-image layout."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from itertools import combinations
from pathlib import Path
from uuid import uuid4

from . import config as paths
from .exception import SklandError
from .schemas.arknights.recruitment import (
    RecruitmentCandidate, RecruitmentGroup, RecruitmentPool,
    RecruitmentSnapshot, RecruitmentView,
)

logger = logging.getLogger("astrbot")
# Official calculator module 27393 and profession modules 63354 / 77975:
# https://web.hycdn.cn/skland/site/4228.af5d34.js
# https://web.hycdn.cn/skland/site/3354.626906.js
PROFESSION_ORDER = {
    name: index for index, name in enumerate((
        "PIONEER", "WARRIOR", "TANK", "SNIPER", "CASTER", "MEDIC", "SUPPORT", "SPECIAL",
    ))
}
TAG_ALIASES = {
    "近战": "近战位", "远程": "远程位", "高资": "高级资深干员",
    "高级资深": "高级资深干员", "资深": "资深干员", "术士": "术师",
    "术士干员": "术师", "机械": "支援机械", "机器人": "支援机械",
    "回费": "费用回复", "快活": "快速复活",
}


def tag_aliases(pool: RecruitmentPool) -> dict[str, str]:
    names = {tag.tagName for tag in pool.tags}
    aliases = {alias: name for alias, name in TAG_ALIASES.items() if name in names}
    aliases.update({name: name for name in names})
    for name in ("先锋", "近卫", "重装", "狙击", "术师", "医疗", "辅助", "特种"):
        if name in names:
            aliases[name + "干员"] = name
    return aliases


def normalize_tags(tags: str | Sequence[str], pool: RecruitmentPool) -> tuple[str, ...]:
    text = tags if isinstance(tags, str) else " ".join(tags)
    tokens = re.split(r"[\s,，+＋、]+", unicodedata.normalize("NFKC", text).strip())
    aliases = tag_aliases(pool)
    result, unknown = [], []
    for token in filter(None, tokens):
        name = aliases.get(token)
        if name is None:
            unknown.append(token)
        elif name not in result:
            result.append(name)
    if unknown:
        raise ValueError("无法识别公招 TAG：" + "、".join(unknown) + "；请用空格分隔 TAG。")
    if not 1 <= len(result) <= 5:
        raise ValueError("每次请输入或识别 1～5 个不同的公招 TAG。")
    return tuple(result)


def tags_from_ocr(lines: Sequence[tuple[str, float]], pool: RecruitmentPool) -> tuple[str, ...]:
    aliases = tag_aliases(pool)
    # Consume the longest match so 高级资深干员 never also emits 资深干员.
    pattern = re.compile("|".join(re.escape(name) for name in sorted(aliases, key=lambda s: (-len(s), s))))
    result = []
    for text, score in lines:
        if score < 0.70:
            continue
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
        for match in pattern.finditer(text):
            name = aliases[match.group()]
            if name not in result:
                result.append(name)
    if not result:
        raise ValueError("未识别到有效公招 TAG，请发送清晰截图，或输入 /公招识别 TAG1 TAG2。")
    return normalize_tags(result, pool)


def box_potentials(card: dict) -> dict[str, int]:
    """Reject incomplete/invalid BOX data rather than falsely marking missing IDs NEW."""
    if not isinstance(card, dict) or not isinstance(card.get("chars"), list):
        raise ValueError("BOX 干员列表格式无效")
    result = {}
    for item in card["chars"]:
        if not isinstance(item, dict):
            raise ValueError("BOX 干员格式无效")
        char_id, rank = item.get("charId"), item.get("potentialRank")
        if not isinstance(char_id, str) or not char_id or type(rank) is not int or not 0 <= rank <= 5:
            raise ValueError("BOX 潜能数据格式无效")
        if char_id in result and result[char_id] != rank + 1:
            raise ValueError("BOX 潜能数据重复")
        result[char_id] = rank + 1
    return result


def calculate_recruitment(
    pool: RecruitmentPool, tags: str | Sequence[str], *,
    potentials: dict[str, int] | None = None, include_all: bool = False,
) -> tuple[RecruitmentGroup, ...]:
    selected = set(normalize_tags(tags, pool))
    ordered = [tag for tag in pool.tags if tag.tagName in selected]
    result = []
    for size in range(1, min(3, len(ordered)) + 1):
        for combo in combinations(ordered, size):
            ids = tuple(tag.tagId for tag in combo)
            names = tuple(tag.tagName for tag in combo)
            candidates = []
            for op in pool.characters:
                if not set(ids) <= set(op.tagIds) or (op.rarity == 6 and "高级资深干员" not in names):
                    continue
                candidates.append(RecruitmentCandidate(
                    char_id=op.charId, name=op.name, rarity=op.rarity, profession=op.profession,
                    owned=(op.charId in potentials if potentials is not None else None),
                    potential=(potentials.get(op.charId) if potentials is not None else None),
                ))
            if not candidates:
                continue
            candidates.sort(key=lambda op: (
                -op.rarity, PROFESSION_ORDER.get(op.profession, len(PROFESSION_ORDER)), op.char_id,
            ))
            group = RecruitmentGroup(names, ids, tuple(candidates))
            if include_all or group.min_rarity >= 4 or group.has_robot:
                result.append(group)
    result.sort(key=lambda group: (
        any(op.rarity == 3 for op in group.operators),
        -group.operators[0].rarity, -group.operators[-1].rarity,
        len(group.operators),
        PROFESSION_ORDER.get(group.operators[0].profession, len(PROFESSION_ORDER)),
        group.operators[0].char_id, len(group.tags),
    ))
    # BOX data only changes the order inside each group. The official group
    # comparator must always see the canonical first/last candidates above.
    if potentials is not None:
        result = [replace(group, operators=tuple(sorted(
            group.operators, key=lambda op: op.potential or 0,
        ))) for group in result]
    return tuple(result)


class RecruitmentPoolCache:
    def __init__(self, *, clock: Callable[[], float] = time.time, ttl: float = 6 * 3600):
        self.clock, self.ttl = clock, ttl
        self._lock = asyncio.Lock()
        self._path: Path | None = None
        self._snapshot: RecruitmentSnapshot | None = None
        self._failed_at: float | None = None

    def _read(self, path: Path) -> RecruitmentSnapshot | None:
        try:
            payload = json.loads(path.read_text("utf-8"))
            fetched = payload["fetched_at"]
            if (payload.get("version") != 1 or type(fetched) not in (int, float)
                    or not math.isfinite(fetched) or not 0 < fetched <= self.clock()):
                return None
            return RecruitmentSnapshot(RecruitmentPool.model_validate(payload["pool"]), fetched)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _write(path: Path, snapshot: RecruitmentSnapshot) -> None:
        temp = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_text(json.dumps({
                "version": 1, "fetched_at": snapshot.fetched_at,
                "pool": snapshot.pool.model_dump(),
            }, ensure_ascii=False), "utf-8")
            temp.replace(path)
        except OSError:
            logger.warning("公招索引缓存写入失败，继续使用本次在线数据。")
        finally:
            with suppress(OSError):
                temp.unlink(missing_ok=True)

    async def get(self, loader: Callable[[], Awaitable[RecruitmentPool]], *, path: Path | None = None) -> RecruitmentSnapshot:
        path = path or paths.CACHE_DIR / "recruitment" / "pool.json"
        async with self._lock:
            if path != self._path:
                self._path, self._failed_at = path, None
                self._snapshot = await asyncio.to_thread(self._read, path)
            now = self.clock()
            cached = self._snapshot
            if cached and 0 <= now - cached.fetched_at < self.ttl:
                return replace(cached, stale=False)
            if self._failed_at is None or now - self._failed_at >= 60:
                try:
                    pool = await loader()
                except (SklandError, ValueError, OSError) as exc:
                    self._failed_at = now
                    logger.warning("公招索引刷新失败：%s", type(exc).__name__)
                else:
                    self._snapshot = RecruitmentSnapshot(pool, self.clock())
                    self._failed_at = None
                    await asyncio.to_thread(self._write, path, self._snapshot)
                    return self._snapshot
            if cached:
                return replace(cached, stale=True)
            raise ValueError("森空岛公招索引暂时无法获取，请稍后重试。")


RECRUITMENT_COLUMNS = 6


@dataclass(frozen=True)
class RecruitmentSection:
    group: RecruitmentGroup
    columns: int = RECRUITMENT_COLUMNS


def recruitment_sections(view: RecruitmentView) -> list[RecruitmentSection]:
    """Keep each group whole in one long image, with small groups side by side."""
    return [
        RecruitmentSection(group, columns=3 if len(group.operators) <= 3 else RECRUITMENT_COLUMNS)
        for group in view.groups
    ]
