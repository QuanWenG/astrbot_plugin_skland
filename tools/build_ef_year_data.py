# Adapted from Billtranscend/Priestess-QQbot (8dbe332), © 2026 Billtranscend.
# SPDX-License-Identifier: AGPL-3.0-only. See PRIESTESS.md.
"""Build the frozen 2026 report index from a local AKEData TableCfg directory."""
import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from functools import cache
from pathlib import Path

from ef_year_costs import build_costs, MASTERY

TARGET = Path(__file__).resolve().parents[1] / "skland/ef_year/data.json"
CN = timezone(timedelta(hours=8))
ATTRS = {
    39: ("力量", "equip_attr_str"), 40: ("敏捷", "equip_attr_agi"),
    41: ("智识", "equip_attr_wisd"), 42: ("意志", "equip_attr_will"),
}


def build(root: Path, version: str) -> dict:
    @cache
    def load(name):
        return json.loads((root / f"{name}.json").read_text("utf-8"))

    def text(label):
        return load("I18nTextTable_CN").get(str(label["id"])) or label.get("text", "")

    def attributes(key, char):
        own = {char["mainAttrType"], char["subAttrType"]}
        nodes = load("CharGrowthTable")[key]["talentNodeMap"].values()
        effects = load("PotentialTalentEffectTable")
        for node in nodes:
            if node["nodeType"] != 4:
                continue
            effect = effects.get(node["passiveSkillNodeInfo"]["talentEffectId"])
            if effect:
                for line in re.split(r"[。；]|<br>", text(effect["desc"])):
                    if "攻击力" in line:
                        own.update(i for i, (name, _) in ATTRS.items() if name in line)
        return [ATTRS[i][1] for i in sorted(own)]

    operators = {}
    for key, char in load("CharacterTable").items():
        if key == "chr_9000_endmin":
            continue
        operators[key] = dict(name=text(char["name"]), stars=char["rarity"], useful=attributes(key, char))
    steps = [s for row in load("CharGrowthTable").values() for s in row["skillLevelUp"]]
    limits = dict(
        level=load("CharacterConst")["maxLevel"],
        skill=max(s["level"] for s in steps),
        mastery_from=min(s["level"] for s in steps if any(
            item["count"] and item["id"].startswith(MASTERY) for item in s["itemBundle"])),
        etching=[max(s["termCost"] for s in row["list"]) for _, row in sorted(load("GemEnhanceTable").items())],
        refine=max(len(mod["enhancedAttrValues"] or ()) for row in load("EquipTable").values()
                   for mod in row["displayAttrModifiers"] or ()),
    )
    items = load("ItemTable")
    kind = items["item_gem_rarity_5"]["type"]
    minimum = load("GemConst")["enhanceCostGemRarity"]
    gems = sorted(key for key, row in items.items() if row["type"] == kind and row["rarity"] >= minimum)
    weapons = {text(items[key]["name"]): row["maxLv"] for key, row in load("WeaponBasicTable").items()
               if key in items and row["maxLv"] != limits["level"]}
    windows = {}
    for key in load("GachaCharPoolTable"):
        ranges = load("TimeRangeTable").get("time_" + key, {}).get("timeRangeList") or []
        if ranges and ranges[0]["openTime"] and ranges[0]["closeTime"]:
            windows[key] = [int(datetime.strptime(ranges[0][k], "%Y/%m/%d %H:%M:%S").replace(tzinfo=CN).timestamp())
                            for k in ("openTime", "closeTime")]
    costs = build_costs(load)
    if costs["unpriced"]:
        raise ValueError(costs["unpriced"])
    return dict(version=version, limits=limits, operators=operators, weapons=weapons,
                flawless=gems, costs=costs, windows=windows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    result = build(args.directory, args.version)
    TARGET.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
