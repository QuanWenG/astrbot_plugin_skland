# Adapted from Billtranscend/Priestess-QQbot (8dbe332), © 2026 Billtranscend.
# SPDX-License-Identifier: AGPL-3.0-only. See PRIESTESS.md.
"""Six equally weighted training dimensions and material-equivalent stamina."""
from dataclasses import dataclass

from .models import Operator, index

ATTRS = {"equip_attr_str", "equip_attr_agi", "equip_attr_wisd", "equip_attr_will"}


@dataclass(frozen=True)
class Training:
    char: Operator
    body: bool
    grade: tuple[float, int, int]
    spent: float


def game_id(char: Operator) -> str:
    data = char.charData
    if data.name == "管理员":
        return "chr_0003_endminf" if "FEMALE" in char.gender or data.id == "chr_0003_endminf" else "chr_0002_endminm"
    return next((cid for cid, row in index()["operators"].items() if row["name"] == data.name), "")


def _refined(char: Operator, limit: int) -> int:
    useful = index()["operators"].get(game_id(char), {}).get("useful", ())
    count = 0
    for slot in (char.bodyEquip, char.armEquip, char.firstAccessory, char.secondAccessory):
        if not slot or not slot.equipData.canEnhance:
            continue
        props = [str(i) for i, attr in enumerate(slot.equipData.properties, 1)
                 if attr and not (useful and attr in ATTRS and attr not in useful)]
        if props and sum(slot.enhance.get(i, 0) for i in props) >= limit * len(props):
            count += 1
    return count


def _at(steps, level):
    return steps[min(max(level, 1), len(steps)) - 1]


def _spent(char: Operator, etched: list[int]) -> float:
    costs = index()["costs"]
    weapon, talent = char.weapon, char.talent
    lines = {}
    for node in (*talent.attrNodes, *talent.latestPassiveSkillNodes):
        key = node.rsplit("_", 1)[0]
        lines[key] = max(lines.get(key, 0), costs["talents"].get(node, 0))
    gem = 0
    if weapon.gem and weapon.gem.gemData.templateId in index()["flawless"]:
        steps = costs["etching"]
        if len(etched) == 2:
            steps = [steps[0], steps[-1]]
        gem = sum(_at(cost, n) for cost, n in zip(steps, etched))
    return sum((
        sum(_at(costs["skill"], skill.level) for skill in char.userSkills.values()),
        _at(costs["weapon"], weapon.level) + _at(costs["weapon_break"], weapon.breakthroughLevel + 1),
        gem, _at(costs["level"], char.level), costs["break"].get(talent.latestBreakNode, 0),
        sum(lines.values()),
    ))


def train(char: Operator) -> Training:
    data, weapon, limits = char.charData, char.weapon, index()["limits"]
    levels = [char.userSkills[s.id].level for s in data.skills if s.id in char.userSkills]
    count = max(1, len(data.skills))
    usual, top = limits["mastery_from"] - 1, limits["skill"]
    talents = len(data.abilityTalents) + len(data.combatTalents)
    lit = len(char.talent.attrNodes) + sum(
        int(suffix) for node in char.talent.latestPassiveSkillNodes
        if (suffix := node.rsplit("_", 1)[-1]).isdecimal())
    terms = {t.id: t.cost for t in weapon.gem.terms} if weapon.gem else {}
    etched = [terms.get(s.gemTermId, 0) for s in weapon.skills]
    maximum = limits["etching"]
    if len(etched) <= 2:
        maximum = [maximum[0], maximum[-1]]
    parts = (
        min(char.level / limits["level"], 1.0),
        sum(min(level, usual) for level in levels) / (usual * count),
        sum(min(max(level, usual), top) - usual for level in levels) / ((top - usual) * count),
        lit / talents if talents else 1.0,
        min(weapon.level / index()["weapons"].get(weapon.weaponData.name, limits["level"]), 1.0),
        sum(map(min, etched, maximum)) / sum(maximum),
    )
    grade = (sum(parts) / len(parts), _refined(char, limits["refine"]), char.level)
    return Training(char, min(parts[:4]) >= 1, grade, _spent(char, etched))
