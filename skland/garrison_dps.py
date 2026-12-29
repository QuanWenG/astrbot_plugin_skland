"""Resolve a Skland record to a versioned Stronghold damage estimate."""

import gzip
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from math import floor
from pathlib import Path

from .config import RES_DIR
from .garrison import DIFFICULTY_LABELS, MODE_LABELS, SPECIAL_DIFFICULTY_LABELS
from .garrison_dps_engine import (
    DUMMY_WINDOW,
    Battle,
    BondScaling,
    CarltonDance,
    Damage,
    Equipment,
    Fighter,
    Skill,
    Summon,
    Target,
)
from .garrison_support import SupportEffect
from .schemas.arknights.garrison import GARRISON_SEASON, GarrisonChess, GarrisonRecord

VERSIONS = ("V3_1", "V3_1_1")
STANDARD_TARGET = Target("统一靶", 6_501_000, 1000, 25, boss=False, freeze_immune=True)
DEFAULT_ASSUMPTIONS = "单体 · 默认同帧部署、持续在攻击范围内 · 一潜、零信赖、自持加成 0 · 概率按期望结算"
NON_COMBAT_EQUIPMENT = {
    "1_03", "1_04", "2_02", "2_05", "2_06", "2_07", "2_08", "3_11", "3_15",
    "4_01", "4_15", "5_02", "5_03", "5_04", "5_06", "5_09", "6_02",
}
HAMMER_EFFECTS = {"2_03", "3_08", "3_09", "4_05", "5_07"}


@dataclass(frozen=True)
class EquipmentDisplay:
    id: str
    name: str


@dataclass(frozen=True)
class DpsRow:
    slot: int
    char_id: str
    name: str
    tier: int
    promoted: bool
    equipment: tuple[EquipmentDisplay, ...]
    skill: str
    estimates: tuple[str, ...]
    damage: float | None = None
    dps: float | None = None
    dps_series: tuple[float, ...] = ()


@dataclass(frozen=True)
class DpsReport:
    rows: tuple[DpsRow, ...]
    target: Target
    elapsed: float
    killed: bool
    mode: str
    difficulty: str
    version: str
    bonds: tuple[tuple[str, str, int], ...]
    assumptions: tuple[str, ...]


@dataclass(frozen=True)
class Deployment:
    unit: GarrisonChess
    char_id: str
    template: dict
    choice: dict
    tier: int
    promoted: bool
    bonds: frozenset[str]
    equips: tuple[str, ...]


@lru_cache(maxsize=len(VERSIONS))
def read_rules(path: Path) -> dict:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            rules = json.load(stream)
        if rules.get("schema") != 3 or rules.get("season") != GARRISON_SEASON:
            raise ValueError("unknown garrison DPS format")
        return rules
    except (OSError, ValueError) as exc:
        raise ValueError("卫戍协议 DPS 规则包无法加载，请更新插件资源") from exc


def choose_rules(record: GarrisonRecord) -> tuple[dict, bool]:
    if record.activityId and record.activityId != GARRISON_SEASON:
        raise ValueError("该赛季暂无卫戍协议 DPS 规则")
    if record.versionId:
        if record.versionId not in VERSIONS:
            raise ValueError(f"战绩版本 {record.versionId} 暂无卫戍协议 DPS 规则")
        return read_rules(RES_DIR / "garrison_dps" / f"{record.versionId}.json.gz"), False
    latest = read_rules(RES_DIR / "garrison_dps" / f"{VERSIONS[-1]}.json.gz")
    timestamp = record.gameStartTs or record.gameEndTs
    if not timestamp or timestamp >= latest["since"]:
        return latest, not timestamp
    earlier = read_rules(RES_DIR / "garrison_dps" / f"{VERSIONS[0]}.json.gz")
    return earlier, timestamp < earlier["since"]


def mode_candidates(record: GarrisonRecord, rules: dict) -> list[str]:
    mode_type, difficulty = record.modeType.upper(), record.modeDifficulty.upper()
    for explicit in (record.modeId, record.mode):
        if isinstance(explicit, str) and explicit.strip():
            mode = explicit.strip().casefold()
            if exact := [key for key, entry in rules["modes"].items()
                         if mode in (key.casefold(), entry["code"].casefold())]:
                return exact
    return [key for key, entry in rules["modes"].items()
            if entry["type"] == mode_type and entry["difficulty"] == difficulty]


def select_target(record: GarrisonRecord, rules: dict, modes: list[str]) -> Target:
    prefix = "training/" if record.modeType.upper() == "LOCAL" else ""
    boss = max((entry for entry in record.acBossInfo if entry.bossId),
               key=lambda entry: entry.isHidden or rules["bosses"].get(prefix + entry.bossId, {}).get("hidden", False),
               default=None)
    if boss is None:
        return replace(STANDARD_TARGET, fallback="战绩缺少 Boss")
    profile = rules["bosses"].get(prefix + boss.bossId)
    if not profile:
        return replace(STANDARD_TARGET, fallback="Boss 属性未收录")
    health = {profile["health"].get(mode) for mode in modes}
    if len(health) != 1 or None in health:
        return replace(STANDARD_TARGET, fallback="本局难度的 Boss 血量无法确定")
    windows = {rules["modes"][mode]["boss_windows"].get(boss.bossId) for mode in modes}
    window = windows.pop() if len(windows) == 1 else None
    return Target(profile["name"], health.pop(), profile["defense"], profile["resistance"],
                  hidden=boss.isHidden or profile["hidden"], window=window or DUMMY_WINDOW,
                  freeze_immune=profile.get("freeze_immune", True), portrait_id=profile.get("portrait_id", ""))


def item_type(equip_id: str) -> str:
    return equip_id.removeprefix("chess_item_").split("_e_", 1)[0]


def deployment(unit: GarrisonChess, rules: dict) -> Deployment:
    details = unit.chessInfo
    char_id = unit.character_id
    templates = rules["templates"]
    template = templates.get(unit.chessId) or templates.get(details.id) or {}
    diy = template.get("diy", False) or (not template and any(
        "_diy" in (key or "") for key in (unit.chessId, details.id, details.goldenChessId)
    ))
    promoted = unit.is_promoted
    if details.goldenChessId is None and unit.mergeLevel is None:
        promoted = template.get("promoted", promoted)
    tier = details.chessLevel or template.get("tier", 0)
    if not template and char_id and not diy:
        matches = [row for row in templates.values() if char_id in row["operators"]
                   and row["promoted"] == promoted and (not tier or row["tier"] == tier)]
        if len(matches) == 1:
            template = matches[0]
            tier = tier or template["tier"]
    choices = template.get("operators", {})
    if not char_id and len(choices) == 1:
        char_id = next(iter(choices))
    choice = choices.get(char_id, {})
    equips = tuple(entry.equipId for entry in (unit.equips or ()) if entry.equipId)
    # History often returns [] even for preset chess with two innate bonds.
    # Keep extra memberships supplied by the API as well as the versioned defaults.
    memberships = set(template.get("bonds", ()))
    memberships.update(details.bondIds or ())
    # A DIY slot has no preset operator. Match the operator's factions against
    # this season's core bonds, independently of which bonds were activated.
    if diy and not memberships:
        factions = rules["characters"].get(char_id, {}).get("factions", ())
        memberships.update(key for key, bond in rules["bonds"].items()
                           if bond["core"] and any(power in factions for power in bond["power_ids"]))
        if not memberships:
            memberships.add(rules["fallback_bond"])
    if any(item_type(equip) == "6_03" for equip in equips):
        memberships.update(item["bond"] for equip in equips
                           if (item := rules["equipment"].get(equip)) and item["bond"])
    return Deployment(unit, char_id, template, choice, tier, promoted, frozenset(memberships), equips)


def bond_counts(board: list[Deployment], layers: dict[str, int], rules: dict) -> dict[str, int]:
    unique = defaultdict(set)
    for slot, unit in enumerate(board):
        for bond in unit.bonds:
            unique[bond].add(unit.char_id or slot)
    counts = {key: len(value) for key, value in unique.items()}
    if "maniShip" in layers:
        for key in layers:
            if rules["bonds"].get(key, {}).get("core"):
                counts[key] = counts.get(key, 0) + counts.get("maniShip", 0)
    return counts


def interpolate_stats(row: dict, phase: int, level: int) -> list[float]:
    points = row["phases"][min(max(phase, 0), len(row["phases"]) - 1)]
    after = next((index for index, point in enumerate(points) if point[0] >= level), len(points) - 1)
    high = points[after]
    low = points[max(0, after - 1)]
    rank = 0 if high[0] == low[0] else max(0, min(1, (level - low[0]) / (high[0] - low[0])))
    return [start + (end - start) * rank for start, end in zip(low[1:], high[1:], strict=True)]


def cultivation(deploy: Deployment) -> tuple[int, int, int, int]:
    tier = deploy.tier if 1 <= deploy.tier <= 6 else 3
    if deploy.promoted:
        phase, level, rank, stage = 2, (50, 55, 60, 60, 60, 60)[tier - 1], 7, 3 if tier == 6 else 1
    else:
        phase, level, rank, stage = (1, 1, 2, 2, 2, 2)[tier - 1], (55, 60, 1, 1, 1, 1)[tier - 1], 4, 0
    details = deploy.unit.chessInfo
    return (
        details.evolvePhase if details.evolvePhase is not None else deploy.template.get("phase", phase),
        details.charLevel or deploy.template.get("level", level),
        details.skillLevel or deploy.template.get("skill_level", rank),
        details.equipLevel or deploy.template.get("module_level", stage),
    )


def skill_profile(deploy: Deployment, profile: dict, phase: int, level: int, rank: int,
                  rules: dict, estimates: list[str]) -> tuple[str, str, Skill]:
    unit = deploy.unit
    skill_id = unit.skillId
    if skill_id is None:
        usable = [key for key, minimum_phase, minimum_level in profile["skills"]
                  if (phase, level) >= (minimum_phase, minimum_level)]
        skill_id = deploy.choice.get("skill") or next(iter(usable), "")
        if skill_id:
            estimates.append("按棋子默认技能计算")
    if not skill_id:
        return "", "", Skill()
    data = rules["skills"].get(skill_id)
    if data is None:
        estimates.append("技能数据缺失，按普攻计算")
        return skill_id, "", Skill()
    variant = data["levels"][min(len(data["levels"]), max(1, rank)) - 1]
    support = tuple(SupportEffect(**effect) for effect in variant.get("support", ()))
    skill = Skill(**(variant | {"support": support}))
    if skill.estimated:
        estimates.append("技能的特殊机制采用近似值")
    return skill_id, data["name"], skill


def base_damage(profile: dict) -> tuple[str, str]:
    branch = profile["branch"]
    if profile["class"] == "CASTER" or branch in {"incantationmedic", "artsfghter", "ritualist",
                                                 "summoner", "slower", "underminer", "blessing"}:
        kind = "arts"
    else:
        kind = "physical"
    if branch in {"bard", "librator", "phalanx"} or profile["class"] == "MEDIC" and branch != "incantationmedic":
        return "", kind if branch in {"librator", "phalanx"} else ""
    return kind, kind


def traits_for(deploy: Deployment, bonds: frozenset[str], rules: dict, gear: Equipment, estimates: list[str]):
    gains, scaling = [], []
    for key in (deploy.unit.chessInfo.garrisonIds or deploy.template.get("traits", ())):
        trait = rules["traits"].get(key)
        if not trait:
            continue
        params = trait["params"]
        event = params.get("garrison_event_key")
        effect = params.get("key", "")
        ids = tuple(filter(None, params.get("bond_id", "").split(",")))
        if effect == "act1autochess_gar_eff_attrByBond":
            scaling.append(BondScaling(ids, int(params["divide_num"]), params.get("atk", 0),
                                       params.get("attack_speed", 0), params.get("sp_recovery_per_sec", 0)))
        elif effect == "act2autochess_gar_eff_attrByBond_add_onstart":
            scaling.append(BondScaling(ids, int(params["divide_num"]), flat_attack=params["atk"],
                                       duration=params["duration"]))
        elif effect == "act1autochess_gar_eff_chaos":
            gear.weakness = True
        elif event == "gar_event_useskill" and params.get("bond_add_count", 0) > 0:
            if params.get("bond_type") == "bond_self":
                ids = sorted(bonds)
            for bond_id in ids:
                gains.append((bond_id, int(params["bond_add_count"]), int(params.get("max_add_count_per_battle", 99))))
        elif trait["type"] == "GAIN_BUFF" or event in {"gar_event_onstart", "gar_event_battlestart"}:
            estimates.append("卫戍特质按常态估算")
    return tuple(gains), tuple(scaling)


def gear_for(deploy: Deployment, board: list[Deployment], layers: dict[str, int],
             rules: dict, estimates: list[str]) -> Equipment:
    gear = Equipment()
    effect_fns = rules["equipment"]
    if deploy.unit.equips is None:
        estimates.append("战绩缺少装备栏")
    item_ids = list(deploy.equips)
    # Old battle responses can carry the two components instead of the
    # combined item. The combined rule still has both sets of effects.
    if (accelerator := next((item for item in item_ids if item_type(item) == "6_07"), None)) and (
        bow := next((item for item in item_ids if item_type(item) == "4_13"), None)
    ):
        item_ids.remove(accelerator)
        item_ids.remove(bow)
        item_ids.append("chess_item_6_08_e_a")
    for item_id in item_ids:
        item = effect_fns.get(item_id)
        if item is None:
            estimates.append("有未收录装备")
            continue
        kind = item_type(item_id)
        if kind in NON_COMBAT_EQUIPMENT:
            continue
        for effect in item["effects"]:
            if effect.get("key") == "attr_common_global_buff":
                gear.attack += effect.get("atk", 0)
                gear.speed += effect.get("attack_speed", 0)
                continue
            if kind == "6_11":
                hammers = {item_type(equip) for other in board for equip in other.equips} & HAMMER_EFFECTS
                gear.attack += len(hammers) * effect.get("atk_per_hammer", 0)
                if "3_09" in hammers:
                    gear.speed += effect.get("attack_speed", 0)
                if "4_05" in hammers:
                    gear.burn += effect.get("damage_scale", 0)
                if "5_07" in hammers:
                    gear.penetration.append((effect["palsy_prob"], effect["def_penetrate"],
                                             effect["magic_resist_penetrate"]))
                    estimates.append("麻痹覆盖率估算")
                continue
            apply_gear_effect(gear, kind, effect, deploy, board, layers, estimates)
    return gear


def apply_gear_effect(gear: Equipment, kind: str, effect: dict, deploy: Deployment,
                      board: list[Deployment], layers: dict[str, int], estimates: list[str]):
    if kind == "3_03":
        gear.attack_per_skill.append((effect["atk"] * effect["prob"], int(effect["atk_buff_cnt"])))
    elif kind == "2_04":
        gear.sp_per_second += effect.get("sp_recovery_per_sec", 0)
    elif kind == "3_04":
        shared = sum(bool(other.bonds & deploy.bonds) for other in board if other is not deploy)
        gear.initial_sp += effect.get("sp_each_person", 0) * (1 + shared)
    elif kind == "2_10":
        gear.speed_by_time.append((effect["attack_speed"], 1, int(effect["atk_speed_layer_max"])))
    elif kind == "4_11":
        gear.skill_cost *= effect["sp_cost_scale"]
        gear.skill_cost_floor = max(gear.skill_cost_floor, effect["sp_cost_min"])
        gear.skill_speed *= 1 + effect["attack_speed"]
    elif kind == "4_04":
        gear.fading_damage.append((effect["damage_scale"], effect["interval"], effect["ex_interval"],
                                  effect["damage_scale_minus"]))
    elif kind == "3_14":
        gear.extra_damage.extend([Damage("arts", effect["atk_scale"])] * (1 + int(effect.get("double_damage", 0))))
    elif kind == "4_05":
        gear.burn += effect.get("damage_scale", 0)
    elif kind == "5_07":
        gear.penetration.append((effect["palsy_prob"], effect["def_penetrate"], effect["magic_resist_penetrate"]))
        estimates.append("麻痹覆盖率估算")
    elif kind == "3_09":
        gear.speed += effect.get("attack_speed", 0)
    elif kind == "5_08":
        gear.attack += effect["atk"] * min(effect["max_layer"], len(layers))
    elif kind in {"6_07", "6_08", "4_13"}:
        if "layer_max" in effect:
            gear.speed_per_attack.append((effect["attack_speed"], int(effect["layer_max"])))
        elif "prob" in effect:
            gear.attack_procs.append((effect["prob"], effect["atk_scale"]))
        if kind == "6_08" and effect.get("have_splash_damage"):
            gear.splash.append((int(effect["layer_max"]), effect["prob"], effect["atk_scale"], effect["splash_cd"]))
    elif kind == "6_12" and effect.get("atk_scale"):
        gear.extra_damage.append(Damage("true", effect["atk_scale"]))
    elif kind in {"6_09", "6_10"}:
        gear.attack += effect.get("atk", 0)
        gear.speed += effect.get("attack_speed", 0)
        if effect.get("can_double"):
            gear.active_attack += effect.get("atk", 0)
            gear.active_speed += effect.get("attack_speed", 0)
        estimates.append("汲取者受击条件采用默认值")
    elif kind == "5_01":
        gear.weakness = True
    elif kind == "5_10":
        gear.element_multiplier *= effect.get("damage_scale", 1)
    elif kind == "3_02":
        gear.distance_multiplier *= effect["damage_scale"]
        estimates.append("精准狙击镜按远程位距离超过三格计算")
    elif kind == "4_10":
        gear.chill.append((effect["prob"], effect["cold"]))
    elif kind in {"3_01", "3_12", "4_12", "6_05", "2_03"}:
        estimates.append("部分装备的站位或异常联动采用默认值")


def make_fighter(slot, deploy, board, layers, counts, rules, band_id="") -> tuple[DpsRow, Fighter | None]:
    unit = deploy.unit
    character = rules["characters"].get(deploy.choice.get("character", deploy.char_id))
    equipment = tuple(EquipmentDisplay(item, rules["equipment"].get(item, {}).get("name", item))
                      for item in deploy.equips)
    name = unit.chessInfo.charName or (character or {}).get("name") or deploy.char_id or "未知棋子"
    row = DpsRow(slot, deploy.char_id, name, deploy.tier, deploy.promoted, equipment, "", ())
    if character is None:
        return replace(row, estimates=("缺少干员面板",)), None
    estimates = []
    if deploy.tier not in range(1, 7):
        estimates.append("棋子等阶按默认值")
    phase, level, rank, mod_stage = cultivation(deploy)
    attack, interval, speed, _, _ = interpolate_stats(character, phase, level)
    attack = floor(attack + 0.5)
    skill_id, skill_name, skill = skill_profile(deploy, character, phase, level, rank, rules, estimates)
    attack_bonus = 0.0
    crit = (0, 1)
    piercing = poison = sp_pulse = (0, 0)
    defense_penetration = resistance_penetration = 0
    support = []
    extras = []
    carlton_dance = None
    cast_strike = execute_bonus = after_cast_dot = (0, 0)
    chill_duration = 0.0
    for choices in character["talents"]:
        candidate = next((entry for entry in reversed(choices) if entry["potential"] == 0
                          and (phase, level) >= (entry["phase"], entry["level"])), {})
        attack_bonus += candidate.get("atk", 0)
        speed += candidate.get("attack_speed", 0)
        crit = tuple(candidate.get("crit", crit))
        piercing = tuple(candidate.get("piercing", piercing))
        poison = tuple(candidate.get("poison", poison))
        sp_pulse = tuple(candidate.get("sp_pulse", sp_pulse))
        defense_penetration = max(defense_penetration, candidate.get("def_penetrate", 0))
        resistance_penetration = max(resistance_penetration, candidate.get("magic_resist_penetrate", 0))
        support.extend(SupportEffect(**effect) for effect in candidate.get("support", ()))
        if extra := candidate.get("extra_arts"):
            extras.append(Damage("arts", *extra))
        cast_strike = tuple(candidate.get("on_cast", cast_strike))
        execute_bonus = tuple(candidate.get("execute_bonus", execute_bonus))
        after_cast_dot = tuple(candidate.get("after_cast_dot", after_cast_dot))
        carlton_dance = candidate.get("carlton_dance", carlton_dance)
        chill_duration = max(chill_duration, candidate.get("chill_duration", 0))
        if nearby := candidate.get("nearby_attack"):
            nearby_profiles = [rules["characters"].get(other.choice.get("character", other.char_id), {})
                               for other in board if other is not deploy]
            if nearby_profiles:
                factions = {faction for profile in nearby_profiles for faction in profile.get("factions", ())}
                attack_bonus += max([nearby["default"], *(nearby.get(faction, 0) for faction in factions)])
        if candidate.get("estimated"):
            estimates.append("天赋按已知条件估算")
    module = unit.moduleId
    if module is None and mod_stage:
        module = deploy.choice.get("module")
        if module:
            estimates.append("按棋子默认模组计算")
    stage = {}
    if module and mod_stage:
        data = rules["modules"].get(module)
        if data:
            stage = data[min(len(data), mod_stage) - 1]
            attack += stage["stats"].get("atk", 0)
            speed += stage["stats"].get("attack_speed", 0)
            if scale := stage.get("atk_scale_m"):
                extras.append(Damage("arts", scale))
            support.extend(SupportEffect(**effect) for effect in stage.get("support", ()))
            if lisa_fragile := stage.get("lisa_fragile"):
                support = [replace(effect, stats={"fragile": lisa_fragile}) if effect.group == "lisa_t_2" else effect
                           for effect in support]
                if skill_id == "skchr_lisa_3" and skill.support:
                    effect, = skill.support
                    fragile = effect.stats["fragile"] * lisa_fragile / 0.20
                    skill = replace(skill, support=(replace(effect, stats={"fragile": fragile}),))
            if stage["estimated"]:
                estimates.append("模组使用面板属性与已建模效果")
        else:
            estimates.append("模组数据缺失")
    bonds = deploy.bonds
    if "maniShip" in layers and "maniShip" in bonds:
        bonds = bonds | {key for key in layers if rules["bonds"].get(key, {}).get("core")}
    if ("egirShip" in bonds and "egirShip" in layers or "skillfulShip" in layers
            or "ursusShip" in bonds and counts.get("ursusShip", 0) >= 6):
        estimates.append("盟约的站位条件采用默认值")
    if skill.sp_type == "defense" and skill.sp_cost:
        estimates.append("受击回技按未受击计算")
    gear = gear_for(deploy, board, layers, rules, estimates)
    for buff in rules["bands"].get(band_id, ()):
        if band_id == "band_amiya":
            gear.attack += max((buff[f"atk_{i}"] for i in (1, 2, 3) if len(layers) >= buff[f"value_{i}"]), default=0)
        elif band_id == "band_ioleta" and deploy.promoted:
            gear.attack += buff["atk_per_cnt"] * sum(item.promoted for item in board)
        elif band_id == "band_weakness":
            gear.weakness = True
            if deploy.promoted:
                gear.attack += buff.get("atk", 0)
                gear.speed += buff.get("attack_speed", 0)
    gains, scaling = traits_for(deploy, bonds, rules, gear, estimates)
    if deploy.char_id == "char_1050_chen3":
        gear.weakness = True
    damage_type, skill_kind = base_damage(character)
    if skill_kind and not damage_type:
        skill = replace(skill, damage_type=skill.damage_type or skill_kind)
    unique = special_profile(deploy, character, phase, level, skill_id, skill, rules, estimates)
    skill = unique.pop("skill", skill)
    if skill.carlton_splash and carlton_dance:
        token = rules["characters"]["token_10073_morphs_ghost"]
        hp = interpolate_stats(token, phase, level)[-1]
        unique["carlton_dance"] = CarltonDance(token_hp=floor(hp + 0.5), **stage.get("carlton_dance", carlton_dance))
        estimates.append("按溅射范围内有可重生的卡尔顿、目标未被它阻挡估算")
    if skill.charge_by_healing:
        estimates.append("按重构体已部署且持续有治疗目标计算")
    if character["branch"] == "bombarder":
        extra = Damage("physical", character["trait"]["attack@append_atk_scale"])
        extras.extend([extra] * (1 + int(stage.get("attack@enable_third_attack", 0))))
    if "drone" in unique and stage.get("max_atk_scale"):
        initial, step, _ = unique["drone"]
        unique["drone"] = (initial, step, stage["max_atk_scale"])
    if character["branch"] == "hunter":
        unique["normal_scale"] = character["trait"].get("atk_scale", 1)
        unique["magazine"] = character["magazines"][min(phase, len(character["magazines"]) - 1)]
        unique["reload_count"] = 1 + int(stage.get("extra_add", 0))
        estimates.append("猎手按连续索敌和基础装填间隔计算")
    fighter = Fighter(slot, attack, interval, damage_type, skill=skill, attack_bonus=attack_bonus, speed=speed,
                      profession=character["class"], hits=2 if character["branch"] == "sword" else 1,
                      crit=crit, piercing=piercing, poison=poison, sp_pulse=sp_pulse,
                      defense_penetration=defense_penetration, resistance_penetration=resistance_penetration,
                      bonds=frozenset(bonds), ranged=character["position"] in {"RANGED", "ALL"}, promoted=deploy.promoted,
                      equips=deploy.equips, gear=gear, layers_per_skill=gains, bond_scaling=scaling,
                      attack_extras=tuple(extras), cast_strike=cast_strike, execute_bonus=execute_bonus,
                      after_cast_dot=after_cast_dot, ignore_res=stage.get("magic_resist_penetrate_fixed", 0),
                      ignore_def=stage.get("def_penetrate_fixed", 0), sp_on_elite_hit=stage.get("sp_on_elite_hit", 0),
                      support=tuple(support), factions=frozenset(character.get("factions", ())),
                      chill_duration=chill_duration, **unique)
    return replace(row, skill=skill_name, estimates=tuple(dict.fromkeys(estimates))), fighter


def special_profile(deploy, profile, phase, level, skill_id, skill, rules, estimates) -> dict:
    branch = profile["branch"]
    result = {}
    if branch == "funnel":
        trait = profile["trait"]
        result["drone"] = (trait.get("init_atk_scale", 0.2), trait.get("delta_atk_scale", 0.15),
                           trait.get("max_atk_scale", 1.1))
        if skill_id == "skchr_malist_2":
            result["skill"] = replace(skill, hits=2, hit_gap=0.15)
        estimates.append("浮游单元的命中时序估算")
    if deploy.char_id == "char_4009_irene":
        estimates.append("击飞与技能命中时序估算")
    if branch == "librator":
        result["stacking_attack"] = (0.05, 2)
        if skill_id == "skchr_mlynar_3":
            result["skill_bonus_damage"] = (Damage("true", 0.12),)
    if deploy.char_id == "char_1014_nearl2":
        result["deploy_damage"] = (Damage("true", 0.8),)
    if deploy.char_id == "char_4055_bgsnow":
        token = next((rules["characters"][key] for key in profile["tokens"] if key in rules["characters"]), None)
        if token is not None:
            attack, interval, speed, deploy_time, _ = interpolate_stats(token, phase, level)
            if skill_id == "skchr_bgsnow_2":
                deploy_time *= 0.65
            result["summons"] = (Summon(interval * 100 / max(20, speed), "physical", attack=attack,
                                         duration=20, redeploy=deploy_time, defense_reduction=0.23),)
            estimates.append("打字机按贴身部署估算")
    if profile["tokens"] and not result.get("summons") and branch != "funnel" and not skill.carlton_splash:
        estimates.append("召唤物或独立攻击源采用近似值")
    return result


def bond_params(rules: dict) -> dict[str, dict]:
    params = {}
    for name, bond in rules["bonds"].items():
        params[name] = {key: value for effect in bond["effects"] for key, value in effect.items()
                        if key not in {"rule", "key"}}
    sand = params.get("sargonShip", {})
    for short, long in (
        ("sand_base", "[mag_damage].magic_damage_base"), ("sand_per_layer", "[mag_damage].magic_damage_per_stack"),
        ("sand_cap", "[mag_damage].magic_damage_max"), ("sand_active_base", "[mag_damage_2].magic_damage_base"),
        ("sand_active_per_layer", "[mag_damage_2].magic_damage_per_stack"),
    ):
        key = "act3autochess_bond_eff_sargon_power[tile_buff]" + long
        if key in sand:
            sand[short] = sand[key]
    return params


def build_garrison_dps(record: GarrisonRecord) -> DpsReport:
    if not record.chessSquad:
        raise ValueError("这局战绩没有保存干员阵容")
    rules, guessed = choose_rules(record)
    layers = {}
    for item in record.bondInfo:
        if item.activate == 1 and item.bondId:
            layers[item.bondId] = max(layers.get(item.bondId, 0), item.layer)
    board = [deployment(unit, rules) for unit in record.chessSquad]
    counts = bond_counts(board, layers, rules)
    modes = mode_candidates(record, rules)
    target = select_target(record, rules, modes)
    pairs = [make_fighter(slot, item, board, layers, counts, rules, record.bandId) for slot, item in enumerate(board)]
    fighters = [fighter for _, fighter in pairs if fighter is not None]
    params = bond_params(rules)
    priority = ()
    if len(fighters) > 1 and any(effect.cap for fighter in fighters for effect in fighter.support_effects):
        # Fix recipients from a run with unlimited support and Boss debuffs, before any capped ally bonuses.
        preliminary = Battle(fighters, target, layers, counts, params, target.window).run()
        priority = tuple(sorted(preliminary.damage, key=lambda slot: (-preliminary.damage[slot], slot)))
    battle = Battle(fighters, target, layers, counts, params, target.window, support_priority=priority)
    result = battle.run()
    rows = (replace(row, damage=result.damage[row.slot], dps=result.damage[row.slot] / result.seconds,
                    dps_series=result.dps_series[row.slot], estimates=row.estimates + (
                        ("支援范围按默认站位估算",) if row.slot in battle.support.assumed_slots else ()))
            if row.slot in result.damage else row for row, _ in pairs)
    mode = MODE_LABELS.get(record.modeType.upper(), record.modeType or "模式未知")
    difficulty = record.modeDifficulty.upper()
    difficulty = (SPECIAL_DIFFICULTY_LABELS.get(difficulty)
                  or DIFFICULTY_LABELS.get(record.modeType.upper(), {}).get(difficulty)
                  or record.modeDifficulty or "难度未知")
    if len(modes) == 1:
        difficulty = rules["modes"][modes[0]].get("name") or difficulty
    assumptions = [DEFAULT_ASSUMPTIONS]
    if not result.killed:
        assumptions.append(f"采样 {target.window} 秒，未按整局起止时间折算")
    if target.boss and record.modeType.upper() == "MULTI":
        assumptions.append("联合模拟按单人份 Boss 血量结算")
    if guessed:
        assumptions.append("战绩时间缺失或超出规则版本范围，按可用版本估算")
    if record.bondInfo == [] and "bondInfo" not in record.model_fields_set:
        assumptions.append("战绩缺少盟约记录")
    if any(key not in rules["bonds"] for key in layers):
        assumptions.append("存在规则包未收录的盟约")
    return DpsReport(tuple(sorted(rows, key=lambda row: (row.dps is None, -(row.dps or 0), row.slot))),
                     target, result.seconds, result.killed, mode, difficulty, rules["version"],
                     tuple((key, rules["bonds"].get(key, {}).get("name", key), value)
                           for key, value in sorted(layers.items(), key=lambda pair: -pair[1])),
                     tuple(assumptions))
