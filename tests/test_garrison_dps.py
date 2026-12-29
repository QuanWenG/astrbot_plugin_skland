from dataclasses import replace
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from plugin_harness import Event, make_plugin, run, texts

from skland import cards
from skland.garrison import build_garrison_pages
from skland.garrison_dps import (
    bond_counts,
    build_garrison_dps,
    choose_rules,
    deployment,
    make_fighter,
    mode_candidates,
    select_target,
)
from skland.garrison_dps_engine import (
    Battle,
    Damage,
    Equipment,
    Fighter,
    Skill,
    Target,
    packet_damage,
)
from skland.garrison_support import SupportEffect
from skland.models import Account, Character
from skland.renderer import renderer
from skland.schemas.arknights.garrison import GarrisonHistory, GarrisonRecord
from skland.store import SklandStore, _merge_garrison_record


def match(**values):
    body = {
        "completeState": 1, "modeType": "MULTI", "modeDifficulty": "ABYSS", "versionId": "V3_1_1",
        "chessSquad": [{"charId": "char_4054_malist", "chessId": "chess_char_3_25_b",
                        "skillId": "skchr_malist_2", "moduleId": "",
                        "chessInfo": {"charName": "至简"}, "equips": []}],
        "bondInfo": [],
    }
    return GarrisonRecord.model_validate(body | values)


@pytest.mark.parametrize(("index", "expected"), [(299_999, 299_999), (300_000, 300_000), (300_001, 0)])
def test_boss_limit_uses_final_damage_per_segment(index, expected):
    assert packet_damage("true", index, 0, 0) == expected
    assert packet_damage("physical", 100, 300, 0) == 5
    assert packet_damage("arts", 400_000, 0, 30) == 280_000
    assert packet_damage("arts", 300_000, 0, 10, 1.2) == 0


def test_single_timeline_clips_overkill_and_stops_all_operators():
    fighters = [Fighter(i, 60, 1, "physical") for i in range(3)]
    result = Battle(fighters, Target("模拟 Boss", 100, 0, 0), {}, {}, {}, 180).run()
    assert result.killed and result.seconds == 1
    assert result.damage == {0: 60, 1: 40, 2: 0}
    assert result.dps_series == {0: (60,), 1: (40,), 2: (0,)}


def test_empty_bond_ids_restore_presets_and_keep_extra_memberships():
    rules, _ = choose_rules(match())
    unit = {"chessId": "chess_char_4_18_b", "charId": "char_4027_heyak",
            "chessInfo": {"bondIds": []}, "equips": [{"equipId": "chess_item_4_10_e_b"}]}
    copy = unit | {"equips": [*unit["equips"], {"equipId": "chess_item_6_03_e_a"}]}
    custom = {"chessId": "chess_char_5_diy1_a", "charId": "char_1050_chen3", "chessInfo": {"bondIds": []}}
    extra = unit | {"chessInfo": {"bondIds": ["yanShip"]}}
    record = match(chessSquad=[unit, copy, custom, extra])
    board = [deployment(c, rules) for c in record.chessSquad]
    assert board[0].bonds == {"arcaneShip", "preciShip"}
    assert board[1].bonds == board[0].bonds | {"kjeragShip"}
    assert board[2].bonds == {"yanShip"}
    assert board[3].bonds == board[0].bonds | {"yanShip"}
    assert bond_counts(board, {}, rules)["arcaneShip"] == 1


@pytest.mark.parametrize("version", ["V3_1", "V3_1_1"])
def test_diy_bonds_follow_season_factions_but_respect_reported_membership(version):
    record = match(versionId=version, chessSquad=[
        {"chessId": "chess_char_5_diy1_b", "charId": "char_4152_morphs", "chessInfo": {"bondIds": []}},
        {"chessInfo": {"id": "chess_char_6_diy2_a", "charId": "char_1035_wisdel"}},
        {"chessId": "chess_char_6_diy3_a", "charId": "char_4116_blkkgt"},
        {"chessId": "chess_char_5_diy4_b", "charId": "char_4152_morphs",
         "chessInfo": {"bondIds": ["emptyShip"]}},
        {"chessId": "chess_char_5_diy5_b", "charId": "char_4152_morphs",
         "equips": [{"equipId": "chess_item_6_03_e_a"}, {"equipId": "chess_item_3_14_e_b"}]},
        {"chessId": "chess_char_5_diy6_b", "charId": "char_4177_brigid"},
    ])
    rules, _ = choose_rules(record)
    board = [deployment(c, rules) for c in record.chessSquad]
    assert board[0].bonds == {"victoriaShip"}
    assert board[1].bonds == {"emptyShip"}
    assert board[2].bonds == {"kjeragShip", "kazimierzShip", "lethaniaShip"}
    assert board[3].bonds == {"emptyShip"}
    assert board[4].bonds == {"victoriaShip", "iberiaShip"}
    assert board[5].bonds == {"victoriaShip"} and not board[5].template["traits"]
    assert bond_counts(board, {}, rules)["victoriaShip"] == 2
    without_victoria = {key: data for key, data in rules["bonds"].items() if key != "victoriaShip"}
    assert deployment(record.chessSquad[0], rules | {"bonds": without_victoria}).bonds == {"emptyShip"}


def test_morpheus_unlocks_six_victoria_and_triggers_blade_on_dance_ticks():
    roster = [
        ("3_15_b", "4177_brigid", 1, ["3_09_e_b", "5_07_e_b"]),
        ("4_14_b", "1034_jesca2", 3, ["3_08_e_b", "2_03_e_b"]),
        ("5_17_a", "202_demkni", 3, ["5_07_e_b", "4_05_e_a"]),
        ("5_diy1_b", "4152_morphs", 3, ["3_14_e_b", "6_11_e_a"]),
        ("6_12_a", "4134_cetsyr", 2, ["4_05_e_b", "3_09_e_b"]),
        ("5_16_a", "4010_etlchi", 3, ["6_03_e_a", "3_08_e_b"]),
        ("5_17_a", "202_demkni", 3, ["3_08_e_b", "6_03_e_a"]),
        ("6_15_a", "4230_mcnist", 3, ["2_03_e_b", "3_09_e_a"]),
    ]
    layers = {"victoriaShip": 691, "steadShip": 529, "skillfulShip": 99,
              "soloShip": 0, "suntShip": 0, "maniShip": 0, "emptyShip": 0}
    record = match(
        chessSquad=[{"chessId": "chess_char_" + key, "charId": "char_" + char,
                     "skillId": f"skchr_{char.split('_', 1)[1]}_{skill}", "chessInfo": {"bondIds": []},
                     "equips": [{"equipId": "chess_item_" + item} for item in gear]}
                    for key, char, skill, gear in roster],
        bondInfo=[{"bondId": key, "activate": 1, "layer": value} for key, value in layers.items()],
        acBossInfo=[{"bossId": "boss_10", "isHidden": True}],
    )
    record.chessSquad[3].moduleId = "uniequip_002_morphs"
    rules, _ = choose_rules(record)
    board = [deployment(c, rules) for c in record.chessSquad]
    counts = bond_counts(board, layers, rules)
    assert counts["victoriaShip"] == 6 and counts["emptyShip"] == 2
    _, fighter = make_fighter(3, board[3], board, layers, counts, rules)
    assert fighter.gear.attack == pytest.approx(1)  # five distinct special hammer effects
    assert fighter.gear.extra_damage == [Damage("arts", 0.25)] * 2
    assert fighter.carlton_dance.token_hp == 1697
    report = build_garrison_dps(record)
    assert report.killed and report.rows[0].slot == 3
    assert sum(row.damage for row in report.rows) == pytest.approx(14_079_000)
    record.chessSquad[3].chessInfo.bondIds = ["victoriaShip"]
    assert build_garrison_dps(record) == report
    record.chessSquad[3].chessInfo.bondIds = ["emptyShip"]
    assert build_garrison_dps(record).elapsed > report.elapsed


def test_carlton_damage_threshold_refresh_and_personal_penetration():
    record = match(chessSquad=[{"chessId": "chess_char_5_diy1_b", "charId": "char_4152_morphs",
                                "skillId": "skchr_morphs_3", "moduleId": "uniequip_002_morphs"}])
    rules, _ = choose_rules(record)
    unit = deployment(record.chessSquad[0], rules)
    _, fighter = make_fighter(0, unit, [unit], {}, {}, rules)
    dummy = Target("靶", 1, 0, 0, boss=False)
    # Match the reference's effective attack and unblocked, zero-RES 18 s example.
    boosted = replace(fighter, attack=786.5)
    battle = Battle([boosted], dummy, {}, {}, {}, 18)
    result = battle.run()
    assert result.attacks[0] == 11 and round(result.damage[0]) == 34_803
    assert battle.actors[0].dance_stacks == 15
    weak = Battle([fighter], dummy, {}, {}, {}, 18)
    weak.run()
    assert weak.actors[0].dance_stacks == 0
    # Attacks every 0.2 s keep one 0.1 s periodic effect alive. Both dagger
    # packets apply once per damaging event and cannot recursively proc it.
    fast = replace(boosted, attack=2000, interval=0.2, skill=replace(fighter.skill, initial_sp=37),
                   gear=Equipment(extra_damage=[Damage("arts", 0.25)] * 2))
    battle = Battle([fast, Fighter(1, 100, 2, "arts")], dummy, {}, {}, {}, 1)
    result = battle.run()
    assert result.damage[0] == pytest.approx(2000 * 2.3 * (5 * (2 + 0.5) + 9 * (0.1 + 0.5)))
    assert battle.actors[0].dance_stacks == 9
    battle.target = replace(dummy, resistance=50)
    assert battle.effective_armor(battle.actors[0], {})[1] == pytest.approx(50 - 9 * 0.8)
    assert battle.effective_armor(battle.actors[1], {})[1] == 50


def test_skill_and_trait_scaling_follow_the_combined_bond_layers():
    units = [{"chessId": "chess_char_" + key, "charId": char, "chessInfo": {"bondIds": []}, "equips": []}
             for key, char in [("5_13_b", "char_4037_demetr"), ("6_08_a", "char_4133_logos"),
                               ("4_18_b", "char_4027_heyak"), ("1_17_b", "char_219_meteo")]]
    record = match(chessSquad=units)
    rules, _ = choose_rules(record)
    board = [deployment(c, rules) for c in record.chessSquad]
    layers = {"siracusaShip": 188, "arcaneShip": 462, "visiShip": 291, "preciShip": 748,
              "swiftShip": 10, "skillfulShip": 10}
    fighters = [make_fighter(i, u, board, layers, {}, rules)[1] for i, u in enumerate(board)]
    battle = Battle(fighters, Target("靶", 1, 0, 0, boss=False), layers, {}, {}, 5)
    bellone, logos, ho, meteorite = battle.actors
    assert battle.attack_value(bellone) == pytest.approx(bellone.spec.attack * (1 + 94 * 0.02))
    assert battle.attack_period(logos, False) == 10  # 100 + (462 + 291) // 3
    assert logos.spec.crit == (0, 1) and logos.spec.attack_extras == (Damage("arts", 0.6, 0.4),)
    for _ in range(3):
        battle.skill_start(ho, 0)
        battle.skill_start(meteorite, 0)
    assert battle.layers == layers | {"arcaneShip": 478, "preciShip": 764, "swiftShip": 14, "skillfulShip": 14}


def test_high_layer_hidden_boss_uses_shared_kill_time_and_clipped_final_sample():
    # Reproduce a history response with empty per-unit bonds, two copies of
    # Amiya and Warfarin, and an unpromoted Logos carrying two upgraded scopes.
    units = [
        ("4_18_b", "4027_heyak", "skchr_heyak_1", "uniequip_003_heyak", ["2_10_e_a"]),
        ("5_26_b", "002_amiya", "skchr_amiya3_2", None, []),
        ("6_08_a", "4133_logos", "skchr_logos_3", None, ["3_02_e_b"] * 2),
        ("5_26_a", "002_amiya", "skchr_amiya3_2", None, []),
        ("2_14_b", "1027_greyy2", "skcom_quickattack[3]", None, ["4_10_e_a", "2_04_e_a"]),
        ("5_20_a", "4179_monstr", "skchr_monstr_3", None, []),
        ("4_26_b", "171_bldsk", "skchr_bldsk_1", None, []),
        ("4_26_a", "171_bldsk", "skchr_bldsk_1", None, ["3_07_e_a"]),
    ]
    layers = {"preciShip": 748, "arcaneShip": 462, "visiShip": 291, "skillfulShip": 134, "suntShip": 0}
    record = match(
        chessSquad=[{"chessId": "chess_char_" + key, "charId": "char_" + char, "skillId": skill,
                     "moduleId": module, "chessInfo": {"bondIds": [], "skillLevel": 0, "equipLevel": 0},
                     "equips": [{"equipId": "chess_item_" + item} for item in gear]}
                    for key, char, skill, module, gear in units],
        bondInfo=[{"bondId": key, "activate": 1, "layer": value} for key, value in layers.items()],
        acBossInfo=[{"bossId": "boss_9", "isHidden": True, "isKilled": True}],
    )
    report = build_garrison_dps(record)
    assert report.killed and 0 < report.elapsed < report.target.window == 215
    assert sum(row.damage for row in report.rows) == pytest.approx(8_073_000)
    assert sum(row.dps for row in report.rows) * report.elapsed == pytest.approx(report.target.health)
    for row in report.rows:
        assert sum(rate * min(5, report.elapsed - 5 * i) for i, rate in enumerate(row.dps_series)) == pytest.approx(row.damage)
    by_slot = {row.slot: row for row in report.rows}
    assert by_slot[5].dps > 0 and by_slot[6].dps == by_slot[7].dps == 0
    assert by_slot[1].damage != by_slot[3].damage
    assert by_slot[2].damage > 1_000_000
    assert cards._garrison_dps_chart(report)["x_ticks"][-1][1] == f"{report.elapsed:g} s"
    record.bondInfo = []
    weak = build_garrison_dps(record)
    assert not weak.killed and weak.elapsed == 215
    assert sum(row.damage for row in weak.rows) < weak.target.health


def test_snow_hunter_cannot_cast_every_frame_after_a_full_sp_refund():
    record = match(chessSquad=[{"chessId": "chess_char_2_05_b", "charId": "char_4211_snhunt",
                                "skillId": "skchr_snhunt_2", "equips": []}])
    rules, _ = choose_rules(record)
    unit = deployment(record.chessSquad[0], rules)
    _, fighter = make_fighter(0, unit, [unit], {}, {}, rules)
    assert fighter.skill.hits == 2 and fighter.skill.scale == 1.8
    battle = Battle([fighter], Target("靶", 1, 0, 0, boss=False), {"swiftShip": 239}, {},
                    {"swiftShip": {"base_prob": 1, "power_sp": 15}}, 20)
    result = battle.run()
    assert 2 <= battle.actors[0].casts <= 13
    assert result.damage[0] > 0


def test_zero_layer_assistance_and_equipment_in_a_kjerag_squad():
    # Both Mon3tr and Pramanix have the assistance bond. Its damage bonus
    # applies at zero layers, and the badge counts every active bond.
    roster = [
        ("4_18_b", "4027_heyak", "skchr_heyak_1", ["6_03_e_a", "4_10_e_b"]),
        ("1_09_b", "328_cammou", "skchr_cammou_2", ["4_10_e_b", "6_03_e_a"]),
        ("2_05_b", "4211_snhunt", "skchr_snhunt_2", ["5_08_e_a", "6_03_e_a"]),
        ("5_07_b", "1046_sbell2", "skchr_sbell2_3", []),
        ("3_09_b", "174_slbell", "skchr_slbell_2", []),
        ("5_25_b", "4244_tocka", "skchr_tocka_2", ["4_10_e_b"] * 2),
        ("5_20_b", "4179_monstr", "skchr_monstr_3", ["4_10_e_b", "6_03_e_a"]),
        ("4_26_b", "171_bldsk", "skchr_bldsk_1", []),
    ]
    layers = {"kjeragShip": 331, "swiftShip": 239, "preciShip": 98, "arcaneShip": 94,
              "skillfulShip": 47, "emptyShip": 0, "suntShip": 0}
    record = match(
        chessSquad=[{"chessId": "chess_char_" + key, "charId": "char_" + char, "skillId": skill,
                     "chessInfo": {"bondIds": []}, "equips": [{"equipId": "chess_item_" + item} for item in gear]}
                    for key, char, skill, gear in roster],
        bondInfo=[{"bondId": key, "activate": 1, "layer": value} for key, value in layers.items()],
        acBossInfo=[{"bossId": "boss_15", "isHidden": True}],
    )
    record.chessSquad[0].moduleId = "uniequip_003_heyak"
    rules, _ = choose_rules(record)
    board = [deployment(c, rules) for c in record.chessSquad]
    counts = bond_counts(board, layers, rules)
    assert counts["kjeragShip"] == 6 and counts["emptyShip"] == 2
    _, hunter = make_fighter(2, board[2], board, layers, counts, rules)
    assert hunter.gear.attack == pytest.approx(0.42)
    report = build_garrison_dps(record)
    assert report.killed and sum(row.damage for row in report.rows) == pytest.approx(10_644_750)
    next(bond for bond in record.bondInfo if bond.bondId == "emptyShip").activate = 0
    without = build_garrison_dps(record)
    assert without.elapsed > report.elapsed
    for slot in (4, 6):
        assert next(row.dps for row in report.rows if row.slot == slot) > next(
            row.dps for row in without.rows if row.slot == slot
        )


def test_scope_distance_and_ally_aura_do_not_depend_on_personal_bond():
    record = match(chessSquad=[{"chessId": "chess_char_6_08_a", "charId": "char_4133_logos",
                                "equips": [{"equipId": "chess_item_3_02_e_b"}] * 2}])
    rules, _ = choose_rules(record)
    unit = deployment(record.chessSquad[0], rules)
    _, fighter = make_fighter(0, unit, [unit], {}, {}, rules)
    source = Fighter(1, 10, 1, "physical", bonds=frozenset({"skillfulShip"}))
    battle = Battle([fighter, source], Target("靶", 1, 0, 0, boss=False), {"skillfulShip": 90}, {},
                    {"skillfulShip": {"base_attack_speed": 10, "attack_speed_per_stack": 1}}, 10)
    actor = battle.actors[0]
    assert battle.attack_period(actor, False) == 16
    assert battle.damage_multiplier(actor) == pytest.approx(1.5 ** 2)


def test_dps_samples_use_only_the_observed_duration_of_the_last_window():
    fighter = Fighter(0, 100, 1, "physical")
    result = Battle([fighter], Target("模拟 Boss", 650, 0, 0), {}, {}, {}, 180).run()
    assert result.killed and result.seconds == 7
    assert result.dps_series == {0: (100, 75)}


def test_capped_buff_selects_ranked_eligible_ally_in_addition_to_the_source():
    effect = SupportEffect("capped attack", {"attack": 0.5}, "skill", cap=1, include_self=True,
                           professions=("CASTER",))
    skill = Skill(mode="buff", duration=2, initial_sp=10, sp_cost=10, support=(effect,))
    fighters = [Fighter(0, 100, 1, "arts", skill=skill, profession="CASTER"),
                Fighter(1, 100, 1, "arts", profession="CASTER"),
                Fighter(2, 150, 1, "arts", profession="CASTER"),
                Fighter(3, 200, 1, "physical", profession="SNIPER")]
    target = Target("统一靶", 1000, 0, 0, boss=False)
    preliminary = Battle(fighters, target, {}, {}, {}, 4).run()
    assert preliminary.damage == {0: 500, 1: 400, 2: 600, 3: 800}
    result = Battle(fighters, target, {}, {}, {}, 4, support_priority=(3, 2, 0, 1)).run()
    assert result.damage == {0: 500, 1: 400, 2: 750, 3: 800}


def test_shared_boss_effects_respect_damage_type_and_expiry():
    effects = (SupportEffect("Suzuran", {"fragile": 0.34}, "skill", enemy=True),
               SupportEffect("Saria", {"arts_taken": 0.4}, "skill", enemy=True))
    skill = Skill(mode="buff", duration=2, initial_sp=10, sp_cost=10, stops_attacks=True, support=effects)
    fighters = [Fighter(0, 100, 1, "physical", skill=skill)] + [
        Fighter(slot, 100, 1, kind) for slot, kind in enumerate(("physical", "arts", "true", "element"), 1)
    ]
    target = Target("统一靶", 1000, 0, 0, boss=False)
    result = Battle(fighters, target, {"steadShip": 40}, {"steadShip": 3},
                    {"steadShip": {"damage_scale": 1.4}}, 4).run()
    assert result.damage == pytest.approx({0: 280, 1: 560, 2: 672, 3: 560, 4: 400})
    assert packet_damage("weakness", 100, 1, 50, arts_taken=3) == 99


def test_hit_triggered_defense_reduction_is_shared_until_expiry():
    effect = SupportEffect("flat defense", {"def_flat": 100}, "skill_hit", duration=1, enemy=True)
    skill = Skill(mode="next", initial_sp=1, sp_cost=1, support=(effect,))
    fighters = [Fighter(0, 100, 1, "arts", skill=skill), Fighter(1, 200, 1, "physical"),
                Fighter(2, 200, 1, "physical")]
    result = Battle(fighters, Target("统一靶", 1000, 100, 0, boss=False), {}, {}, {}, 3).run()
    assert result.damage == {0: 300, 1: 400, 2: 400}


@pytest.mark.parametrize(("immune", "damage"), [(True, 250), (False, 297.5)])
def test_cold_and_frozen_use_the_boss_immunity_and_damage_window(immune, damage):
    auras = (SupportEffect("Gnosis", {"fragile": 0.25}, enemy=True, condition="cold"),
             SupportEffect("Gnosis", {"fragile": 0.5}, enemy=True, condition="frozen"))
    fighters = [Fighter(0, 100, 0.75, "arts", support=auras, chill_duration=1), Fighter(1, 100, 1, "arts")]
    target = Target("模拟 Boss", 10_000, 0, 0, freeze_immune=immune)
    assert Battle(fighters, target, {}, {}, {}, 2).run().damage[1] == pytest.approx(damage)


def test_inspire_uses_current_source_attack_without_recursively_adding_inspire():
    first = SupportEffect("first inspire", {"inspire": 0.6})
    second = SupportEffect("second inspire", {"inspire": 0.5})
    fighters = [Fighter(0, 100, 1, "", support=(first,), gear=Equipment(attack=0.5)),
                Fighter(1, 200, 1, "", support=(second,)), Fighter(2, 100, 1, "true", attack_bonus=1)]
    result = Battle(fighters, Target("统一靶", 1000, 0, 0, boss=False), {}, {}, {}, 1).run()
    assert result.damage[2] == 290


def test_report_gives_warfarin_buff_to_one_of_two_equal_operators_in_slot_order():
    caster = match().chessSquad[0].model_dump()
    warfarin = {"charId": "char_171_bldsk", "skillId": "skchr_bldsk_2", "moduleId": "",
                "chessInfo": {"chessLevel": 3, "evolvePhase": 2, "charLevel": 1, "skillLevel": 7}}
    baseline = build_garrison_dps(match(chessSquad=[caster, caster]))
    result = build_garrison_dps(match(chessSquad=[caster, caster, warfarin]))
    assert [row.slot for row in result.rows] == [0, 1, 2]
    assert result.rows[0].dps > baseline.rows[0].dps == result.rows[1].dps
    assert result.rows[0].dps_series != result.rows[1].dps_series == baseline.rows[1].dps_series
    assert "支援范围按默认站位估算" in result.rows[0].estimates
    assert "支援范围按默认站位估算" not in result.rows[1].estimates


def test_crit_validity_is_weighted_before_followup_damage():
    fighter = Fighter(0, 250_000, 1, "physical", crit=(0.5, 1.5),
                      gear=Equipment(extra_damage=[Damage("true", 0.1)]))
    result = Battle([fighter], Target("统一靶", 10, 0, 0, boss=False), {}, {}, {}, 1).run()
    assert result.attacks == {0: 1}
    assert result.damage == {0: 137_500}
    assert result.seconds == 1 and not result.killed


def test_attack_recovery_and_skill_hits_have_separate_counts():
    skill = Skill(mode="next", sp_type="attack", sp_cost=4, scale=1.21, hits=3)
    fighter = Fighter(0, 100, 1, "physical", skill=skill)
    result = Battle([fighter], Target("统一靶", 10, 0, 0, boss=False), {}, {}, {}, 10).run()
    assert result.attacks[0] == 10
    assert result.damage[0] == pytest.approx(8 * 100 + 2 * 3 * 121)


def test_bow_procs_are_independent_and_check_the_limit_before_averaging():
    equipment = Equipment(attack_procs=[(0.3, 1.3), (0.3, 1.3)])
    fighter = Fighter(0, 250_000, 1, "physical", gear=equipment)
    result = Battle([fighter], Target("统一靶", 10, 0, 0, boss=False), {}, {}, {}, 1).run()
    assert result.damage[0] == pytest.approx(250_000 * 0.7 * 0.7)
    assert packet_damage("weakness", 500, 450, 25) == 375


def test_blue_poison_short_window_agrees_with_local_formless_terminal():
    record = match(acBossInfo=[{"bossId": "boss_3"}], chessSquad=[
        {"charId": "char_129_bluep", "chessId": "chess_char_2_02_a", "skillId": "skchr_bluep_1",
         "moduleId": "", "equips": []},
    ])
    rules, _ = choose_rules(record)
    board = [deployment(record.chessSquad[0], rules)]
    _, fighter = make_fighter(0, board[0], board, {}, {}, rules)
    target = select_target(record, rules, mode_candidates(record, rules))
    battle = Battle([fighter], target, {}, {}, {}, 10)
    result = battle.run()
    assert result.attacks[0] == 10 and battle.actors[0].casts == 2
    # v2.0.14, unpromoted tier II, rank 4, potential 1, single-player HP, no equipment.
    assert result.damage[0] == pytest.approx(360.30, rel=0.01)


def test_boss_resolution_uses_hidden_variant_and_original_balance_patch():
    entries = [{"bossId": "boss_1", "isKilled": True}]
    original = build_garrison_dps(match(versionId="V3_1", acBossInfo=entries))
    updated = build_garrison_dps(match(acBossInfo=entries))
    hidden = build_garrison_dps(match(acBossInfo=[*entries, {"bossId": "boss_8", "isHidden": True}]))
    assert (original.target.name, original.target.health) == ("假想敌：胄", 3_940_000)
    assert original.target.portrait_id == "enemy_9013_acstmk"
    assert updated.target.health == 6_501_000
    assert hidden.target.hidden and hidden.target.health == 10_773_000
    assert hidden.target.portrait_id == "enemy_9013_acstmk_2"
    assert updated.target.window == 195 and hidden.target.window == 215
    unflagged = build_garrison_dps(match(acBossInfo=[{"bossId": "boss_2"}, {"bossId": "boss_9"}]))
    assert unflagged.target.hidden and unflagged.target.health == 8_073_000
    assert unflagged.target.window == 215
    assert "联合模拟按单人份 Boss 血量结算" in hidden.assumptions
    assert choose_rules(match(versionId=None, gameStartTs=1_796_166_000))[0]["version"] == "V3_1_1"
    assert choose_rules(match(versionId=None, gameStartTs=1_796_165_999))[0]["version"] == "V3_1"


def test_missing_target_or_exact_solo_difficulty_uses_standard_settings():
    entries = [{"bossId": "boss_1"}]
    ambiguous = build_garrison_dps(match(modeType="SINGLE", acBossInfo=entries))
    precise = build_garrison_dps(match(modeType="SINGLE", mode="AC-SP-20", acBossInfo=entries))
    assert precise.target.boss and precise.target.health > 0
    assert (ambiguous.target.boss, ambiguous.target.defense, ambiguous.target.resistance, ambiguous.elapsed) == (
        False, 1000, 25, 150)
    assert build_garrison_dps(match()).target.fallback == "战绩缺少 Boss"


def test_board_uses_all_equipment_and_keeps_same_character_instances():
    unit = match().chessSquad[0].model_dump()
    items = ["chess_item_1_01_e_a", "chess_item_1_01_e_b", "chess_item_1_05_e_a", "chess_item_3_06_e_a"]
    geared = unit | {"equips": [{"equipId": item} for item in items]}
    unknown = {"charId": "char_unpublished", "chessInfo": {"charName": "未知干员"}}
    report = build_garrison_dps(match(chessSquad=[unit, unknown, geared, unit]))
    assert [row.slot for row in report.rows] == [2, 0, 3, 1]
    assert [item.id for item in report.rows[0].equipment] == items
    assert report.rows[0].dps > report.rows[1].dps > 0
    assert report.rows[1].dps == report.rows[2].dps
    assert report.rows[-1].dps is None


def test_duplicate_instances_cannot_inherit_one_older_loadout():
    old = {"chessId": "same", "charId": "char_4054_malist", "skillId": "s1", "moduleId": "m",
           "equips": [{"equipId": "e"}], "chessInfo": {"skillLevel": 7}}
    incoming = {"chessId": "same", "charId": "char_4054_malist"}
    current = _merge_garrison_record({"chessSquad": [old]}, {"chessSquad": [incoming, incoming]})
    assert current["chessSquad"] == [incoming, incoming]
    current = _merge_garrison_record({"chessSquad": [old]}, {"chessSquad": [incoming]})
    assert current["chessSquad"] == [old]


@pytest.mark.asyncio
async def test_archive_retains_combat_configuration(tmp_path):
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    account = Account("bot:u", None, "cred", "token", "remote")
    role = Character("bot:u", "role", None, "arknights", "1", "测试博士")
    await store.commit_binding(account, [role], await store.owner_version("bot:u"))
    full = match(id="match", modeId="mode_multi_abyss")
    full.chessSquad[0].chessInfo.skillLevel = 7
    full.chessSquad[0].chessInfo.equipLevel = 3
    await store.merge_garrison_history("bot:u", role.id, GarrisonHistory(records=[full]))
    partial = GarrisonRecord.model_validate({"id": "match", "completeState": 1, "chessSquad": [
        {"chessId": "chess_char_3_25_b", "charId": "char_4054_malist", "chessInfo": {"charLevel": 60}},
    ]})
    history = await store.merge_garrison_history("bot:u", role.id, GarrisonHistory(records=[partial]))
    record, = history.records
    unit, = record.chessSquad
    assert record.versionId == "V3_1_1" and record.modeId == "mode_multi_abyss"
    assert (unit.skillId, unit.moduleId, unit.chessInfo.skillLevel, unit.chessInfo.equipLevel) == (
        "skchr_malist_2", "", 7, 3)


def test_current_season_templates_reference_valid_combat_data():
    rules, _ = choose_rules(match())
    for chess_id, template in rules["templates"].items():
        for char_id, data in template["operators"].items():
            resolved = deployment(match(chessSquad=[{"chessId": chess_id, "charId": char_id}]).chessSquad[0], rules)
            assert resolved.choice == data
            assert data["character"] in rules["characters"]
            assert not data["skill"] or data["skill"] in rules["skills"]


@pytest.mark.asyncio
async def test_dps_command_matches_recent_card_order_and_sends_single_qq_image(tmp_path):
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    plugin, namespace = make_plugin(store)
    role = Character("bot:u", "binding", "role", "arknights", "1", "测试博士")
    data = GarrisonHistory(records=[match(id="older", gameEndTs=100), match(id="latest", gameEndTs=200)])
    plugin.service.garrison_history = AsyncMock(return_value=(role, data))
    namespace["render_garrison_dps"] = AsyncMock(return_value=b"image")
    namespace["send_images"] = AsyncMock()
    event = Event(group="group", name="qq_official")
    assert await run(plugin, event, ["garrison", "DPS", "2", "-r", "1"]) == []
    assert build_garrison_pages(data, "测试博士")[0].records[1]["id"] == "older"
    plugin.service.garrison_history.assert_awaited_once()
    assert plugin.service.garrison_history.await_args.args == ("bot:u", 1)
    assert namespace["render_garrison_dps"].await_args.args[1:] == ("测试博士", 2)
    assert namespace["send_images"].await_args.args[1] == [b"image"]
    assert "只有 2 局可选" in texts(await run(plugin, event, ["garrison", "dps", "3"]))
    assert "用法" in texts(await run(plugin, event, ["garrison", "dps", "0"]))


@pytest.mark.asyncio
async def test_dps_card_renders_png_with_boss_portrait_and_garrison_badges(tmp_path, monkeypatch):
    portrait = (cards.RES_DIR / "images/garrison/operator/phase_2.png").as_uri()
    monkeypatch.setattr(cards, "garrison_avatar_url", lambda _: portrait)
    unit = match().chessSquad[0].model_dump()
    fields = {"equips": [{"equipId": "chess_item_1_01_e_a"}] * 4, "skillId": "missing_skill"}
    medic = {"charId": "char_171_bldsk", "skillId": "skchr_bldsk_1", "moduleId": "", "equips": [],
             "chessInfo": {"chessLevel": 2}}
    missing = {"charId": "unknown", "chessInfo": {"charName": "未录入干员"}}
    report = build_garrison_dps(match(
        chessSquad=[unit | fields, *([unit] * 5), medic, medic, missing],
        acBossInfo=[{"bossId": "boss_8", "isHidden": True}],
        bondInfo=[{"bondId": "arcaneShip", "layer": 31, "activate": 1},
                  {"bondId": "steadShip", "layer": 0, "activate": 1}],
    ))
    renderer.configure(tmp_path)
    try:
        await renderer.start()
        create_context = renderer._browser.new_context
        captures = []

        async def capture_context(**options):
            context = await create_context(**options)
            await context.route("https://**/*", lambda route: route.abort())
            close = context.close

            async def inspect():
                page, = context.pages
                captures.append(await page.locator("body").inner_text())
                captures.append(await page.locator(".gear-icons img").count())
                captures.append(await page.evaluate("""() => {
                    const boss = document.querySelector('.boss-avatar');
                    const main = document.querySelector('[data-slot="0"] .operator-portrait');
                    const medic = document.querySelector('[data-slot="6"] .operator-portrait');
                    const tiers = [main, medic].map(tile => tile.querySelector('.level-icon')).filter(Boolean);
                    return {
                        bossImage: boss.naturalWidth > 0 && boss.src.split('/').at(-1),
                        target: ['.target-name', '.hidden-core', '.elapsed'].map(s =>
                            document.querySelector(s).innerText.replace(/\\s+/g, ' ').trim()),
                        leaders: [...document.querySelectorAll('.leader:not([hidden])')].map(panel =>
                            [panel.dataset.rank, panel.querySelector('img').alt]),
                        bonds: [...document.querySelectorAll('.bond')].map(bond => [
                            bond.dataset.bondId, bond.querySelector('.bond-ring').dataset.segments,
                            bond.querySelector('.bond-layer').innerText, bond.querySelector('.bond-icon').naturalWidth > 0,
                        ]),
                        promoted: main.classList.contains('promoted') && getComputedStyle(main).backgroundImage.includes('gradient'),
                        normal: !medic.classList.contains('promoted') && getComputedStyle(medic).backgroundImage === 'none',
                        tiers: tiers.map(icon => icon.naturalWidth > 0 && icon.src.split('/').at(-1)),
                    };
                }"""))
                captures.append(await page.evaluate("""() => {
                    const chart = document.querySelector('.output-chart');
                    const list = document.querySelector('.list');
                    const legend = chart.querySelector('.chart-legend');
                    const lines = [...chart.querySelectorAll('polyline')].reverse();
                    const zeroLines = lines.slice(-2);
                    return {
                        belowList: chart.getBoundingClientRect().top >= list.getBoundingClientRect().bottom,
                        ranks: lines.map(line => line.dataset.rank),
                        distinctColors: new Set(lines.map(line => line.getAttribute('stroke'))).size,
                        matchingMeters: lines.every(line => {
                            const meter = document.querySelector(`.entry[data-rank="${line.dataset.rank}"] .meter`);
                            return meter.style.getPropertyValue('--series-color').trim() === line.getAttribute('stroke');
                        }),
                        legendRanks: [...legend.querySelectorAll('[data-rank]')].map(row => row.dataset.rank),
                        legendFits: legend.scrollWidth <= legend.clientWidth,
                        missing: legend.querySelector('.chart-unavailable').textContent.trim(),
                        coincident: zeroLines[0].getAttribute('points') === zeroLines[1].getAttribute('points'),
                        zeroOffsets: zeroLines.map(line => line.getAttribute('stroke-dashoffset')),
                        end: [...chart.querySelectorAll('.chart-time')].at(-1).textContent,
                    };
                }"""))
                await close()

            monkeypatch.setattr(context, "close", inspect)
            return context

        monkeypatch.setattr(renderer._browser, "new_context", capture_context)
        image = await cards.render_garrison_dps(report, "测试博士", 4)
        with Image.open(BytesIO(image)) as decoded:
            assert decoded.width == 1410 and 1650 <= decoded.height < 2325
        text = " ".join(captures[0].split())
        assert all(label in text for label in ("测试博士 · #4", "数据不足", "5 秒平均 DPS")), text
        assert not any(label in text for label in ("脱敏战绩", "估算", "精锐", "窗口内未击杀", "模拟击杀",
                                                   "固定统计窗", "防御", "法抗", "单人血量")), text
        assert text.count("DPS") == 2
        assert captures[1] == 4
        assert captures[2] == {
            "bossImage": "enemy_9013_acstmk.png", "target": ["假想敌：胄", "隐秘核心", "采样 215 s"],
            "leaders": [[str(rank), row.name] for rank, row in enumerate(report.rows[:3], 1)],
            "bonds": [["arcaneShip", "2", "31", True], ["steadShip", "2", "0", True]],
            "promoted": True, "normal": True, "tiers": ["img_chess_level_3.png", "img_chess_level_2.png"],
        }
        ranks = [str(rank) for rank in range(1, 9)]
        assert captures[3] == {
            "belowList": True, "ranks": ranks, "distinctColors": 8, "matchingMeters": True, "legendRanks": ranks,
            "legendFits": True, "missing": "未录入干员数据不足", "coincident": True,
            "zeroOffsets": ["0", "-7"], "end": "215 s",
        }
    finally:
        await renderer.close()
