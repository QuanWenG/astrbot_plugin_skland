# Adapted from Billtranscend/Priestess-QQbot (8dbe332), © 2026 Billtranscend.
# SPDX-License-Identifier: AGPL-3.0-only. See PRIESTESS.md.
"""Turn the stored pulls, card, and best teams into the annual report."""
from __future__ import annotations

from collections import Counter
from datetime import date

from ..models import GachaRecord
from . import pulls
from .models import YearCard, index
from .story import (
    Moment, Newcomer, Panel, Story, busiest, by_arrival, day_of, days_since,
    figures, first_of, sanity, star_word, this_year, written,
)
from .training import Training, game_id, train

PLAYER = "管理员"
OPENED = date(2026, 1, 22)  # 开服
NEARLY = 3  # 差这么几位就写出来
HARDEST = "残酷"  # 战争回响最高的难度
CREW = 6  # 上场最多的列几位


def _newcomer(one: Training) -> Newcomer:
    data = one.char.charData
    return Newcomer(data.name, data.stars, data.avatarSqUrl, one.char.ownTs, game_id(one.char))


def _company(newcomers: tuple[Newcomer, ...], missing: int | None) -> str:
    """来了几位；missing 是还有几位没来，不知道时是 None。"""
    count, six = len(newcomers), sum(one.stars == 6 for one in newcomers)
    if missing == 0:
        return f"{count} 位干员全部到齐"
    if missing and missing <= NEARLY:
        return f"来了 {count} 位干员，还差 {missing} 位到齐"
    return f"来了 {count} 位干员" + (f"，六星 {six} 位" if six else "")


def _best(trained: list[Training], times: dict[str, int]) -> Training:
    """练得最好的一位。好几位练得一样好是常事：比谁在高难关卡里上场多，再比谁先来。名片里的先后会变，不能照它。"""
    return min(trained, key=lambda one: (
        *(-part for part in one.grade), -times.get(one.char.charData.id, 0), one.char.ownTs, one.char.charData.name))


def _played(clears: dict[str, dict]) -> list[tuple[str, int]]:
    """谁在几关里上过场，多的在前；一关打了几个难度只算一次。clears 是存着的通关记录："关卡|难度" → 用时和阵容。"""
    played = {(key.partition("|")[0], one) for key, clear in clears.items() for one in clear.get("team") or []}
    return sorted(Counter(operator for _, operator in played).items(), key=lambda item: (-item[1], item[0]))


def _stages(card: YearCard, clears: dict[str, dict], most: list[tuple[Newcomer, int]]) -> Panel | None:
    monuments = [(one.name, sum(stage.topped for stage in one.dungeonGroups), len(one.dungeonGroups)) for one in card.indieHard.indieHardGroups]
    topped, stages = sum(done for _, done, _ in monuments), sum(count for _, _, count in monuments)
    echoes = sum(key.endswith(f"|{HARDEST}") for key in clears)
    if not (topped or echoes or most):
        return None
    return Panel(
        "高难关卡", figures(("影拓丰碑最高难度", str(topped), f"/ {stages} 关"), (f"战争回响{HARDEST}", str(echoes), "关")),
        crew=tuple((who, f"{count} 关") for who, count in most[:CREW]), crew_label="上场最多的",
        bars=tuple((name, done / count) for name, done, count in reversed(monuments) if count) if topped else (),
    )


def _moments(newcomers: tuple[Newcomer, ...], best: Newcomer, today: date | None) -> tuple[Moment, ...]:
    """同一个人不写两遍：练得最好的就是第一位六星时，换成最热闹的一天。"""
    first, last = first_of(newcomers), newcomers[-1]
    opening = "，开服当天" if first.day == OPENED else ""
    label = "练得最好的六星" if best.stars == 6 else "练得最好的"
    middle = (Moment(label, best, f"相处 {days_since(best.day, today)} 天"),) if best not in (first, last) else busiest(newcomers, first, last)
    latest = (Moment("最近来的", last, written(last.day)),) if last != first else ()
    return (Moment(f"第一位{star_word(first)}", first, written(first.day) + opening), *middle, *latest)


def story_of(card: YearCard, records: list[GachaRecord], clears: dict[str, dict], *,
             today: date | None = None, notices: tuple[str, ...] = ()) -> Story:
    if card.base.createTime <= 0:
        raise ValueError("森空岛没有返回有效的建号日期")
    trained = [train(c) for c in card.chars if this_year(c.ownTs) and c.charData.id]
    if not trained:
        if not card.chars or not any(c.ownTs for c in card.chars):
            raise ValueError("未取得干员加入时间，请检查森空岛干员展示设置后重试")
        raise ValueError("这个终末地角色 2026 年没有来过新干员，画不出这张图")
    faces = {one.char.charData.id: _newcomer(one) for one in trained}
    newcomers = by_arrival(faces.values())
    others = tuple(one for one in newcomers if one.name != PLAYER) or newcomers
    played = _played(clears)
    candidates = [t for t in trained if (who := faces[t.char.charData.id]).stars == 6 and who in others]
    best = _best(candidates or trained, dict(played))
    most = [(faces[op], count) for op, count in played if op in faces]
    began, cover = day_of(card.base.createTime), most[0][0] if most else faces[best.char.charData.id]
    art = next(c.charData.illustrationUrl for c in card.chars if c.charData.name == cover.name)
    chests = [level.trchestCount for d in card.domain for level in (d.levels or d.collections)]
    found = sum(c.count for c in chests)
    complete = bool(chests) and all(c.total is not None and c.total == c.count for c in chests)
    by_name = {one.name: one.avatar for one in newcomers}
    missing = None
    if len(trained) == len(card.chars) and card.base.charNum in (0, len(card.chars)):
        # Only include operators released in the 2026 catalog, and only one administrator.
        catalog = {o["name"] for o in index()["operators"].values()}
        if by_name.keys() <= catalog:
            missing = len(catalog - {PLAYER} - by_name.keys())
    else:
        notices += ("仅统计已公开且有加入时间的 2026 年干员",)
    panels = pulls.endfield(records, lambda _, name: by_name.get(name, ""), began), _stages(card, clears, most)
    return Story(
        name=card.base.name, uid=card.base.roleId,
        said=(
            f"{written(began)}来到塔卫二" + ("，开服第一天就在" if began == OPENED else ""),
            _company(newcomers, missing),
        ),
        art=art, cover_id=cover.game_id, notices=notices,
        starring=f"上场最多 {cover.name}，{most[0][1]} 关" if most else f"练得最好 {cover.name}",
        figures=figures(
            ("一起走过", f"{days_since(began, today):,}", "天"),
            ("等级技能天赋全满", str(sum(t.body for t in trained)), "位"),
            sanity("养成折合理智", sum(t.spent for t in trained)),
            ("储藏箱全部打开" if complete else "打开储藏箱", f"{found:,}", "个"),
        ),
        newcomers=newcomers, moments=_moments(others, faces[best.char.charData.id], today),
        panels=tuple(filter(None, panels)),
    )
