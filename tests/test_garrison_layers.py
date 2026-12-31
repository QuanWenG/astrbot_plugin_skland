import json
from fractions import Fraction
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from plugin_harness import Event, make_plugin, run, texts
from skland.api import SklandAPI
from skland.commands import match_garrison_command, parse_garrison_rank
from skland.config import config
from skland.garrison_layers import layer_bonds, layer_thresholds, resolve_garrison_bond
from skland.garrison_ranking import GarrisonRankMetric
from skland.schemas.arknights.garrison import GarrisonBond
from skland.store import SklandStore
from test_garrison_ranking import bind, matches


LAYERS = GarrisonRankMetric.LAYERS


@pytest_asyncio.fixture
async def store(tmp_path):
    db = SklandStore(tmp_path / "layers.sqlite3")
    await db.initialize()
    return db


def history(*games):
    result = matches(*([0] * len(games)))
    for record, layers in zip(result.records, games, strict=True):
        record.completeState = 0
        record.bondInfo = [GarrisonBond(bondId=key, layer=value, activate=1) for key, value in layers.items()]
    return result


def test_thresholds_match_bundled_season_and_admin_schema():
    schema = json.loads(Path("_conf_schema.json").read_text("utf-8"))["garrison_layer_thresholds"]
    assert schema["type"] == "object"
    items = schema["items"]
    assert len(items) == 26
    assert {key: field["default"] for key, field in items.items()} == layer_thresholds()
    for key, bond in layer_bonds().items():
        assert items[key]["type"] == "int" and bond["name"] in items[key]["description"]
        assert resolve_garrison_bond(bond["name"]) == resolve_garrison_bond(key.upper()) == key
    assert layer_thresholds()["investShip"] == 50


@pytest.mark.asyncio
async def test_combined_and_bond_scores_use_distinct_eligible_matches(store, monkeypatch):
    role, = await bind(store, "bot:u", "博士")
    first = {"yanShip": 200, "sargonShip": 180, "preciShip": 80}
    second = {"yanShip": 120, "preciShip": 70}
    data = history(*([first, second] * 10), {"yanShip": 150, "preciShip": 50}, {}, first, first, first)
    data.records[-3].modeDifficulty = "HARD"
    data.records[-2].modeType = "SINGLE"
    data.records[-1].modeType = "LOCAL"
    for record in data.records[:20:2]:
        record.bondInfo.extend([
            GarrisonBond(bondId="yanShip", activate=1, layer=151),
            GarrisonBond(bondId="preciShip", activate=1, layer=71),
            GarrisonBond(bondId="yanShip", activate=0, layer=999),
            GarrisonBond(bondId="oldShip", activate=1, layer=999),
            GarrisonBond(bondId="raidShip", activate=1),
        ])
    await store.merge_garrison_history(role.owner_id, role.id, data)
    await store.merge_garrison_history(role.owner_id, role.id, data)
    await store.merge_garrison_history(role.owner_id, role.id, history(*([first] * 11)), season_id="old")

    async def ranked(key=None):
        board = await store.garrison_total_ranking("bot:u", LAYERS, bond_id=key)
        assert board.layer_min_matches == 10 and board.bond_id == key
        assert board.total == 1 and board.pinned_row == board.rows[0]
        return board.rows[0]

    for key, expected, count in [(None, 265, 20), ("yanShip", 200, 10), ("sargonShip", 180, 10), ("preciShip", 75, 20)]:
        row = await ranked(key)
        assert row.layer_stats.average == expected and row.layer_stats.matches == count
        assert {c.bond_id: c.average for c in row.favorite_cores} == {"yanShip": 200, "sargonShip": 180}
        assert not row.favorite_strategies

    # No refresh or re-import is needed. The threshold for one core cannot change another.
    monkeypatch.setattr(config, "garrison_layer_thresholds", {"yanShip": 200, "preciShip": 70})
    row = await ranked()
    assert (row.layer_stats.matches, row.layer_stats.average) == (10, 260)
    assert [c.bond_id for c in row.favorite_cores] == ["sargonShip"]
    assert (await ranked("preciShip")).layer_stats.average == 80
    empty = await store.garrison_total_ranking("bot:u", LAYERS, bond_id="yanShip")
    assert not empty.rows and not empty.pinned_row and empty.personal_notice == "场次不足，暂未上榜"


@pytest.mark.asyncio
async def test_core_filter_ranks_by_core_alone_even_when_small_bonds_reverse_order(store):
    for owner, name, layers in [
        ("bot:a", "甲", {"yanShip": 200, "preciShip": 120, "raidShip": 80}),
        ("bot:b", "乙", {"yanShip": 250, "preciShip": 60}),
    ]:
        role, = await bind(store, owner, name)
        await store.merge_garrison_history(owner, role.id, history(*([layers] * 10), {"yanShip": 150, "preciShip": 500}))

    members = {"a": "甲", "b": "乙"}
    combined = await store.garrison_ranking("bot", "G", members, metric=LAYERS)
    assert [row.doctor_name for row in combined.rows] == ["甲", "乙"]
    assert [row.favorite_cores[0].average for row in combined.rows] == [200, 250]
    group = await store.garrison_ranking("bot", "G", members, metric=LAYERS, bond_id="yanShip")
    overall = await store.garrison_total_ranking("bot:a", LAYERS, bond_id="yanShip")
    for board in (group, overall):
        assert [(row.doctor_name, row.layer_stats.matches, row.layer_stats.total) for row in board.rows] == [
            ("乙", 10, 2500), ("甲", 10, 2000)]
    assert overall.pinned_row == overall.rows[1]


@pytest.mark.asyncio
async def test_layer_archives_skip_incomplete_bonds_and_keep_sibling_layers(store, monkeypatch):
    role, = await bind(store, "bot:u", "旧归档")
    data = history(*([{"yanShip": 150, "raidShip": 50}] * 10))
    await store.merge_garrison_history(role.owner_id, role.id, data)
    empty = await store.garrison_total_ranking("bot:u", LAYERS)
    assert not empty.rows and not empty.pinned_row

    async with store.connection() as db:
        await db.execute("""UPDATE garrison_records SET payload=json_insert(payload,'$.bondInfo[#]',
            json_object('bondId','preciShip','activate',1,'layer',NULL))""")
    monkeypatch.setattr(config, "garrison_layer_thresholds", {"yanShip": 149, "raidShip": "bad"})
    board = await store.garrison_total_ranking("bot:u", LAYERS)
    assert board.rows[0].layer_stats.average == 150
    assert board.rows[0].layer_stats.matches == 10


@pytest.mark.asyncio
async def test_favorites_use_frequency_then_recency_and_only_their_own_layers(store):
    role, = await bind(store, "bot:a", "常用")
    small, = await bind(store, "bot:b", "只有小盟约")
    games = [{"yanShip": 210, "raidShip": 60, "preciShip": 70}] * 5
    games += [{"egirShip": 400}, {"ursusShip": 180}, {"sargonShip": 220}, {"ursusShip": 220}, {"sargonShip": 240}]
    await store.merge_garrison_history(role.owner_id, role.id, history(*games))
    await store.merge_garrison_history(small.owner_id, small.id, history(*([{"investShip": 55}] * 10)))
    board = await store.garrison_total_ranking("bot:a", LAYERS)
    first, last = board.rows
    assert [(c.bond_id, c.matches, c.average) for c in first.favorite_cores] == [
        ("yanShip", 5, 210), ("sargonShip", 2, 230), ("ursusShip", 2, 200)]
    assert not last.favorite_cores and last.layer_stats.average == 55
    assert not (await store.garrison_total_ranking("bot:a", LAYERS, bond_id="yanShip")).rows


@pytest.mark.asyncio
async def test_high_combined_score_does_not_inflate_favorite_core_averages(store):
    role, = await bind(store, "bot:a", "博士")
    game = {"yanShip": 950, "sargonShip": 180, "preciShip": 80}
    await store.merge_garrison_history(role.owner_id, role.id, history(*([game] * 10)))
    overall = await store.garrison_total_ranking(role.owner_id, LAYERS)
    own = await store.garrison_ranking("bot", "G", {"a": "群友"}, personal_owner=role.owner_id, metric=LAYERS)
    for row in (overall.rows[0], overall.pinned_row, own.rows[0]):
        assert row.layer_stats.average == 1210
        assert {c.bond_id: c.average for c in row.favorite_cores} == {"yanShip": 950, "sargonShip": 180}


@pytest.mark.asyncio
async def test_layer_cutoff_is_per_scope_per_bond_and_counts_each_owner_once(store):
    main, alt = await bind(store, "bot:lead", "常用角色", "高分小号")
    await store.merge_garrison_history(main.owner_id, main.id, history(*([{"yanShip": 200}] * 60)))
    await store.merge_garrison_history(alt.owner_id, alt.id, history(*([{"yanShip": 520}] * 11)))
    members = {"lead": "榜主"}
    for idx in range(9):
        peer, = await bind(store, f"bot:p{idx}", f"队友{idx}")
        members[f"p{idx}"] = f"群友{idx}"
        games = [{"yanShip": 250}] * 10 + [{"preciShip": 250}] * 31
        await store.merge_garrison_history(peer.owner_id, peer.id, history(*games))
    short, = await bind(store, "bot:short", "接续")
    await store.merge_garrison_history(short.owner_id, short.id, history(*([{"yanShip": 600}] * 20)))

    total = await store.garrison_total_ranking(short.owner_id, LAYERS)
    assert total.layer_min_matches == 21 and total.total == 10
    assert [r.rank for r in total.rows] == [1] * 9 + [10]
    assert total.rows[-1].doctor_name == "常用角色"
    assert total.pinned_row.rank == 11 and total.pinned_row.layer_stats.average == 600
    filtered = await store.garrison_total_ranking(short.owner_id, LAYERS, bond_id="yanShip")
    assert filtered.layer_min_matches == 10 and filtered.total == 11
    assert filtered.rows[0].doctor_name == "接续" and filtered.rows[1].doctor_name == "高分小号"
    members.pop("p0")
    group = await store.garrison_ranking("bot", "G", members, metric=LAYERS)
    assert group.layer_min_matches == 10 and group.total == 9
    assert group.rows[0].member_name == "榜主" and group.rows[0].doctor_name == "高分小号"
    own = await store.garrison_ranking("bot", "G", {**members, "p0": "群友0", "short": "接续"},
                                       personal_owner="bot:short", metric=LAYERS)
    assert own.personal and own.rows[0].rank == 11


@pytest.mark.asyncio
async def test_layer_ranking_compares_unrounded_averages(store):
    for sender, count in [("a", 20), ("b", 19)]:
        role, = await bind(store, "bot:" + sender, sender)
        await store.merge_garrison_history(role.owner_id, role.id,
            history(*([{"yanShip": 200}] * (count - 1)), {"yanShip": 201}))
    board = await store.garrison_total_ranking("bot:a", LAYERS)
    assert [(r.rank, r.doctor_name, r.layer_stats.formatted) for r in board.rows] == [
        (1, "b", "200.05"), (2, "a", "200.05")]
    assert board.rows[0].layer_stats.average == Fraction(3801, 19)


@pytest.mark.parametrize("args", [
    ["层数", "不存在"], ["--by", "layers", "炎", "精准"], ["层数", "炎", "31"],
    ["--bond", "炎", "连胜"], ["--bond", "炎", "策略", "阿米娅"], ["层数", "策略", "阿米娅"],
    ["层数", "--global", "我"], ["层数", "--global", "20"], ["层数", "我", "20"], ["--bond="],
])
def test_invalid_layer_queries(args):
    with pytest.raises(ValueError):
        parse_garrison_rank(args)


@pytest.mark.asyncio
async def test_layer_commands_before_refresh_and_delivery(store, monkeypatch):
    await bind(store, "bot:u", "博士")
    data = history(*([{"yanShip": 200, "preciShip": 60}] * 10))
    plugin, ns = make_plugin(store)
    render = ns["render_garrison_ranking"] = AsyncMock(return_value=b"image")
    deliver = ns["send_images"] = AsyncMock()
    roster = ns["garrison_member_names"] = AsyncMock(return_value={"u": "群内昵称"})
    fetch = AsyncMock(return_value=data)
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    event = Event(group="G", message="卫戍协议层数排行 炎 我")
    assert "未找到该盟约" in texts(await run(plugin, event, ["garrison", "rank", "层数", "未知"]))
    roster.assert_not_awaited()
    assert [result async for result in plugin.dynamic_shortcut(event)] == []
    render.assert_not_awaited()
    assert [result async for result in plugin.shortcut_garrison_layer_rank(event, "炎 我")] == []
    board = render.await_args.args[0]
    assert board.personal and board.metric == LAYERS and board.bond_id == "yanShip"
    assert board.rows[0].layer_stats.average == 200
    assert [result async for result in plugin.shortcut_garrison_layer_rank(event, "20")] == []
    assert render.await_args.args[0].bond_id is None
    assert render.await_args.args[0].rows[0].layer_stats.average == 260
    assert [result async for result in plugin.shortcut_garrison_layer_total(Event(), "精准")] == []
    board = render.await_args.args[0]
    assert board.overall and board.pinned_row.layer_stats.average == 60 and board.bond_id == "preciShip"
    assert deliver.await_count == 3
    fetch.assert_awaited_once()
    assert match_garrison_command("/weishuxieyicengshuzongbang 精准") == (
        ("garrison", "rank", "--by", "layers", "--global"), "精准")
    assert parse_garrison_rank(["20", "层数", "炎"]).bond_id == "yanShip"
    assert parse_garrison_rank(["--global", "--by=layers", "--bond=preciShip"]).bond_id == "preciShip"
