# Adapted from Billtranscend/Priestess-QQbot (8dbe332), © 2026 Billtranscend.
# SPDX-License-Identifier: AGPL-3.0-only. See PRIESTESS.md.
"""Small separate card projection so new fields do not change the ordinary role card."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


@lru_cache(maxsize=1)
def index() -> dict:
    return json.loads(Path(__file__).with_name("data.json").read_text("utf-8"))


class Record(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True)

    @model_validator(mode="before")
    @classmethod
    def defaults_for_null(cls, values):
        if isinstance(values, dict):
            return {k: v for k, v in values.items() if v is not None}
        return values


class Player(Record):
    roleId: str
    name: str
    createTime: int
    charNum: int = 0


class Node(Record):
    id: str = ""


class Rarity(Record):
    key: str = ""
    value: str = ""


class CharData(Node):
    name: str = ""
    avatarSqUrl: str = ""
    avatarRtUrl: str = ""
    illustrationUrl: str = ""
    rarity: Rarity = Rarity()
    skills: list[Node] = []
    abilityTalents: list[Node] = []
    combatTalents: list[Node] = []

    @property
    def stars(self) -> int:
        for v in (self.rarity.key.rsplit("_", 1)[-1], self.rarity.value):
            if v.isdecimal():
                return int(v)
        return 0


class Talent(Record):
    attrNodes: list[str] = []
    latestPassiveSkillNodes: list[str] = []
    latestBreakNode: str = ""


class EquipData(Record):
    properties: list[str] = []
    canEnhance: bool = False


class Equipment(Record):
    equipData: EquipData = EquipData()
    enhance: dict[str, int] = {}


class Term(Node):
    cost: int = 0


class GemData(Record):
    templateId: str = ""


class Gem(Record):
    gemData: GemData = GemData()
    terms: list[Term] = []


class WeaponSkill(Record):
    gemTermId: str = ""


class WeaponData(Record):
    name: str = ""


class Skill(Record):
    level: int = 0


class Weapon(Skill):
    weaponData: WeaponData = WeaponData()
    breakthroughLevel: int = 0
    skills: list[WeaponSkill] = []
    gem: Gem | None = None


class Operator(Skill):
    ownTs: int = 0
    charData: CharData
    gender: str = ""
    talent: Talent = Talent()
    weapon: Weapon = Weapon()
    userSkills: dict[str, Skill] = {}
    bodyEquip: Equipment | None = None
    armEquip: Equipment | None = None
    firstAccessory: Equipment | None = None
    secondAccessory: Equipment | None = None

    @field_validator("ownTs", mode="before")
    @classmethod
    def timestamp(cls, value):
        return value or 0


class Chests(Record):
    count: int = 0
    total: int | None = None


class MapLevel(Record):
    trchestCount: Chests = Chests()

    @field_validator("trchestCount", mode="before")
    @classmethod
    def count_or_progress(cls, v):
        return {"count": v} if isinstance(v, (str, int)) else v


class Domain(Record):
    levels: list[MapLevel] = []
    collections: list[MapLevel] = []


class TeamMember(Record):
    charId: str = ""


class BestRecord(Record):
    chars: list[TeamMember] = []
    ts: str = ""
    passTs: str = ""


class Dungeon(Record):
    name: str = ""
    isPass: bool = False
    bestRecord: BestRecord | None = None
    difficultyLevel: str = ""
    level: str = ""
    difficulty: str = ""


class Stage(Record):
    name: str = ""
    normalDungeon: Dungeon | None = None
    hardDungeon: Dungeon | None = None
    dungeons: list[Dungeon] = []

    @property
    def topped(self) -> bool:
        top = self.dungeons[-1] if self.dungeons else self.hardDungeon
        return top is not None and top.isPass


class Monument(Record):
    name: str = ""
    dungeonGroups: list[Stage] = []


class Monuments(Record):
    indieHardGroups: list[Monument] = []


class YearCard(Record):
    base: Player
    chars: list[Operator] = []
    domain: list[Domain] = []
    indieHard: Monuments = Monuments()
