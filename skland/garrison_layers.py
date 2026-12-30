"""Average bond layers in archived multiplayer Ultimate Simulation matches."""

import json
from dataclasses import dataclass
from fractions import Fraction
from unicodedata import normalize

import aiosqlite

from .config import RES_DIR, config
from .garrison_dps import VERSIONS, read_rules
from .schemas.arknights.garrison import GARRISON_SEASON


LAYER_MIN_MATCHES = 10
LAYER_TARGET_PLAYERS = 10
FAVORITE_CORE_LIMIT = 3


def layer_bonds() -> dict[str, dict]:
    # The season's core flag comes from isPower in the bundled game rules.
    return read_rules(RES_DIR / "garrison_dps" / f"{VERSIONS[-1]}.json.gz")["bonds"]


def resolve_garrison_bond(value: str) -> str:
    name = normalize("NFKC", value).strip().casefold()
    for key, bond in layer_bonds().items():
        if name in (key.casefold(), bond["name"].casefold()):
            return key
    raise ValueError("未找到该盟约，请使用本赛季的盟约名或 ID，例如「炎」或「精准」")


def layer_thresholds() -> dict[str, int]:
    overrides = config.garrison_layer_thresholds
    result = {}
    for key, bond in layer_bonds().items():
        default = 150 if bond["core"] else 50
        value = overrides.get(key) if isinstance(overrides, dict) else None
        try:
            result[key] = max(0, int(value)) if value is not None else default
        except (TypeError, ValueError, OverflowError):
            result[key] = default
    return result


@dataclass(slots=True)
class GarrisonLayerStats:
    bond_id: str | None
    matches: int = 0
    total: int = 0
    last_played: int = 0

    @property
    def average(self) -> Fraction:
        return Fraction(self.total, self.matches)

    @property
    def formatted(self) -> str:
        return f"{self.total / self.matches:.2f}".rstrip("0").rstrip(".")


def _match_scores(
    bonds: list[dict], thresholds: dict[str, int], cores: set[str], target: str | None,
) -> dict[str | None, int]:
    """Compute all core scores for the favorites column and the requested score once per match."""
    layers = {}
    for bond in bonds:
        if not isinstance(bond, dict) or bond.get("activate") != 1:
            continue
        key = bond.get("bondId")
        if not isinstance(key, str) or key not in thresholds:
            continue
        layer = bond.get("layer")
        if isinstance(layer, int) and layer > thresholds[key]:
            layers[key] = max(layers.get(key, 0), layer)
    if not layers:
        return {}
    if target in cores:
        # Use each core's own layers for both the ranking and the favorites column.
        return {key: value for key, value in layers.items() if key in cores}

    small = sum(value for key, value in layers.items() if key not in cores)
    scores: dict[str | None, int] = {key: value + small for key, value in layers.items() if key in cores}
    if target is None:
        # Several cores can share a small bond. Count it only once in the combined score.
        scores[None] = sum(layers.values())
    elif target in layers:
        scores[target] = layers[target]
    return scores


async def read_layer_stats(
    db: aiosqlite.Connection, role_ids: list[int], bond_id: str | None,
) -> tuple[dict[int, GarrisonLayerStats], dict[int, tuple[GarrisonLayerStats, ...]]]:
    thresholds = layer_thresholds()
    cores = {key for key, bond in layer_bonds().items() if bond["core"]}
    if bond_id is not None and bond_id not in thresholds:
        raise ValueError("未找到该盟约，请使用本赛季的盟约名或 ID")

    targets, favorites = {}, {}
    for offset in range(0, len(role_ids), 400):
        chunk = role_ids[offset:offset + 400]
        places = ",".join("?" for _ in chunk)
        by_role = {}
        async with db.execute(f"""
            SELECT character_id, game_end_ts, json_extract(payload,'$.bondInfo') AS bonds
            FROM garrison_records WHERE season_id=? AND character_id IN ({places})
              AND json_extract(payload,'$.modeType')='MULTI'
              AND upper(json_extract(payload,'$.modeDifficulty'))='ABYSS'
              AND json_type(payload,'$.bondInfo')='array'
        """, (GARRISON_SEASON, *chunk)) as cursor:
            async for role_id, ended, bonds in cursor:
                scores = _match_scores(json.loads(bonds), thresholds, cores, bond_id)
                if not scores:
                    continue
                stats = by_role.setdefault(role_id, {})
                for key, value in scores.items():
                    if key not in stats:
                        stats[key] = GarrisonLayerStats(key)
                    item = stats[key]
                    item.matches += 1
                    item.total += value
                    item.last_played = max(item.last_played, ended)

        for role_id, stats in by_role.items():
            if bond_id not in stats:
                continue
            targets[role_id] = stats[bond_id]
            ordered = sorted((item for key, item in stats.items() if key in cores),
                             key=lambda item: (-item.matches, -item.last_played, item.bond_id))
            favorites[role_id] = tuple(ordered[:FAVORITE_CORE_LIMIT])
    return targets, favorites


def layer_entry_matches(
    stats: dict[int, GarrisonLayerStats], owners: dict[int, str | tuple[str, str]],
) -> int:
    """Each player contributes only their most played role to the cutoff."""
    most_played = {}
    for role_id, item in stats.items():
        owner = owners[role_id]
        most_played[owner] = max(most_played.get(owner, 0), item.matches)
    if len(most_played) < LAYER_TARGET_PLAYERS:
        return LAYER_MIN_MATCHES
    tenth = sorted(most_played.values(), reverse=True)[LAYER_TARGET_PLAYERS - 1]
    return max(LAYER_MIN_MATCHES, (tenth + 1) // 2)
