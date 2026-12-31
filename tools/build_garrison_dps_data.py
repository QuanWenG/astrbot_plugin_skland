"""Build compact Stronghold DPS rules from unpacked, pinned CN game tables."""

import argparse
import gzip
import json
import re
from pathlib import Path

SEASON = "act3autochess"
SEASON_REVISIONS = {
    "V3_1": "35949bf82406c91c122011149f099281104d4698",
    "V3_1_1": "a4a8be6de10f69f96490c0d3e7282759b8b0941c",
}
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "skland/resources/garrison_dps"
STAT_FIELDS = ("atk", "baseAttackTime", "attackSpeed", "respawnTime", "maxHp")
SP_TYPES = {
    "INCREASE_WITH_TIME": "time",
    "INCREASE_WHEN_ATTACK": "attack",
    "INCREASE_WHEN_TAKEN_DAMAGE": "defense",
}
DAMAGE_TYPES = {"物理": "physical", "法术": "arts", "真实": "true", "元素": "element"}
REGULAR_STATS = {"atk", "attack_speed", "base_attack_time", "def", "max_hp", "magic_resistance",
                 "block_cnt", "move_speed", "cost", "times", "atk_scale", "damage_scale",
                 "max_target", "ct", "stun", "attack@trigger_time", "attack@times", "attack@atk_scale",
                 "attack@max_target", "attack@stun", "sluggish", "attack@sluggish",
                 "ability_range_forward_extend", "force", "attack@force"}
CONDITIONS = ("召唤", "弹药", "蓄力", "过载后", "每击倒", "每击杀", "反伤", "重伤", "处决",
              "概率", "几率", "每秒流失", "周围四格", "每有", "上一名", "生命值低于", "生命值高于",
              "相邻", "隐匿", "连锁", "浮游", "过热", "替身")


def read_json(root: Path, relative: str):
    return json.loads((root / relative).read_bytes())


def blackboard(entries):
    return {entry["key"]: entry["valueStr"] if entry.get("valueStr") is not None else entry["value"]
            for entry in entries or ()}


def description(value):
    return re.sub(r"<[^>{}]*>", "", value or "").replace("\\n", "\n")


def condition(item):
    value = item.get("unlockCondition") or item.get("unlockCond") or {}
    return int(value.get("phase", "PHASE_0")[-1]), value.get("level", 1)


def first_number(board, *keys, default=0):
    for key in keys:
        value = board.get(key)
        if isinstance(value, (float, int)):
            return value
    return default


def optional_number(board, key, fallback=0):
    value = board.get(key, fallback)
    return value if isinstance(value, (int, float)) else fallback


def support_effect(group, stats, **options):
    return {"group": group, "stats": stats, **options}


def skill_support(skill_id, bb):
    active = {"trigger": "skill", "assumed_range": True}
    enemy = {**active, "enemy": True}
    match skill_id:
        case "skchr_bldsk_2":
            return support_effect(skill_id, {"attack": bb["atk"]}, **active,
                                  cap=1, include_self=True, duration=bb["duration"])
        case "skchr_haak_3":
            return support_effect(skill_id, {"attack": bb["atk"], "speed": bb["attack_speed"]}, **active,
                                  cap=1, include_self=True)
        case "skchr_cello_3":
            return support_effect(skill_id, {"attack": bb["cello_s_3[atk].atk"]}, **active, cap=1)
        case "skchr_skadi2_2" | "skchr_skadi2_3" | "skchr_heidi_1" | "skchr_sora_2":
            return support_effect(skill_id, {"inspire": bb["atk"]}, **active)
        case "skchr_cetsyr_2":
            return support_effect(skill_id, {"inspire": bb["attack@atk"]}, **active)
        case "skchr_headbr_2":
            return support_effect(skill_id, {"attack": bb["atk"]}, trigger="skill",
                                  include_self=True, professions=["PIONEER"])
        case "skchr_demkni_3":
            return support_effect(skill_id, {"arts_taken": bb["demkni_s_3.damage_scale"] - 1}, **enemy)
        case "skchr_lisa_3":
            # The unmodified E2 talent inflicts 20% Fragile on slowed targets.
            return support_effect("lisa_t_2", {"fragile": 0.20 * bb["scale_delta_to_one"]}, **enemy)
        case "skchr_acsupo_3":
            return support_effect(skill_id, {"fragile": bb["damage_scale"] - 1}, **enemy)
        case "skchr_slbell_2":
            return support_effect(skill_id, {"def": -bb["def"], "res": -bb["magic_resistance"]}, **enemy)
        case "skchr_vodfox_2":
            return support_effect(skill_id, {"def": -bb["def"]}, **enemy, duration=15)
        case "skchr_elysm_2":
            return support_effect(skill_id, {"def": -bb["def"]}, **enemy)
        case "skchr_ifrit_2":
            return support_effect(skill_id, {"def_flat": -bb["def"]}, enemy=True,
                                  trigger="skill_hit", duration=bb["duration"])
        case "skchr_ifrit_3":
            return support_effect(skill_id, {"res_flat": -bb["magic_resistance"]}, enemy=True,
                                  trigger="skill_hit", duration=1)
        case "skchr_svash2_3":
            return support_effect(skill_id, {"fragile": bb["damage_scale"] - 1}, enemy=True,
                                  trigger="skill_hit", duration=bb["weak[limit]"])
        case "skchr_radian_3":
            return support_effect(skill_id, {"arts_fragile": bb["attack@damage_scale"] - 1}, enemy=True,
                                  trigger="skill_hit", duration=bb["attack@weak[magic][limit]"])
    return None


def compile_skill(skill_id, skill):
    variants = []
    for row in skill["levels"]:
        bb = blackboard(row["blackboard"])
        text = description(row.get("description"))
        duration = max(0, row.get("duration") or 0)
        mode = "buff" if duration else "burst"
        damage_types = [DAMAGE_TYPES[value] for value in re.findall(r"(物理|法术|真实|元素)伤害", text)]
        # Data keys for damage multipliers and hit counts are different from
        # attack buffs, target count and SP charges.
        scale_keys = ("attack@atk_scale", "atk_scale")
        times_keys = ("attack@times", "times")
        if skill_id == "skchr_typhon_3":
            scale_keys = ("attack@s3_atk_scale",)
            times_keys = ("attack@s3_max_hit_num",)
            bb["ammo"] = 5
        scale = first_number(bb, *scale_keys, default=1)
        hits = int(first_number(bb, *times_keys, default=1))
        if re.search(r"(连续攻击|连续射击)(两|二|2)次|二连击|二连射", text):
            hits = max(2, hits)
        if re.search(r"(再|随后).{0,8}(追加一次|攻击一次)", text):
            hits = max(2, hits)
        if match := re.search(r"([2-9])次(?:攻击[，,]|攻击力|物理伤害|法术伤害)", text):
            hits = max(hits, int(match.group(1)))
        next_hit = "下次攻击" in text or "下一次攻击" in text
        if not duration and next_hit:
            mode = "next"
        if row["skillType"] == "PASSIVE":
            mode = "passive"
        ammo = int(first_number(bb, "ammo", "max_ammo"))
        if not ammo and "弹药" in text:
            match = re.search(r"(?:有|携带|获得)(\d+)发弹药", text)
            if match:
                ammo = int(match.group(1))
            else:
                ammo = next((int(bb[part]) for part in re.findall(r"\{([\w@.\[\]]+)(?::[^}]+)?\}\s*发弹药", text)
                             if isinstance(bb.get(part), (int, float))), 0)
        if (ammo > 0 and mode != "passive" and "发弹药" in text) or skill_id == "skchr_typhon_3":
            mode = "ammo"
        periodic = None
        period = first_number(bb, "interval", "damage_interval")
        periodic_duration = duration or first_number(bb, "duration")
        if (period > 0 and periodic_duration > 0 and scale != 1
                and ("区域" in text or "每秒" in text or re.search(r"每\{[^}]+}\s*秒", text))
                and ("伤害" in text or "额外攻击" in text)):
            periodic = [period, periodic_duration, scale, damage_types[0] if damage_types else None]
        if skill_id == "skchr_pasngr_3":
            periodic = [period, periodic_duration, scale, "arts"]
        if periodic:
            scale = 1
        hit_gap = first_number(bb, "attack@trigger_time", "attack@s3_trigger_time")
        if hit_gap > 2:
            hit_gap /= 30
        added_periodic = None
        animation = 0
        if skill_id == "skchr_irene_3":
            interval = bb["multi_hit_interval"]
            added_periodic = [interval, interval * bb["multi_times"], bb["multi_atk_scale"], "physical"]
            animation = 4.1
        if skill_id == "skchr_bgsnow_2":
            hit_gap, animation = 0.2, 0.65
        if skill_id == "skchr_irene_1":
            hit_gap = 0.25
        hp_ratio = bb.get("hp_ratio", 0) if "目标当前生命值" in text or "其当前生命值" in text else 0
        max_hp_ratio = bb.get("hp_ratio", 0) if "目标最大生命值" in text or "其最大生命值" in text else 0
        # Zero-duration utility or healing skills never get a synthetic hit.
        deals_burst = ("伤害" in text or any(key in bb for key in scale_keys)) and "攻击力的生命" not in text
        atk_buff = optional_number(bb, "atk") if (
            re.search(r"攻击力\s*\+\s*\{atk(?::[^}]+)?\}", text)
            or mode in {"buff", "ammo", "passive"} and "攻击力" in text and not re.search(r"攻击力的.*治疗", text)
        ) else 0
        if "攻击力降低" in text and atk_buff > 0:
            atk_buff = 0
        sp = row.get("spData") or {}
        note = any(word in text for word in CONDITIONS) or bool(
            set(bb) - REGULAR_STATS - {"ammo"} and not periodic)
        if mode == "burst" and deals_burst and not (periodic or any(key in bb for key in scale_keys)):
            deals_burst = False
            note = True
        if skill_id in {"skchr_angel_1", "skchr_angel_2", "skchr_angel_3", "skchr_pasngr_1",
                        "skchr_pasngr_2", "skchr_pasngr_3", "skchr_malist_2"}:
            note = False
        support = skill_support(skill_id, bb)
        permanent = skill_id in {"skchr_skadi2_2", "skchr_lisa_2"}
        if permanent:
            mode = "buff"
        stops_attacks = skill_id in {"skchr_demkni_3", "skchr_lisa_3", "skchr_elysm_1", "skchr_elysm_2",
                                     "skchr_cello_3", "skchr_skadi2_3", "skchr_ifrit_3"}
        if skill_id in {"skchr_skadi2_3", "skchr_ifrit_3"}:
            periodic = [1, duration, bb["atk_scale"], "true" if skill_id == "skchr_skadi2_3" else "arts"]
        if support and skill_id in {"skchr_bldsk_2", "skchr_haak_3", "skchr_skadi2_2", "skchr_skadi2_3",
                                    "skchr_heidi_1", "skchr_sora_2", "skchr_headbr_2", "skchr_vodfox_2"}:
            atk_buff = 0
        if skill_id == "skchr_svash2_3":
            scale = bb["bird_atk_scale"]
        if skill_id == "skchr_acsupo_3":
            atk_buff = bb["acsupo_s_3.atk"]
        if skill_id == "skchr_gnosis_3":
            scale = 1
        variant = {
            "mode": mode, "duration": duration, "sp_type": SP_TYPES.get(sp.get("spType"), ""),
            "sp_cost": sp.get("spCost") or 0, "initial_sp": sp.get("initSp") or 0,
            "charge": max(1, sp.get("maxChargeTime") or 1), "sp_gain": sp.get("increment") or 1,
            "attack": atk_buff, "speed": 0 if skill_id == "skchr_haak_3" else optional_number(bb, "attack_speed"),
            "interval_delta": optional_number(bb, "base_attack_time"),
            "scale": scale, "hits": max(1, hits), "damage_type": damage_types[0] if damage_types else None,
            "burst": deals_burst, "periodic": periodic, "ammo": ammo,
            "hit_gap": hit_gap, "animation": animation, "added_periodic": added_periodic,
            "current_health_scale": hp_ratio, "max_health_scale": max_hp_ratio,
            "health_damage_type": damage_types[0] if damage_types else "true",
            "health_floor_scale": first_number(bb, "projectile_min_atk_scale"),
            "estimated": note,
            **({"support": [support]} if support else {}),
            **({"permanent": True} if permanent else {}),
            **({"stops_attacks": True} if stops_attacks else {}),
            **({"chill_duration": bb["cold"]} if skill_id == "skchr_gnosis_2" else {}),
            **({"frozen_finish_scale": bb["atk_scale"]} if skill_id == "skchr_gnosis_3" else {}),
        }
        # Separate extra hits, on-cast hits and changes to the normal attack.
        # The generic description parser cannot distinguish these cases.
        if skill_id == "skchr_demetr_1":
            variant["hits"] = 2
        elif skill_id == "skchr_whitew_2":
            variant["damage_type"] = "arts"
        elif skill_id == "skchr_vulpis_3":
            variant["decaying_speed"] = True
        elif skill_id == "skchr_judge_1":
            variant.update(damage_type="physical", bonus_arts=bb["atk_scale_2"])
        elif skill_id == "skchr_vigil_3":
            variant.update(damage_type="physical", hits=3)
        elif skill_id == "skchr_snhunt_2":
            variant.update(burst=True, hits=2, scale=bb["atk_scale_1"], damage_type="physical",
                           lock_attack=True)
        elif skill_id == "skchr_sbell2_3":
            variant.update(scale=bb["attack@atk_scale_s3"], ignore_res=bb["magic_resist_penetrate_fixed"])
        elif skill_id == "skchr_monstr_3":
            variant.update(damage_type="true", charge_by_healing=True)
        elif skill_id == "skchr_morphs_1":
            # No prior defeats on a lone boss to charge the additional stacks.
            variant.update(burst=True, scale=bb["base_atk_scale"], damage_type="arts")
        elif skill_id == "skchr_morphs_3":
            variant.update(scale=bb["attack@atk_scale"], carlton_splash=bb["attack@splash_atk_scale"])
        elif skill_id == "skchr_bldsk_1":
            variant.update(max_health_scale=0, current_health_scale=0, burst=False)
        elif skill_id == "skchr_amiya3_2":
            variant.update(damage_type="true", scale=1, opening_arts=bb["atk_scale"],
                           max_casts=int(bb["skill_max_trigger_time"]))
        elif skill_id == "skchr_tocka_2":
            variant.update(speed=0, support=[support_effect(
                skill_id, {"speed": bb["attack_speed"]}, trigger="skill", duration=bb["buff_duration"],
                cap=int(bb["max_target"]))])
        variants.append(variant)
    return {"name": skill["levels"][-1]["name"], "levels": variants}


def talent_support(char_id, index, bb):
    group = f"{char_id}:{index}"
    match char_id, index:
        case ("char_4179_monstr", 0):
            return support_effect(group, {"attack": bb["atk"]}, assumed_range=True)
        case ("char_4133_logos", 1):
            return support_effect(group, {"res_flat": -bb["magic_resistance"], "arts_flat": bb["atk_addition"]},
                                  enemy=True, trigger="before_hit", duration=bb["duration"])
        case ("char_4037_demetr", 0):
            return support_effect(group, {"def": -bb["attack@def"]}, enemy=True, trigger="attack_hit",
                                  duration=bb["attack@def_dec_duration"], max_stacks=int(bb["attack@limited_stack_cnt"]))
        case ("char_291_aglina", 0):
            return support_effect(group, {"speed": bb["attack_speed"]}, include_self=True)
        case ("char_128_plosis", 0):
            return support_effect(group, {"sp_rate": bb["sp_recovery_per_sec"]}, include_self=True)
        case ("char_358_lisa", 0):
            return support_effect(group, {"sp_rate": bb["sp_recovery_per_sec"]},
                                  include_self=True, professions=["SUPPORT"])
        case ("char_358_lisa", 1):
            return support_effect("lisa_t_2", {"fragile": bb["damage_scale"] - 1}, enemy=True,
                                  trigger="attack_hit", duration=0.8)
        case ("char_401_elysm", 0):
            return support_effect(group, {"speed": bb["attack_speed"]}, trigger="skill", professions=["SNIPER"])
        case ("char_112_siege", 0):
            return support_effect(group, {"attack": bb["atk"]}, include_self=True, professions=["PIONEER"])
        case ("char_180_amgoat", 0):
            return support_effect(group, {"attack": bb["atk"]}, include_self=True, professions=["CASTER"])
        case ("char_4039_horn", 0):
            return support_effect(group, {"attack": bb["atk"]}, include_self=True, professions=["TANK"])
        case ("char_218_cuttle", 0):
            return support_effect(group, {"speed": bb["attack_speed"]}, include_self=True, faction="abyssal")
        case ("char_134_ifrit", 0):
            return support_effect(group, {"res": -bb["magic_resistance"]}, enemy=True, assumed_range=True)
        case ("char_174_slbell" | "char_254_vodfox", 0):
            return support_effect(group, {"fragile": bb["damage_scale"] - 1}, enemy=True, assumed_range=True,
                                  below_hp=bb["hp_ratio"])
    return None


def gnosis_support(bb):
    return [support_effect("gnosis_talent", {"fragile": bb[f"damage_scale_{suffix}"] - 1},
                           enemy=True, assumed_range=True, condition=status)
            for suffix, status in (("cold", "cold"), ("freeze", "frozen"))]


def compile_carlton_dance(bb):
    return {
        "scale": bb["damage_scale"], "interval": bb["interval"], "duration": bb["damage_duration"],
        "ignore_per_stack": bb["pen_per_stack"], "max_stacks": int(bb["morphs_t_2[penetrate].max_stack_cnt"]),
    }


def compile_talent(char_id, index, row):
    text = description(row.get("description") or row.get("upgradeDescription"))
    bb = blackboard(row.get("blackboard"))
    phase, level = condition(row)
    talent = {"phase": phase, "level": level, "potential": row.get("requiredPotentialRank") or 0}
    other_target = any(keyword in text for keyword in ("所有", "其他干员", "友方", "周围", "范围内的我方"))
    conditional = any(keyword in text for keyword in CONDITIONS)
    if not conditional and ("攻击力+" in text or "攻击速度+" in text):
        for attr in ("atk", "attack_speed"):
            if attr in bb and (not other_target or text.startswith(("攻击力+", "攻击速度+"))):
                talent[attr] = bb[attr]
    if ("攻击时" in text or "当次攻击" in text) and "prob" in bb and "atk_scale" in bb:
        talent["crit"] = [bb["prob"], bb["atk_scale"]]
    for key in ("def_penetrate", "magic_resist_penetrate"):
        if key == "def_penetrate" and key in bb and "无视" in text and "prob" in bb:
            talent["piercing"] = [bb["prob"], bb[key]]
        elif key in bb and "无视" in text and not conditional:
            talent[key] = bb[key]
    if "poison_damage" in bb and "中毒" in text:
        talent["poison"] = [bb["poison_damage"], bb.get("duration", 3)]
    if "狙击" in text and "攻击回复" in text and "sp" in bb and "interval" in bb:
        talent["sp_pulse"] = [bb["interval"], bb["sp"]]
    relevant = ("攻击" in text or "伤害" in text or "技力" in text or "召唤" in text)
    recognized = {"crit", "piercing", "poison", "sp_pulse"} & talent.keys()
    if relevant and (len(talent) == 3 or (conditional or other_target) and not recognized):
        talent["estimated"] = True
    if effect := talent_support(char_id, index, bb):
        talent.pop("atk", None)
        talent.pop("attack_speed", None)
        talent.pop("estimated", None)
        talent["support"] = [effect]
    if char_id == "char_1012_skadi2" and index == 1:
        talent["nearby_attack"] = {"default": bb["skadi2_t_2[atk][1].atk"],
                                   "abyssal": bb["skadi2_t_2[atk][2].atk"]}
    if char_id == "char_1047_halo2" and index == 1:
        talent["support"] = [
            support_effect("halo2_talent", {"fragile": bb["halo2_t_1[weak].damage_scale"] - 1},
                           enemy=True, assumed_range=True),
            support_effect("halo2_talent", {"fragile": bb["halo2_t_1[weak].damage_scale_max"] - 1},
                           enemy=True, assumed_range=True, delay=bb["halo2_t_1[weak].interval"]),
        ]
    if char_id == "char_206_gnosis" and index == 0:
        talent["support"] = gnosis_support(bb)
        talent["chill_duration"] = bb["cold"]
    if char_id == "char_4133_logos" and index == 0:
        talent.pop("crit", None)
        talent["extra_arts"] = [bb["atk_scale"], bb["prob"]]
    if char_id == "char_4037_demetr" and index == 0:
        talent["execute_bonus"] = [bb["max_hp_ratio"], bb["max_add_on_scale"]]
    if char_id == "char_4211_snhunt" and index == 0:
        talent["on_cast"] = [bb["atk_scale"], bb["cold"]]
    if char_id == "char_219_meteo" and index == 0:
        talent["crit"] = [bb["prob"], 1 + bb["atk"]]
        talent.pop("atk", None)
    if char_id == "char_4244_tocka" and index == 1:
        talent["after_cast_dot"] = [bb["attack@t2_buff_duration"], bb["attack@t2_magic_atk_scale"]]
    if char_id == "char_4152_morphs" and index == 1:
        talent["carlton_dance"] = compile_carlton_dance(bb)
    return talent


def compile_character(char_id, row):
    phases = []
    for phase in row["phases"]:
        phases.append([[frame["level"], *[frame["data"][key] for key in STAT_FIELDS]]
                       for frame in phase["attributesKeyFrames"]])
    tokens = row.get("displayTokenDict") or {}
    traits = [blackboard(entry.get("blackboard")) for entry in (row.get("trait") or {}).get("candidates") or ()]
    factions = sorted({faction for power in [row.get("mainPower"), *(row.get("subPower") or ())] if power
                       for faction in power.values() if faction})
    return {
        "name": row["name"], "class": row["profession"], "branch": row["subProfessionId"],
        **({"magazines": [int(t["value"]) for t in traits]} if row["subProfessionId"] == "hunter" else {}),
        "position": row["position"], "phases": phases, "factions": factions,
        "skills": [[entry["skillId"], *condition(entry)] for entry in row["skills"]],
        "talents": [[compile_talent(char_id, index, entry) for entry in talent["candidates"]]
                    for index, talent in enumerate(row.get("talents") or ()) if talent.get("candidates")],
        "trait": traits[0] if traits else {}, "tokens": sorted(tokens),
    }


def equipment_effects(effects, effect_id):
    return [{"rule": entry["key"], **blackboard(entry.get("blackboard"))}
            for entry in effects.get(effect_id, ())]


def compile_module(mod_id, phase):
    parts = phase["parts"]
    row = {"stats": blackboard(phase["attributeBlackboard"]),
           "estimated": any(part.get("target") != "DISPLAY" for part in parts)}
    for part in parts:
        overrides = (part.get("overrideTraitDataBundle") or {}).get("candidates") or ()
        for candidate in overrides:
            if candidate.get("requiredPotentialRank"):
                continue
            bb = blackboard(candidate.get("blackboard"))
            for key in ("magic_resist_penetrate_fixed", "def_penetrate_fixed", "attack@enable_third_attack",
                        "max_atk_scale", "atk_scale_m", "extra_add"):
                if key in bb:
                    row[key] = bb[key]
            if "sp" in bb and "精英或领袖" in (candidate.get("additionalDescription") or ""):
                row["sp_on_elite_hit"] = bb["sp"]
            if mod_id == "uniequip_002_demetr" and "attack_speed" in bb:
                row["stats"]["attack_speed"] = bb["attack_speed"]
        candidates = (part.get("addOrOverrideTalentDataBundle") or {}).get("candidates") or ()
        for candidate in candidates:
            if candidate.get("requiredPotentialRank"):
                continue
            bb = blackboard(candidate.get("blackboard"))
            if mod_id == "uniequip_002_whitew" and "weak[limit]" in bb:
                row["support"] = [support_effect(mod_id, {"fragile": bb["damage_scale"] - 1}, enemy=True,
                                                 trigger="attack_hit", duration=bb["weak[limit]"])]
            if mod_id == "uniequip_002_gnosis" and "damage_scale_freeze" in bb:
                row["support"] = gnosis_support(bb)
            if mod_id == "uniequip_003_lisa" and "damage_scale" in bb:
                row["lisa_fragile"] = bb["damage_scale"] - 1
            if mod_id == "uniequip_002_morphs" and "pen_per_stack" in bb:
                row["carlton_dance"] = compile_carlton_dance(bb)
    return row


def compile_templates(game, characters):
    templates = {}
    for chess_id, shop in game["charShopChessDatas"].items():
        operators = {}
        for char_key, mode_key, mod_key, template_key in (
            ("charId", "defaultSkillIndex", "defaultUniEquipId", "tmplId"),
            ("backupCharId", "backupCharSkillIndex", "backupCharUniEquipId", "backupTmplId"),
        ):
            char_id = shop[char_key]
            if char_id:
                template_id = shop.get(template_key) or char_id
                profile = characters[template_id]
                skill_index = shop[mode_key] or 0
                skills = profile["skills"]
                skill = skills[skill_index]["skillId"] if 0 <= skill_index < len(skills) else None
                operators.setdefault(char_id, {"character": template_id, "skill": skill, "module": shop.get(mod_key)})
        for unit_id in (chess_id, shop.get("goldenChessId")):
            if unit_id not in game["charChessDataDict"]:
                continue
            row = game["charChessDataDict"][unit_id]
            status = row["status"]
            templates[unit_id] = {
                "tier": shop["chessLevel"], "promoted": row["isGolden"], "operators": operators,
                "diy": shop["chessType"] == "DIY",
                "phase": int(status["evolvePhase"][-1]), "level": status["charLevel"],
                "skill_level": status["skillLevel"], "module_level": status["equipLevel"],
                "bonds": row.get("bondIds") or [], "traits": row.get("garrisonIds") or [],
            }
    return templates


def compile_bosses(root, game, shared):
    data = read_json(root, "levels/enemydata/enemy_database.json")["enemies"]
    enemies = {row["Key"]: row["Value"][0]["enemyData"] for row in data if row["Value"]}
    training = game.get("trainingData") or {}
    training_bosses = training.get("bossInfoDict") or {}
    training_map = (training.get("overrideAutoChessData") or {}).get("bossInfoDict") or {}
    modes = {key: {"name": row["name"], "code": row["code"], "type": row["modeType"],
                   "difficulty": row["modeDifficulty"]}
             for key, row in game["modeDataDict"].items()}
    for mode, info in modes.items():
        rounds = shared["turnInfoDataDict"].get(mode, {})
        info["boss_windows"] = {
            stage["bossId"]: rounds[number]["normalPhaseTime"]
            for number, stages in game["battleDataDict"].get(mode, {}).items()
            if rounds.get(number, {}).get("isBossTurn")
            for stage in stages if stage.get("bossId")
        }
    boss_map = {}
    for boss_table, identities in ((game["bossInfoDict"], shared["bossInfoDict"]),
                                   (training_bosses, training_map)):
        for boss_id, row in boss_table.items():
            identity = identities.get(boss_id, {})
            enemy_id = identity.get("enemyId")
            enemy = enemies.get(enemy_id)
            if enemy is None:
                continue
            name = enemy["name"]["m_value"]
            attrs = enemy["attributes"]
            profile = {
                "name": name, "hidden": row["isHidingBoss"],
                "portrait_id": enemy_id if enemy_id.endswith("_2") else identity.get("handbookEnemyId") or enemy_id,
                "defense": attrs["def"]["m_value"], "resistance": attrs["magicResistance"]["m_value"],
                "freeze_immune": attrs.get("frozenImmune", {}).get("m_value", False),
                "health": {key: health for key, health in row["bloodDataDict"].items() if key in modes and health > 0},
            }
            key = f"training/{boss_id}" if boss_table is training_bosses else boss_id
            boss_map[key] = profile
    return modes, boss_map


def build_rules(root, version):
    activity = read_json(root, "excel/activity_table.json")
    shared = activity["autoChessData"]
    game = activity["activity"]["AUTOCHESS"][SEASON][version]
    chars = read_json(root, "excel/character_table.json")
    chars.update(read_json(root, "excel/char_patch_table.json")["patchChars"])
    templates = compile_templates(game, chars)
    configured = {template["character"] for row in templates.values() for template in row["operators"].values()}
    characters = {char_id: compile_character(char_id, row) for char_id, row in chars.items()
                  if row.get("phases") and (char_id in configured or char_id.startswith("char_")
                                           and not row["isNotObtainable"])}
    token_ids = {token for row in characters.values() for token in row["tokens"]}
    characters.update({token_id: compile_character(token_id, chars[token_id]) for token_id in token_ids
                       if token_id not in characters and token_id in chars and chars[token_id].get("phases")})
    skills = read_json(root, "excel/skill_table.json")
    skill_ids = {entry[0] for row in characters.values() for entry in row["skills"] if entry[0] in skills}
    modules = read_json(root, "excel/battle_equip_table.json")
    mod_parts = {}
    for mod_id, data in modules.items():
        phases = data["phases"]
        if not phases:
            continue
        mod_parts[mod_id] = [compile_module(mod_id, phase) for phase in phases]
    effects = game["effectBuffInfoDataDict"]
    bands = {band_id: equipment_effects(effects, row["effectId"])
             for band_id, row in game["bandDataListDict"].items()
             if band_id in {"band_amiya", "band_ioleta", "band_weakness"}}
    items = {}
    for item_id, item in game["trapChessDataDict"].items():
        effect = item["effectId"]
        items[item_id] = {
            "name": game["effectInfoDataDict"].get(effect, {}).get("effectName") or item_id,
            "effects": equipment_effects(effects, effect), "bond": item.get("giveBondId"),
        }
    bonds = {}
    for bond_id, row in game["bondInfoDict"].items():
        definition = shared["bondInfoDict"][bond_id]
        bonds[bond_id] = {
            "name": row["name"], "minimum": row["activeCount"], "core": definition["isPower"],
            "power_ids": definition["powerIdList"] if definition["isPower"] else [],
            "effects": equipment_effects(effects, row["effectId"]),
        }
    traits = {key: {"type": row["effectType"], "params": blackboard(row.get("blackboard"))}
              for key, row in game["garrisonDataDict"].items() if row["eventType"] == "IN_BATTLE"}
    modes, bosses = compile_bosses(root, game, shared)
    return {
        "schema": 3, "season": SEASON, "version": version, "commit": SEASON_REVISIONS[version],
        "fallback_bond": game["constData"]["fallbackBondId"],
        "since": shared["versionInfoDict"][version]["startTime"],
        "characters": characters, "templates": templates, "modes": modes, "bosses": bosses,
        "skills": {key: compile_skill(key, skills[key]) for key in sorted(skill_ids)}, "modules": mod_parts,
        "equipment": items, "bonds": bonds, "traits": traits, "bands": bands,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Snapshot root, containing excel and levels")
    parser.add_argument("version", choices=SEASON_REVISIONS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    rules = build_rules(args.root, args.version)
    args.output.mkdir(parents=True, exist_ok=True)
    path = args.output / f"{args.version}.json.gz"
    path.write_bytes(gzip.compress(json.dumps(rules, ensure_ascii=False, sort_keys=True,
                                              separators=(",", ":")).encode("utf-8"), mtime=0))
    print(f"{path} · {len(rules['characters'])} units, {len(rules['templates'])} chess templates, "
          f"{len(rules['bosses'])} bosses")


if __name__ == "__main__":
    main()
