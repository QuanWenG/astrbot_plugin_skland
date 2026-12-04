"""Rank the current season's role archives from a single SQLite snapshot."""
from dataclasses import dataclass, replace
from enum import IntEnum, StrEnum
from fractions import Fraction
from math import sqrt

import aiosqlite

from .garrison import format_garrison_duration, format_garrison_win_rate
from .schemas.arknights.garrison import GARRISON_SEASON


WIN_RATE_MIN_TROPHIES = 100
STRATEGY_MIN_MATCHES = 10
STRATEGY_MIN_VISIBLE_PLACES = 10
STRATEGY_MIN_PERFORMANCE_RATIO = 0.5
STRATEGY_CONFIDENCE_TOLERANCE = 0.05
FAVORITE_STRATEGY_LIMIT = 3


class GarrisonRankMetric(StrEnum):
    TROPHIES = "trophies"
    WIN_RATE = "winrate"
    WIN_STREAK = "streak"
    DURATION = "duration"
    BOSS_KILLS = "boss"
    HIDDEN_BOSS_KILLS = "hidden"

    @property
    def label(self) -> str:
        return {
            self.TROPHIES: "奖杯",
            self.WIN_RATE: "胜率",
            self.WIN_STREAK: "连胜",
            self.DURATION: "游戏时长",
            self.BOSS_KILLS: "BOSS 击杀",
            self.HIDDEN_BOSS_KILLS: "隐秘 BOSS 击杀",
        }[self]


@dataclass(frozen=True)
class GarrisonGroupMember:
    platform_id: str
    group_id: str
    nickname: str


@dataclass(frozen=True)
class GarrisonStrategyStats:
    strategy_id: str
    matches: int
    wins: int

    @property
    def win_rate(self) -> str:
        return format_garrison_win_rate(self.wins, self.matches, precise=True)


@dataclass(frozen=True)
class GarrisonRankRow:
    rank: int
    member_name: str
    doctor_name: str
    trophies: int | None
    win_rate: str
    duration: str
    boss_kills: int
    hidden_boss_kills: int
    favorite_strategies: tuple[GarrisonStrategyStats, ...] = ()
    strategy_stats: GarrisonStrategyStats | None = None
    longest_win_streak: int | None = None
    current_win_streak: int | None = None
    strategy_backfill: bool = False


@dataclass(frozen=True)
class GarrisonRanking:
    rows: list[GarrisonRankRow]
    total: int
    recorded_only: bool
    personal: bool
    pinned_row: GarrisonRankRow | None = None
    metric: GarrisonRankMetric = GarrisonRankMetric.TROPHIES
    overall: bool = False
    strategy_id: str | None = None
    personal_notice: str | None = None

    @property
    def title(self) -> str:
        if self.overall:
            return f"{self.metric.label}总榜"
        if self.personal:
            return "我的群排名" if self.metric == GarrisonRankMetric.TROPHIES else f"我的群{self.metric.label}排名"
        return f"本群{self.metric.label}排行"


async def _role_candidates(db: aiosqlite.Connection, owners: list[str] | None) -> list[aiosqlite.Row]:
    batches = [None] if owners is None else [owners[i:i + 400] for i in range(0, len(owners), 400)]
    candidates = []
    for batch in batches:
        scope = "" if batch is None else " AND c.owner_id IN (" + ",".join("?" for _ in batch) + ")"
        candidates.extend(await (await db.execute(f"""
            SELECT c.id,c.owner_id,c.nickname,COALESCE(d.character_id=c.id,0) AS preferred,
                COALESCE(t.trophies, (SELECT json_extract(r.payload,'$.trophyAfter') FROM garrison_records r
                    WHERE r.character_id=c.id AND r.season_id=?
                    ORDER BY r.game_end_ts DESC,r.record_key DESC LIMIT 1)) AS trophies
            FROM characters c LEFT JOIN character_defaults d ON d.owner_id=c.owner_id AND d.app_code=c.app_code
            LEFT JOIN garrison_season_trophies t ON t.character_id=c.id AND t.season_id=?
            WHERE c.app_code='arknights' AND c.is_available=1 AND (t.trophies>0 OR EXISTS (
                SELECT 1 FROM garrison_records r WHERE r.character_id=c.id AND r.season_id=?
            )) {scope}
        """, (GARRISON_SEASON, GARRISON_SEASON, GARRISON_SEASON, *(batch or ())))).fetchall())
    return candidates


async def _rank_totals(db: aiosqlite.Connection, role_ids: list[int]) -> dict[int, aiosqlite.Row]:
    totals = {}
    for offset in range(0, len(role_ids), 400):
        chunk = role_ids[offset:offset + 400]
        places = ",".join("?" for _ in chunk)
        rows = await (await db.execute(f"""
            SELECT character_id, COUNT(record_key) AS matches,
                SUM(CASE WHEN json_extract(payload,'$.completeState')=1 THEN 1 ELSE 0 END) AS wins,
                CASE WHEN MIN(CASE WHEN start_ts>0 AND game_end_ts>=start_ts THEN 1 ELSE 0 END)=1
                     THEN SUM(game_end_ts-start_ts) END AS seconds,
                SUM((SELECT COUNT(*) FROM json_each(payload,'$.acBossInfo') b
                     WHERE json_extract(b.value,'$.isKilled')=1)) AS boss_kills,
                SUM((SELECT COUNT(*) FROM json_each(payload,'$.acBossInfo') b
                     WHERE json_extract(b.value,'$.isKilled')=1 AND json_extract(b.value,'$.isHidden')=1))
                     AS hidden_boss_kills
            FROM (SELECT c.id AS character_id,r.record_key,r.game_end_ts,r.payload,
                         json_extract(r.payload,'$.gameStartTs') AS start_ts
                  FROM characters c LEFT JOIN garrison_records r ON r.character_id=c.id AND r.season_id=?
                  WHERE c.id IN ({places}))
            GROUP BY character_id
        """, (GARRISON_SEASON, *chunk))).fetchall()
        totals.update((row["character_id"], row) for row in rows)
    return totals


async def _rank_strategies(
    db: aiosqlite.Connection, role_ids: list[int], strategy_id: str | None = None,
) -> dict[int, list[GarrisonStrategyStats]]:
    results = {}
    band_filter = "band_id=?" if strategy_id is not None else "typeof(band_id)='text' AND trim(band_id)<>''"
    band_params = (strategy_id,) if strategy_id is not None else ()
    for offset in range(0, len(role_ids), 400):
        chunk = role_ids[offset:offset + 400]
        places = ",".join("?" for _ in chunk)
        rows = await (await db.execute(f"""
            SELECT character_id, band_id, COUNT(*) AS matches,
                SUM(CASE WHEN outcome=1 THEN 1 ELSE 0 END) AS wins, MAX(game_end_ts) AS last_played
            FROM (SELECT character_id, game_end_ts, json_extract(payload,'$.bandId') AS band_id,
                         json_extract(payload,'$.completeState') AS outcome
                  FROM garrison_records WHERE season_id=? AND character_id IN ({places}))
            WHERE {band_filter}
            GROUP BY character_id, band_id
            ORDER BY character_id, matches DESC, last_played DESC, band_id
        """, (GARRISON_SEASON, *chunk, *band_params))).fetchall()
        for row in rows:
            results.setdefault(row["character_id"], []).append(
                GarrisonStrategyStats(row["band_id"], row["matches"], row["wins"]))
    return results


async def _rank_win_streaks(db: aiosqlite.Connection, role_ids: list[int]) -> dict[int, aiosqlite.Row]:
    """Count multiplayer Ultimate Simulation streaks in reverse match order."""
    streaks = {}
    for offset in range(0, len(role_ids), 400):
        chunk = role_ids[offset:offset + 400]
        places = ",".join("?" for _ in chunk)
        rows = await (await db.execute(f"""
            WITH outcomes AS (
                SELECT character_id, game_end_ts, record_key,
                       CASE WHEN json_extract(payload,'$.completeState')=1 THEN 1 ELSE 0 END AS won
                FROM garrison_records
                WHERE season_id=? AND character_id IN ({places})
                  AND json_extract(payload,'$.modeType')='MULTI'
                  AND upper(json_extract(payload,'$.modeDifficulty'))='ABYSS'
            ), streak_groups AS (
                SELECT character_id, won,
                       SUM(1-won) OVER (PARTITION BY character_id ORDER BY game_end_ts DESC, record_key DESC
                                        ROWS UNBOUNDED PRECEDING) AS non_wins
                FROM outcomes
            )
            SELECT character_id, MAX(wins) AS longest_win_streak,
                   MAX(CASE WHEN non_wins=0 THEN wins ELSE 0 END) AS current_win_streak
            FROM (SELECT character_id, non_wins, SUM(won) AS wins FROM streak_groups GROUP BY character_id, non_wins)
            GROUP BY character_id
        """, (GARRISON_SEASON, *chunk))).fetchall()
        streaks.update((row["character_id"], row) for row in rows)
    return streaks


def _rank_score(metric: GarrisonRankMetric, totals: aiosqlite.Row) -> int | Fraction | None:
    if not totals["matches"]:
        return None
    if metric == GarrisonRankMetric.WIN_RATE:
        return Fraction(totals["wins"], totals["matches"])
    if metric == GarrisonRankMetric.DURATION:
        return totals["seconds"]
    if metric == GarrisonRankMetric.BOSS_KILLS:
        return totals["boss_kills"]
    return totals["hidden_boss_kills"]


def _strategy_wilson_scores(stats: GarrisonStrategyStats) -> tuple[float, float]:
    """Return the 95% Wilson lower bound and the precision of the win-rate estimate."""
    rate = stats.wins / stats.matches
    adjustment = 1.96 ** 2 / stats.matches
    denominator = 1 + adjustment
    midpoint = (rate + adjustment / 2) / denominator
    half_width = sqrt(adjustment * (rate * (1 - rate) + adjustment / 4)) / denominator
    lower_bound = midpoint - half_width
    confidence = 1 - (half_width + abs(rate - midpoint))
    return lower_bound, confidence


class _RankTier(IntEnum):
    SUPPLEMENTAL = 0
    BACKFILL = 1
    QUALIFIED = 2


@dataclass(frozen=True)
class _ScoredRole:
    role: aiosqlite.Row
    score: int | Fraction
    tier: _RankTier

    @property
    def preference(self) -> tuple[_RankTier, int | Fraction, int, int]:
        return self.tier, self.score, self.role["preferred"], -self.role["id"]


def _fill_strategy_slots(best: dict[str | tuple[str, str], _ScoredRole], margins: dict[int, float]) -> None:
    """Fill missing places after choosing one record per player."""
    qualified = sum(candidate.tier == _RankTier.QUALIFIED for candidate in best.values())
    vacancies = STRATEGY_MIN_VISIBLE_PLACES - qualified
    if vacancies <= 0:
        return
    candidates = sorted(
        ((owner, candidate) for owner, candidate in best.items()
         if candidate.tier == _RankTier.SUPPLEMENTAL and candidate.role["id"] in margins),
        key=lambda item: (-margins[item[1].role["id"]], -item[1].score, item[1].role["id"]),
    )
    for owner, candidate in candidates[:vacancies]:
        best[owner] = replace(candidate, tier=_RankTier.BACKFILL)


async def read_garrison_ranking(
    db: aiosqlite.Connection, names: dict[str, str] | None, *,
    limit: int = 10, personal_owner: str | None = None, pin_personal: bool = False,
    metric: GarrisonRankMetric = GarrisonRankMetric.TROPHIES, recorded_only: bool = False,
    strategy_id: str | None = None,
) -> GarrisonRanking:
    """Rank the supplied group members, or all locally archived users when names is None."""
    if not 1 <= limit <= 30:
        raise ValueError("排行人数必须在 1–30 之间")
    by_strategy = strategy_id is not None
    metric = GarrisonRankMetric.WIN_RATE if by_strategy else GarrisonRankMetric(metric)
    if not db.in_transaction:
        await db.execute("BEGIN")
    overall = names is None
    roles = await _role_candidates(db, None if overall or by_strategy else list(names))
    by_win_rate = metric == GarrisonRankMetric.WIN_RATE
    if by_win_rate:
        roles = [role for role in roles if role["trophies"] is not None and role["trophies"] >= WIN_RATE_MIN_TROPHIES]
    # Only metrics scored from the combined totals need them for every candidate.
    by_cups = metric == GarrisonRankMetric.TROPHIES
    by_streak = metric == GarrisonRankMetric.WIN_STREAK
    role_ids = [role["id"] for role in roles]
    needs_totals_to_rank = not (by_cups or by_strategy or by_streak)
    totals = await _rank_totals(db, role_ids) if needs_totals_to_rank else {}
    streaks = await _rank_win_streaks(db, role_ids) if by_streak else {}
    target_stats = {}
    primary_strategy_roles = set()
    strategy_margins = {}
    if by_strategy:
        strategies = await _rank_strategies(db, role_ids, strategy_id)
        target_stats = {
            role_id: stats[0] for role_id, stats in strategies.items()
            if stats[0].matches >= STRATEGY_MIN_MATCHES
        }
        scores = {role_id: _strategy_wilson_scores(stat) for role_id, stat in target_stats.items() if stat.wins > 0}
        best_lower_bound = max((lower_bound for lower_bound, _ in scores.values()), default=0.0)
        performance_cutoff = best_lower_bound * STRATEGY_MIN_PERFORMANCE_RATIO
        confidences = {
            role_id: confidence for role_id, (lower_bound, confidence) in scores.items()
            if lower_bound >= performance_cutoff
        }
        confidence_cutoff = max(confidences.values(), default=0.0) - STRATEGY_CONFIDENCE_TOLERANCE
        strategy_margins = {
            role_id: min(lower_bound - performance_cutoff, confidence - confidence_cutoff)
            for role_id, (lower_bound, confidence) in scores.items()
        }
        primary_strategy_roles = {role_id for role_id, margin in strategy_margins.items() if margin >= 0.0}
        # Group boards use the same qualification cutoff as the total board.
        if names is not None:
            roles = [role for role in roles if role["owner_id"] in names]
    qq_keys = {}
    if overall:
        async with db.execute("SELECT owner_id,platform_id,union_key FROM garrison_qq_identities") as cursor:
            async for item in cursor:
                qq_keys[item["owner_id"]] = (item["platform_id"], item["union_key"])
    requester = qq_keys.get(personal_owner, personal_owner)
    best = {}
    personal_notice = None
    for role in roles:
        owner = qq_keys.get(role["owner_id"], role["owner_id"])
        if by_strategy:
            stat = target_stats.get(role["id"])
            if stat is None:
                if owner == requester:
                    personal_notice = "场次不足，暂未上榜"
                continue
            value = Fraction(stat.wins, stat.matches)
        elif by_streak:
            streak = streaks.get(role["id"])
            value = streak["longest_win_streak"] if streak is not None else None
        else:
            value = role["trophies"] if by_cups else _rank_score(metric, totals[role["id"]])
        if value is None:
            continue
        tier = _RankTier.QUALIFIED if not by_strategy or role["id"] in primary_strategy_roles else _RankTier.SUPPLEMENTAL
        candidate = _ScoredRole(role, value, tier)
        previous = best.get(owner)
        if previous is None or candidate.preference > previous.preference:
            best[owner] = candidate

    if by_strategy:
        _fill_strategy_slots(best, strategy_margins)
    ordered = sorted(best.items(), key=lambda item: (-item[1].tier, -item[1].score, item[1].role["id"]))
    listed_count = sum(candidate.tier != _RankTier.SUPPLEMENTAL for candidate in best.values())
    personal_only = personal_owner is not None and not pin_personal
    selected = []
    rank = 0
    previous_key = None
    for position, (owner, candidate) in enumerate(ordered, 1):
        key = candidate.tier, candidate.score
        if key != previous_key:
            rank = position
            previous_key = key
        is_owner = owner == requester
        listed = is_owner if personal_only else position <= limit and candidate.tier != _RankTier.SUPPLEMENTAL
        if listed or (pin_personal and is_owner):
            selected.append((rank, candidate, listed, is_owner))

    visible_ids = [candidate.role["id"] for _, candidate, _, _ in selected]
    if not needs_totals_to_rank:
        totals = await _rank_totals(db, visible_ids)
    favorites = await _rank_strategies(db, visible_ids)
    rows = []
    pinned_row = None
    for rank, candidate, listed, is_owner in selected:
        role = candidate.role
        role_id = role["id"]
        stats = totals[role_id]
        streak = streaks.get(role_id)
        row = GarrisonRankRow(
            rank, "" if overall else names[role["owner_id"]], role["nickname"], role["trophies"],
            format_garrison_win_rate(stats["wins"], stats["matches"], precise=by_win_rate),
            format_garrison_duration(stats["seconds"]),
            stats["boss_kills"], stats["hidden_boss_kills"],
            tuple(favorites.get(role_id, ())[:FAVORITE_STRATEGY_LIMIT]),
            target_stats.get(role_id),
            longest_win_streak=streak["longest_win_streak"] if streak is not None else None,
            current_win_streak=streak["current_win_streak"] if streak is not None else None,
            strategy_backfill=candidate.tier == _RankTier.BACKFILL,
        )
        if listed:
            rows.append(row)
        if pin_personal and is_owner:
            pinned_row = row
    if requester in best:
        personal_notice = None
    return GarrisonRanking(rows, listed_count, recorded_only, personal_only, pinned_row, metric, overall,
                           strategy_id, personal_notice)
