import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from plugin_harness import Event, make_plugin, run, texts
from skland.api import SklandAPI
from skland.commands import match_garrison_command, parse_garrison_rank
from skland.garrison import build_garrison_overview
from skland.garrison_members import garrison_member_names, garrison_sender_name
from skland.garrison_ranking import GarrisonGroupMember, GarrisonRankMetric
from skland.models import Account, Character
from skland.schemas.arknights.garrison import GARRISON_SEASON, GarrisonBoss, GarrisonHistory
from skland.store import DDL, GARRISON_DDL, SCHEMA_VERSION, SUBSCRIPTION_DDL, SklandStore


@pytest_asyncio.fixture
async def store(tmp_path):
    db = SklandStore(tmp_path / "ranking.sqlite3")
    await db.initialize()
    return db


async def bind(store, owner, *names):
    roles = [Character(owner, f"private-uid-{index}", None, "arknights", "1", name,
                       is_skland_default=index == 0) for index, name in enumerate(names)]
    account = Account(owner, None, "private-cred", "private-token", "private-account")
    await store.commit_binding(account, roles, await store.owner_version(owner))
    return roles


def matches(*trophies):
    return GarrisonHistory.model_validate({"records": [
        {"id": str(index), "gameStartTs": 1000 + index * 600, "gameEndTs": 1120 + index * 600,
         "trophyAfter": cups, "completeState": int(index % 2 == 0),
         "modeType": "MULTI", "modeDifficulty": "ABYSS",
         "acBossInfo": [{"isKilled": True, "isHidden": index % 2 == 0}, {"isKilled": False, "isHidden": True}]}
        for index, cups in enumerate(trophies)
    ]})


def strategy_matches(cups, *strategies):
    records = []
    for strategy_id, games, wins in strategies:
        for index in range(games):
            started = 1000 + len(records) * 600
            records.append({
                "id": str(len(records)), "bandId": strategy_id,
                "completeState": int(index < wins), "trophyAfter": cups,
                "gameStartTs": started, "gameEndTs": started + 120,
                "modeType": "MULTI", "modeDifficulty": "ABYSS",
            })
    return GarrisonHistory.model_validate({"records": records})


@pytest.mark.parametrize(("args", "strategy", "scope"), [
    (["策略", "众志合一"], "众志合一", (10, False, False, False)),
    (["--global", "--strategy", "阿米娅"], "阿米娅", (10, False, True, False)),
    (["20", "--strategy=band_amiya"], "band_amiya", (20, False, False, False)),
    (["我", "--force", "策略", "苏苏洛", "胜率"], "苏苏洛", (10, True, False, True)),
])
def test_strategy_rank_arguments(args, strategy, scope):
    query = parse_garrison_rank(args)
    assert query.strategy == strategy and query.metric == GarrisonRankMetric.WIN_RATE
    assert (query.limit, query.personal, query.overall, query.force) == scope


@pytest.mark.parametrize("args", [
    ["策略"], ["--strategy="], ["策略", "阿米娅", "--strategy", "苏苏洛"],
    ["策略", "阿米娅", "--by", "duration"], ["策略", "阿米娅", "奖杯"], ["策略", "阿米娅", "连胜"],
])
def test_strategy_rank_rejects_missing_repeated_or_conflicting_arguments(args):
    with pytest.raises(ValueError):
        parse_garrison_rank(args)


@pytest.mark.parametrize(("message", "expected"), [
    ("/weishuxieyi -r 2", (("garrison",), "-r 2")),
    ("/WEI SHU XIE YI PAI HANG 策略 众志合一", (("garrison", "rank"), "策略 众志合一")),
    ("/weishuxieyipaixing 我", (("garrison", "rank"), "我")),
    ("wei shu xie yi pai ming", (("garrison", "rank"), "")),
    ("/卫数协议排杭 20", (("garrison", "rank"), "20")),
    ("/卫戍xieyi总榜 --strategy band_amiya", (("garrison", "rank", "--global"), "--strategy band_amiya")),
    ("/weishuxieyilianshengpaihang 20", (("garrison", "rank", "--by", "streak"), "20")),
    ("卫戍连胜排行 我", (("garrison", "rank", "--by", "streak"), "我")),
    ("/weishuxieyilianshengzongbang", (("garrison", "rank", "--by", "streak", "--global"), "")),
    ("/卫数协议策略排杭 神秘顾客 我", (("garrison", "rank", "策略"), "神秘顾客 我")),
    ("/weishuxieyicelvezongbang 神秘顾客", (("garrison", "rank", "--global", "策略"), "神秘顾客")),
    ("/weishuxieyipaihangx", None),
    ("试下 卫戍协议", None),
    ("卫汉协议排行", None),
])
def test_match_garrison_command_keeps_valid_argument_boundary(message, expected):
    assert match_garrison_command(message) == expected


@pytest.mark.asyncio
async def test_strategy_rank_uses_exact_strategy_scope_and_best_qualifying_roles(store):
    primary, alternate = await bind(store, "bot:a", "甲大奖杯", "甲策略")
    peer, = await bind(store, "bot:b", "乙博士")
    third, = await bind(store, "bot:c", "丙博士")
    below, = await bind(store, "bot:below", "低于100杯")
    short, = await bind(store, "bot:short", "只有9场")
    outside, = await bind(store, "other:outside", "外群博士")
    fixtures = [
        (primary, strategy_matches(160, ("band_copy", 4, 1), ("band_dance", 4, 3), ("band_amiya", 10, 6), ("", 15, 0))),
        (alternate, strategy_matches(100, ("band_amiya", 10, 9), ("band_copy", 11, 5),
                                     ("band_dance", 11, 10), ("band_shield", 12, 12))),
        (peer, strategy_matches(120, ("band_amiya", 20, 18))),
        (third, strategy_matches(140, ("band_amiya", 10, 7), ("band_other", 15, 15))),
        (below, strategy_matches(100, ("band_amiya", 20, 20), ("band_other", 1, 1))),
        (short, strategy_matches(100, ("band_amiya", 9, 9), ("band_other", 12, 12))),
        (outside, strategy_matches(200, ("band_amiya", 10, 10))),
    ]
    fixtures[4][1].records[-1].trophyAfter = 99
    for role, history in fixtures:
        await store.merge_garrison_history(role.owner_id, role.id, history)
    await store.merge_garrison_history(primary.owner_id, primary.id,
        strategy_matches(1000, ("band_old_season", 30, 30)), season_id="old-season")
    members = {key: key for key in ("a", "b", "c", "below", "short")}
    cups = await store.garrison_ranking("bot", "G", members, personal_owner="bot:a", pin_personal=True)
    assert cups.pinned_row.doctor_name == "甲大奖杯"
    assert [(stat.strategy_id, stat.matches, stat.win_rate) for stat in cups.pinned_row.favorite_strategies] == [
        ("band_amiya", 10, "60%"), ("band_dance", 4, "75%"), ("band_copy", 4, "25%"),
    ]

    ranked = await store.garrison_ranking("bot", "G", members, personal_owner="bot:a", pin_personal=True,
                                          strategy_id="band_amiya")
    assert ranked.strategy_id == "band_amiya" and ranked.metric == GarrisonRankMetric.WIN_RATE
    assert [(row.rank, row.doctor_name, row.strategy_stats.win_rate, row.strategy_stats.matches) for row in ranked.rows] == [
        (1, "甲策略", "90%", 10), (1, "乙博士", "90%", 20), (3, "丙博士", "70%", 10),
    ]
    role = ranked.pinned_row
    assert role.rank == 1 and role.doctor_name == "甲策略" and role.strategy_stats.win_rate == "90%"
    assert role.trophies == 100 and role.win_rate == "81.82%"
    assert [stat.strategy_id for stat in role.favorite_strategies] == ["band_shield", "band_dance", "band_copy"]
    total = await store.garrison_total_ranking("bot:a", strategy_id="band_amiya")
    assert total.pinned_row.rank == 2 and total.rows[0].doctor_name == "外群博士"


@pytest.mark.asyncio
async def test_strategy_sparse_board_uses_ten_games_and_keeps_zero_wins_in_supplemental_rank(store):
    strategy = "band_amiya"
    for sender, games, wins in [
        ("leader", 86, 63), ("no_wins", 40, 0), ("one_win", 100, 1), ("short", 13, 6),
    ]:
        role, = await bind(store, f"bot:{sender}", sender)
        await store.merge_garrison_history(role.owner_id, role.id, strategy_matches(120, (strategy, games, wins)))

    for sender, rank in [("short", 2), ("one_win", 3), ("no_wins", 4)]:
        board = await store.garrison_total_ranking(f"bot:{sender}", strategy_id=strategy)
        assert board.strategy_min_matches == 10
        assert [(row.rank, row.doctor_name) for row in board.rows] == [
            (1, "leader"), (2, "short"), (3, "one_win"),
        ]
        assert board.pinned_row.rank == rank and board.personal_notice is None

    members = {sender: sender for sender in ("no_wins", "one_win", "short")}
    group = await store.garrison_ranking("bot", "G", members, personal_owner="bot:short", pin_personal=True,
                                          strategy_id=strategy)
    assert [row.doctor_name for row in group.rows] == ["short", "one_win"]
    assert group.strategy_min_matches == 10 and group.pinned_row.rank == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("peer_wins", "expected_minimum"), [(30, 17), (32, 21), (40, 40)])
async def test_strategy_minimum_matches_uses_active_win_rates_and_keeps_ten_players(store, peer_wins, expected_minimum):
    strategy = "band_amiya"
    leader, alternate = await bind(store, "bot:leader", "leader", "alternate")
    for role, games, wins in [(leader, 90, 67), (alternate, 80, 18)]:
        await store.merge_garrison_history(role.owner_id, role.id, strategy_matches(120, (strategy, games, wins)))
    histories = [
        ("streak", 10, 10), ("short", 12, 6), ("zero", 500, 0),
        *((f"peer{index}", 40, peer_wins) for index in range(9)),
    ]
    for sender, games, wins in histories:
        role, = await bind(store, f"bot:{sender}", sender)
        await store.merge_garrison_history(role.owner_id, role.id, strategy_matches(120, (strategy, games, wins)))

    total = await store.garrison_total_ranking("bot:streak", strategy_id=strategy)
    assert total.total == len(total.rows) == 10
    assert total.strategy_min_matches == expected_minimum
    assert [row.doctor_name for row in total.rows] == [*(f"peer{index}" for index in range(9)), "leader"]
    assert total.pinned_row.rank == 11

    members = {"leader": "leader", **{sender: sender for sender, _, _ in histories if sender != "peer0"}}
    group = await store.garrison_ranking("bot", "G", members, personal_owner="bot:zero", pin_personal=True,
                                          strategy_id=strategy)
    assert group.total == len(group.rows) == 10
    assert group.strategy_min_matches == 12 and group.rows[-1].doctor_name == "short"
    assert group.pinned_row.rank == 12


@pytest.mark.asyncio
async def test_strategy_all_losses_keep_only_supplemental_ranks(store):
    strategy = "band_amiya"
    for sender, games in [("first", 40), ("second", 100)]:
        role, = await bind(store, f"bot:{sender}", sender)
        await store.merge_garrison_history(role.owner_id, role.id, strategy_matches(120, (strategy, games, 0)))

    for sender in ("first", "second"):
        board = await store.garrison_total_ranking(f"bot:{sender}", strategy_id=strategy)
        assert board.rows == [] and board.pinned_row.rank == 1 and board.personal_notice is None


@pytest.mark.asyncio
async def test_strategy_supplemental_rank_and_short_history_notices(store, monkeypatch):
    strategy = "band_amiya"
    for sender, games, wins in [
        ("veteran", 300, 240), ("lower_rate", 300, 150), ("u", 10, 10),
        ("tied", 11, 11), ("second", 20, 18), ("short", 9, 9),
    ]:
        role, = await bind(store, f"bot:{sender}", sender)
        await store.merge_garrison_history(role.owner_id, role.id, strategy_matches(120, (strategy, games, wins)))

    members = {sender: sender for sender in ("u", "tied", "second", "short")}
    plugin, namespace = make_plugin(store)
    monkeypatch.setattr(store, "claim_garrison_refresh", AsyncMock(return_value=[]))
    namespace["garrison_member_names"] = AsyncMock(return_value=members)
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    namespace["send_images"] = AsyncMock()
    args = ["garrison", "rank", "--strategy", strategy]

    assert await run(plugin, Event(group="G"), args) == []
    group = render.await_args.args[0]
    assert [row.rank for row in group.rows] == [1, 1, 3]
    assert group.strategy_min_matches == 10 and group.pinned_row.rank == 1 and group.personal_notice is None
    assert group.pinned_row.strategy_stats.matches == 10

    assert await run(plugin, Event(group="G"), [*args, "--me"]) == []
    assert render.await_args.args[0].rows == [group.pinned_row]

    for sender, rank in [("tied", 1), ("second", 3)]:
        own = await store.garrison_ranking("bot", "G", members, personal_owner=f"bot:{sender}", strategy_id=strategy)
        assert own.rows[0].rank == rank and own.personal_notice is None

    short = Event(owner="short", group="G")
    assert texts(await run(plugin, short, [*args, "--me"])) == "场次不足，暂未上榜"

    assert await run(plugin, Event(), [*args, "--global"]) == []
    total = render.await_args.args[0]
    assert [(row.rank, row.doctor_name) for row in total.rows] == [
        (1, "u"), (1, "tied"), (3, "second"), (4, "veteran"), (5, "lower_rate"),
    ]
    assert total.pinned_row.rank == 1 and total.personal_notice is None

    ranked_members = {**members, "veteran": "veteran", "lower_rate": "lower_rate"}
    for limit in (1, 2, 30):
        ranked = await store.garrison_ranking("bot", "G", ranked_members, limit=limit, personal_owner="bot:u",
                                              pin_personal=True, strategy_id=strategy)
        assert ranked.total == 5 and len(ranked.rows) == min(limit, 5)
        assert ranked.pinned_row.rank == 1

    assert await run(plugin, Event(owner="short"), [*args, "--global"]) == []
    total = render.await_args.args[0]
    assert total.pinned_row is None and total.personal_notice == "场次不足，暂未上榜"


@pytest.mark.asyncio
async def test_phonetic_entries_route_to_personal_group_fallback_and_total_once(store, monkeypatch):
    first, = await bind(store, "bot:u", "本群玩家")
    other, = await bind(store, "bot:outsider", "外群玩家")
    await store.merge_garrison_history(other.owner_id, other.id, strategy_matches(200, ("band_amiya", 10, 10)))
    fetch = AsyncMock(return_value=strategy_matches(110, ("band_amiya", 10, 8)))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    plugin, namespace = make_plugin(store)
    roster = namespace["garrison_member_names"] = AsyncMock(return_value=None)
    personal_render = namespace["render_garrison_history"] = AsyncMock(return_value=[b"history"])
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    deliver = namespace["send_images"] = AsyncMock()

    event = Event(group="G", name="qq_official", message="/weishuxieyi -r 1")
    assert [item async for item in plugin.dynamic_shortcut(event)] == []
    assert event.stopped
    personal_render.assert_awaited_once()
    assert await store.garrison_group_query_members("bot", "G") == {"u": "用户"}
    assert fetch.await_args.args[1] == first.uid

    native = Event(group="G", name="qq_official", message="卫戍协议排行 策略 众志合一")
    assert [item async for item in plugin.dynamic_shortcut(native)] == []
    render.assert_not_awaited()
    assert [item async for item in plugin.shortcut_garrison_rank(native, "策略 众志合一")] == []
    board = render.await_args.args[0]
    assert board.recorded_only and [row.doctor_name for row in board.rows] == ["本群玩家"]

    mixed = Event(group="G", name="qq_official", message="卫戍协议 paihang 我 策略 阿米娅")
    assert [item async for item in plugin.dynamic_shortcut(mixed)] == []
    assert [item async for item in plugin.shortcut_garrison(mixed, "paihang 我 策略 阿米娅")] == []
    board = render.await_args.args[0]
    assert board.personal and board.rows[0].strategy_stats.win_rate == "80%"
    assert fetch.await_count == 2

    homophone = Event(group="G", name="qq_official", message="/卫数协议排行 强制刷新 策略 阿米娅")
    assert "管理员" in texts([item async for item in plugin.dynamic_shortcut(homophone)])
    assert roster.await_count == 2 and fetch.await_count == 2
    admin = Event(group="G", name="qq_official", admin=True, message=homophone.message)
    assert [item async for item in plugin.dynamic_shortcut(admin)] == []
    assert admin.stopped and fetch.await_count == 3
    assert render.await_args.args[0].strategy_id == "band_amiya"

    pinyin_total = Event(name="qq_official", message="/weishuxieyizongbang --strategy=band_amiya")
    assert [item async for item in plugin.dynamic_shortcut(pinyin_total)] == []
    board = render.await_args.args[0]
    assert board.overall and [row.doctor_name for row in board.rows] == ["外群玩家", "本群玩家"]
    assert board.pinned_row.rank == 2

    normal = Event(group="G", name="qq_official", message="卫数协议排行 策略 众志合一")
    normal.is_at_or_wake_command = False
    assert [item async for item in plugin.dynamic_shortcut(normal)] == []
    assert not normal.stopped
    assert render.await_count == 4 and deliver.await_count == 5
    assert roster.await_count == 3 and fetch.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(("head", "args", "handler", "overall", "strategy_id"), [
    ("卫戍协议策略排行", "神秘顾客 20", "shortcut_garrison_strategy_rank", False, "band_ducklord"),
    ("卫戍协议排行", "20 策略 神秘顾客", "shortcut_garrison_rank", False, "band_ducklord"),
    ("卫戍协议策略总榜", "神秘顾客", "shortcut_garrison_strategy_total", True, "band_ducklord"),
    ("卫戍协议总榜", "策略 神秘顾客", "shortcut_garrison_total", True, "band_ducklord"),
    ("卫戍协议连胜排行", "20", "shortcut_garrison_streak", False, None),
    ("卫戍协议排行", "20 连胜", "shortcut_garrison_rank", False, None),
    ("卫戍协议连胜总榜", "", "shortcut_garrison_streak_total", True, None),
    ("卫戍协议总榜", "连胜", "shortcut_garrison_total", True, None),
])
async def test_specialized_rank_commands_accept_both_keyword_positions(
    store, monkeypatch, head, args, handler, overall, strategy_id,
):
    role, = await bind(store, "bot:u", "博士")
    history = strategy_matches(120, ("band_ducklord", 10, 8))
    await store.merge_garrison_history(role.owner_id, role.id, history)
    plugin, namespace = make_plugin(store)
    namespace["garrison_member_names"] = AsyncMock(return_value={"u": "群内昵称"})
    deliver = namespace["send_images"] = AsyncMock()
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    monkeypatch.setattr(SklandAPI, "garrison_history", AsyncMock(return_value=history))
    event = Event(group=None if overall else "G", message=f"{head} {args}".rstrip())

    assert [result async for result in plugin.dynamic_shortcut(event)] == []
    render.assert_not_awaited()
    assert [result async for result in getattr(plugin, handler)(event, args)] == []
    deliver.assert_awaited_once()
    board = render.await_args.args[0]
    assert board.overall == overall and board.strategy_id == strategy_id
    if strategy_id:
        assert board.metric == GarrisonRankMetric.WIN_RATE
        assert board.rows[0].strategy_stats.win_rate == "80%"
    else:
        assert board.metric == GarrisonRankMetric.WIN_STREAK
        assert (board.rows[0].longest_win_streak, board.rows[0].current_win_streak) == (8, 0)


@pytest.mark.asyncio
async def test_role_choice_ties_unknown_zero_and_overview_parity(store):
    default, chosen, alternative, unknown = await bind(store, "bot:alice", "默认", "同杯甲", "同杯乙", "未知杯")
    other, = await bind(store, "bot:bob", "乙博士")
    zero, = await bind(store, "bot:zero", "零杯博士")
    await bind(store, "bot:empty", "无档案")
    await store.merge_garrison_history("bot:alice", default.id, matches(900, 9))
    history = await store.merge_garrison_history("bot:alice", chosen.id, matches(50, 15, 80))
    await store.merge_garrison_history("bot:alice", alternative.id, matches(80))
    await store.merge_garrison_history("bot:alice", unknown.id, matches(1000, None))
    await store.merge_garrison_history("bot:alice", default.id, matches(9000), season_id="old-season")
    await store.merge_garrison_history("bot:bob", other.id, matches(80))
    zero_match = matches(0)
    zero_match.records[0].gameStartTs = 0
    await store.merge_garrison_history("bot:zero", zero.id, zero_match)
    members = {"alice": "群名片", "bob": "乙", "zero": "", "empty": "没玩过"}
    board = await store.garrison_ranking("bot", "G", members, personal_owner="bot:alice", pin_personal=True)
    assert board.total == 3 and not board.recorded_only and not board.personal
    assert [(row.rank, row.doctor_name) for row in board.rows] == [(1, "同杯甲"), (1, "乙博士"), (3, "零杯博士")]
    row = board.rows[0]
    assert board.pinned_row is row
    overview = build_garrison_overview(history)
    assert row.member_name == "群名片"
    assert (row.trophies, row.win_rate, row.duration, row.boss_kills, row.hidden_boss_kills) == (
        overview["trophies"], overview["completion_rate"], overview["duration"], overview["boss_kills"], overview["hidden_boss_kills"])
    assert (row.trophies, row.win_rate, row.duration, row.boss_kills, row.hidden_boss_kills) == (80, "67%", "6分钟", 3, 2)
    assert (board.rows[-1].trophies, board.rows[-1].duration) == (0, "—")
    await store.set_default("bot:alice", "arknights", alternative.id)
    assert (await store.garrison_ranking("bot", "G", members, limit=1)).rows[0].doctor_name == "同杯乙"
    await store.replace_characters("bot:alice", [default, unknown], default.account_id)
    updated = await store.garrison_ranking("bot", "G", members)
    assert [(row.doctor_name, row.trophies) for row in updated.rows] == [("乙博士", 80), ("默认", 9), ("零杯博士", 0)]


@pytest.mark.asyncio
async def test_shared_archives_stay_scoped_to_platform_and_current_roster_after_restart(store):
    for platform, sender, group_id, cups in [("A", "same", "one", 10), ("B", "same", "one", 99),
                                             ("A", "other", "two", 300), ("A", "private", "", 500)]:
        owner = f"{platform}:{sender}"
        role, = await bind(store, owner, sender)
        group = GarrisonGroupMember(platform, group_id, f"{platform}-{sender}") if group_id else None
        await store.merge_garrison_history(owner, role.id, matches(cups), group=group)
    restarted = SklandStore(store.path)
    members = {"same": "群内昵称"}
    assert not (await restarted.garrison_ranking("A", "one", None)).rows
    board = await restarted.garrison_ranking("A", "one", members, personal_owner="A:same", pin_personal=True)
    assert [(row.trophies, row.member_name) for row in board.rows] == [(10, "群内昵称")]
    assert board.pinned_row is board.rows[0]
    assert (await restarted.garrison_ranking("A", "other-group", members)).rows == board.rows
    for outsider in ("A:other", "B:same"):
        scoped = await restarted.garrison_ranking("A", "one", members, personal_owner=outsider, pin_personal=True)
        assert scoped.rows == board.rows and scoped.pinned_row is None
    assert (await restarted.garrison_ranking("B", "one", {"same": "乙"})).rows[0].trophies == 99
    assert (await restarted.garrison_ranking("A", "two", {"other": "丙"})).rows[0].trophies == 300
    assert not (await restarted.garrison_ranking("B", "two", None)).rows
    assert not (await restarted.garrison_ranking("A", "one", {})).rows
    assert [row.trophies for row in (await restarted.garrison_ranking("A", "one", {"private": "现在在群里"})).rows] == [500]
    assert await restarted.delete_account("A:same")
    assert not (await restarted.garrison_ranking("A", "one", members)).rows
    new_role, = await bind(restarted, "A:same", "重新绑定")
    await restarted.merge_garrison_history("A:same", new_role.id, matches(12))
    assert not (await restarted.garrison_ranking("A", "one", None)).rows


@pytest.mark.asyncio
async def test_rebinding_restores_season_trophies_before_the_match_archive(store):
    owner = "bot:u"
    members = {"u": "群友"}
    role, = await bind(store, owner, "博士")
    before = matches(180, 200, 200)
    before.total_trophies = 1179
    await store.merge_garrison_history(owner, role.id, before)
    row, = (await store.garrison_ranking("bot", "G", members)).rows
    assert (row.trophies, row.duration) == (1179, "6分钟")

    assert await store.delete_account(owner)
    assert not (await store.garrison_ranking("bot", "G", members)).rows
    async with store.connection() as db:
        assert not await (await db.execute("SELECT 1 FROM garrison_season_trophies")).fetchall()
    rebound, = await bind(store, owner, "博士")
    assert rebound.id != role.id
    await store.merge_garrison_history(owner, rebound.id, GarrisonHistory(total_trophies=0))
    assert not (await store.garrison_ranking("bot", "G", members)).rows

    await store.merge_garrison_history(owner, rebound.id, GarrisonHistory(total_trophies=1179))
    row, = (await store.garrison_ranking("bot", "G", members)).rows
    assert (row.trophies, row.duration, row.win_rate) == (1179, "—", "—")
    for metric in (GarrisonRankMetric.DURATION, GarrisonRankMetric.WIN_RATE, GarrisonRankMetric.BOSS_KILLS):
        assert not (await store.garrison_total_ranking(owner, metric)).rows

    restarted = SklandStore(store.path)
    saved = await restarted.merge_garrison_history(owner, rebound.id, matches(200))
    overview = build_garrison_overview(saved)
    assert (overview["trophies"], overview["duration"], overview["total"]) == (1179, "2分钟", 1)
    row, = (await restarted.garrison_total_ranking(owner)).rows
    assert (row.trophies, row.duration) == (1179, "2分钟")
    assert (await restarted.garrison_total_ranking(owner, GarrisonRankMetric.WIN_RATE)).rows[0].trophies == 1179

    await restarted.merge_garrison_history(owner, rebound.id, GarrisonHistory(total_trophies=0))
    assert (await restarted.garrison_total_ranking(owner)).rows[0].trophies == 0


@pytest.mark.asyncio
async def test_personal_rank_beyond_30_only_loads_visible_histories(store):
    members = {f"u{index}": f"群友{index}" for index in range(435)}
    with sqlite3.connect(store.path) as db:
        for index in range(42):
            sender = f"u{index}" if index < 41 else "u434"
            owner = f"bot:{sender}"
            account_id = db.execute("INSERT INTO accounts(owner_id,cred,cred_token) VALUES (?,'','')", (owner,)).lastrowid
            role_id = db.execute("""INSERT INTO characters(account_id,owner_id,uid,role_id,app_code,channel_master_id,nickname)
                VALUES (?,?,'private','private','arknights','1',?)""", (account_id, owner, sender)).lastrowid
            cups = 100 - (28 if index == 29 else index)
            for record in matches(cups, cups).records:
                payload = record.model_dump()
                if index == 35 and record.id == "0":
                    payload["completeState"] = {"invalid": "a non-visible full archive must not be parsed"}
                db.execute("INSERT INTO garrison_records VALUES (?,?,?,?,?,1,1)",
                    (role_id, GARRISON_SEASON, "id:" + record.id, json.dumps(payload), record.gameEndTs))
    top = await store.garrison_ranking("bot", "big", members, limit=29, personal_owner="bot:u29", pin_personal=True)
    assert top.total == 42 and len(top.rows) == 29 and top.rows[-1].rank == 29
    assert top.pinned_row.rank == 29 and top.pinned_row.member_name == "群友29"
    assert top.pinned_row not in top.rows
    board = await store.garrison_ranking("bot", "big", members, limit=30)
    assert [row.rank for row in board.rows[-2:]] == [29, 29]
    me = await store.garrison_ranking("bot", "big", members, personal_owner="bot:u434")
    assert me.personal and me.total == 42 and [row.rank for row in me.rows] == [42]
    assert me.pinned_row is None
    for limit in (10, 30):
        group = await store.garrison_ranking("bot", "big", members, limit=limit, personal_owner="bot:u434", pin_personal=True)
        assert not group.personal and group.rows == board.rows[:limit]
        assert group.pinned_row == me.rows[0]
    assert not (await store.garrison_ranking("bot", "big", members, personal_owner="bot:outsider")).rows


@pytest.mark.asyncio
async def test_v6_backup_preserves_preexisting_archive_without_guessing_groups(tmp_path):
    path = tmp_path / "v6.sqlite3"
    with sqlite3.connect(path) as db:
        for statement in DDL + SUBSCRIPTION_DDL + GARRISON_DDL:
            db.execute(statement)
        db.execute("INSERT INTO accounts VALUES (1,'bot:u',NULL,'cred','token','remote')")
        db.execute("""INSERT INTO characters(id,account_id,owner_id,uid,role_id,app_code,channel_master_id,nickname)
            VALUES (1,1,'bot:u','private','private','arknights','1','博士')""")
        record = matches(57).records[0]
        db.execute("INSERT INTO garrison_records VALUES (1,?,'id:0',?,?,1,1)",
                   (GARRISON_SEASON, record.model_dump_json(), record.gameEndTs))
        db.execute("PRAGMA user_version=6")
    store = SklandStore(path)
    await store.initialize()
    await store.initialize()
    assert (await store.garrison_ranking("bot", "one", {"u": ""})).rows[0].trophies == 57
    assert (await store.garrison_ranking("bot", "one", None)).rows == []
    backup, = tmp_path.glob(f"*.pre-v{SCHEMA_VERSION}-*.bak")
    with sqlite3.connect(backup) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 6
        assert db.execute("SELECT COUNT(*) FROM garrison_records").fetchone()[0] == 1
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize(("args", "expected"), [([], (10, False)), (["30"], (30, False)), (["1"], (1, False)),
    (["我"], (10, True)), (["--me"], (10, True))])
def test_rank_arguments(args, expected):
    query = parse_garrison_rank(args)
    assert (query.limit, query.personal) == expected
    assert not query.overall and not query.force and query.metric == GarrisonRankMetric.TROPHIES


@pytest.mark.parametrize(("args", "metric", "overall"), [
    (["胜率", "20"], GarrisonRankMetric.WIN_RATE, False),
    (["按最长连胜排行", "20"], GarrisonRankMetric.WIN_STREAK, False),
    (["--global", "--by", "streak"], GarrisonRankMetric.WIN_STREAK, True),
    (["--me", "按游戏时长排行"], GarrisonRankMetric.DURATION, False),
    (["--me", "归档时长"], GarrisonRankMetric.DURATION, False),
    (["--force", "BOSS击杀数"], GarrisonRankMetric.BOSS_KILLS, False),
    (["总榜", "隐秘BOSS击杀数"], GarrisonRankMetric.HIDDEN_BOSS_KILLS, True),
    (["--global", "--by=winrate"], GarrisonRankMetric.WIN_RATE, True),
])
def test_rank_metric_and_scope_arguments(args, metric, overall):
    query = parse_garrison_rank(args)
    assert (query.metric, query.overall) == (metric, overall)


@pytest.mark.parametrize("args", [["0"], ["31"], ["-2"], ["10.5"], ["我", "20"], ["-r", "1"], ["@别人"],
    ["胜率", "--by", "boss"], ["胜率", "时长"], ["--by", "未知指标"]])
def test_invalid_rank_arguments(args):
    with pytest.raises(ValueError, match="1–30"):
        parse_garrison_rank(args)


@pytest.mark.parametrize("arg", ["--force", "--me", "20"])
def test_total_is_fixed_top_ten_and_read_only(arg):
    with pytest.raises(ValueError, match="总榜固定显示前 10 名"):
        parse_garrison_rank(["--global", arg])


@pytest.mark.asyncio
async def test_total_command_uses_all_local_roles_and_pins_requester_outside_top_ten(store, monkeypatch):
    for index in range(12):
        owner = f"bot:u{index}" if index < 11 else "another:top"
        role, = await bind(store, owner, f"博士{index}")
        await store.merge_garrison_history(owner, role.id, matches(100 + index))
    alias, = await bind(store, "bot:other-openid", "同一个人的低分角色")
    await store.merge_garrison_history(alias.owner_id, alias.id, matches(98))
    for owner in ("bot:u0", alias.owner_id):
        await store.remember_garrison_qq_identity("bot", owner, "same-qq-user")
    obsolete, = await bind(store, "bot:obsolete", "已不可用")
    await store.merge_garrison_history(obsolete.owner_id, obsolete.id, matches(999))
    await store.replace_characters(obsolete.owner_id, [], obsolete.account_id)
    plugin, namespace = make_plugin(store)
    namespace["garrison_member_names"] = AsyncMock(side_effect=AssertionError("total needs no member list"))
    fetch = AsyncMock(side_effect=AssertionError("total needs no Skland fetch"))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    send = namespace["send_images"] = AsyncMock()

    event = Event(owner="other-openid")
    assert [result async for result in plugin.shortcut_garrison_total(event, "")] == []
    board = render.await_args.args[0]
    assert board.overall and board.total == 12 and len(board.rows) == 10
    assert [row.trophies for row in board.rows] == list(range(111, 101, -1))
    assert all(row.member_name == "" for row in board.rows)
    assert board.pinned_row.rank == 12 and board.pinned_row.doctor_name == "博士0"
    assert board.pinned_row not in board.rows
    assert send.await_args.kwargs["title"] == "卫戍协议总榜"
    assert [result async for result in plugin.skland(Event(owner="unbound", group="G"), "garrison rank --global --by boss")] == []
    assert render.await_args.args[0].metric == GarrisonRankMetric.BOSS_KILLS
    assert render.await_args.args[0].pinned_row is None
    namespace["garrison_member_names"].assert_not_awaited()
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_rank_metrics_use_the_matching_role_and_latest_cup_cutoff(store):
    primary, alternate = await bind(store, "bot:a", "奖杯角色", "胜率角色")
    below, = await bind(store, "bot:b", "99杯")
    hidden, = await bind(store, "bot:c", "隐秘击杀角色")
    unknown, = await bind(store, "bot:d", "杯数与时长未知")
    outside, = await bind(store, "bot:outside", "不在群内")
    primary_history = matches(175, 173)
    alternate_history = matches(130, 120, 100)
    below_history = matches(120, 99)
    hidden_history = matches(110, 115, 120, 125)
    unknown_history = matches(None)
    below_history.records[1].completeState = 1
    below_history.records[1].gameEndTs += 3600
    unknown_history.records[0].gameStartTs = 0
    unknown_history.records[0].acBossInfo.extend(GarrisonBoss(isKilled=True) for _ in range(5))
    # Make the total boss-kill leader different from the hidden boss-kill leader.
    hidden_history.records[1].acBossInfo[0].isHidden = True
    for role, history in ((primary, primary_history), (alternate, alternate_history), (below, below_history),
                          (hidden, hidden_history), (unknown, unknown_history), (outside, matches(900))):
        await store.merge_garrison_history(role.owner_id, role.id, history)

    members = {"a": "甲", "b": "乙", "c": "丙", "d": "丁"}
    wins = await store.garrison_ranking("bot", "G", members, metric=GarrisonRankMetric.WIN_RATE,
                                      personal_owner="bot:b", pin_personal=True)
    assert [(row.doctor_name, row.win_rate, row.trophies) for row in wins.rows] == [
        ("胜率角色", "66.67%", 100), ("隐秘击杀角色", "50%", 125)]
    assert wins.pinned_row is None
    total_wins = await store.garrison_total_ranking("bot:a", GarrisonRankMetric.WIN_RATE)
    assert [row.doctor_name for row in total_wins.rows] == ["不在群内", "胜率角色", "隐秘击杀角色"]
    assert total_wins.pinned_row.rank == 2
    duration = await store.garrison_ranking("bot", "G", members, metric=GarrisonRankMetric.DURATION)
    assert duration.title == "本群游戏时长排行"
    assert [row.doctor_name for row in duration.rows] == ["99杯", "隐秘击杀角色", "胜率角色"]
    boss = await store.garrison_ranking("bot", "G", members, metric=GarrisonRankMetric.BOSS_KILLS)
    assert boss.rows[0].trophies is None and boss.rows[0].boss_kills == 6
    secrets = await store.garrison_ranking("bot", "G", members, metric=GarrisonRankMetric.HIDDEN_BOSS_KILLS)
    assert secrets.rows[0].doctor_name == "隐秘击杀角色" and secrets.rows[0].hidden_boss_kills == 3


@pytest.mark.asyncio
async def test_win_streak_rank_uses_multiplayer_abyss_archive_and_ranks_by_longest(store):
    primary, alternate = await bind(store, "bot:a", "高杯角色", "连胜角色")
    peer, = await bind(store, "bot:b", "同分角色")
    defeated, = await bind(store, "bot:c", "未通关角色")
    cups_only, = await bind(store, "bot:d", "只有杯数")
    other_modes, = await bind(store, "bot:e", "无终极组队战绩")
    outside, = await bind(store, "bot:outside", "外群角色")

    def with_outcomes(cups, *outcomes):
        history = matches(*([cups] * len(outcomes)))
        for index, (record, outcome) in enumerate(zip(history.records, outcomes, strict=True)):
            record.id = f"{index % 2}-{index}"
            if isinstance(outcome, tuple):
                record.completeState, record.modeType, record.modeDifficulty = outcome
            else:
                record.completeState = outcome
        history.records = history.records[::2] + history.records[1::2]
        return history

    solo_loss = (0, "SINGLE", "ABYSS")
    local_win = (1, "LOCAL", "ABYSS")
    hard_win = (1, "MULTI", "HARD")
    hard_loss = (0, "MULTI", "HARD")
    for role, history in [
        (primary, with_outcomes(130, 1, 0, 1)),
        (alternate, with_outcomes(30, 1, solo_loss, 1, 1, 0, hard_win, 1, 2, 1, local_win, hard_loss)),
        (peer, with_outcomes(40, 0, 1, 1, (1, "MULTI", "abyss"))),
        (defeated, with_outcomes(0, 0, 2)),
        (cups_only, GarrisonHistory(total_trophies=200)),
        (other_modes, with_outcomes(900, (1, "SINGLE", "ABYSS"), local_win, hard_win, (1, "MULTI", ""))),
        (outside, with_outcomes(10, 1, 1, 1, 1, 0, hard_win)),
    ]:
        await store.merge_garrison_history(role.owner_id, role.id, history)
    await store.merge_garrison_history(primary.owner_id, primary.id, with_outcomes(900, 1, 1, 1, 1, 1),
                                       season_id="old-season")

    metric = GarrisonRankMetric.WIN_STREAK
    members = {"a": "甲", "b": "乙", "c": "丙", "d": "丁", "e": "戊"}
    board = await store.garrison_ranking("bot", "G", members, limit=2, personal_owner=defeated.owner_id,
                                       pin_personal=True, metric=metric)
    assert board.title == "本群连胜排行" and board.total == 3
    assert [(row.rank, row.doctor_name, row.longest_win_streak, row.current_win_streak) for row in board.rows] == [
        (1, "连胜角色", 3, 1), (1, "同分角色", 3, 3),
    ]
    assert (board.pinned_row.rank, board.pinned_row.longest_win_streak, board.pinned_row.current_win_streak) == (3, 0, 0)

    total = await store.garrison_total_ranking(alternate.owner_id, metric)
    assert total.title == "连胜总榜" and total.total == 4
    assert (total.rows[0].doctor_name, total.rows[0].longest_win_streak) == ("外群角色", 4)
    assert total.rows[0].current_win_streak == 0
    assert (total.pinned_row.rank, total.pinned_row.current_win_streak) == (2, 1)

    correction = GarrisonHistory.model_validate({"records": [{"id": "0-4", "completeState": 1}]})
    await store.merge_garrison_history(alternate.owner_id, alternate.id, correction)
    personal = await store.garrison_ranking("bot", "G", members, personal_owner=alternate.owner_id, metric=metric)
    assert personal.title == "我的群连胜排名"
    assert (personal.rows[0].longest_win_streak, personal.rows[0].current_win_streak) == (5, 1)


@pytest.mark.asyncio
async def test_switching_group_sort_shares_refresh_cooldown(store, monkeypatch):
    await bind(store, "bot:u", "博士")
    plugin, namespace = make_plugin(store)
    namespace["garrison_member_names"] = AsyncMock(return_value={"u": "群内昵称"})
    namespace["send_images"] = AsyncMock()
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    fetch = AsyncMock(return_value=matches(130))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    event = Event(group="G")
    assert await run(plugin, event, ["garrison", "rank"]) == []
    assert await run(plugin, event, ["garrison", "rank", "--me", "--by", "winrate"]) == []
    board = render.await_args.args[0]
    assert board.personal and not board.overall and board.metric == GarrisonRankMetric.WIN_RATE
    assert board.rows[0].win_rate == "100%"
    assert [result async for result in plugin.shortcut_garrison_streak(event, "我")] == []
    board = render.await_args.args[0]
    assert board.personal and board.metric == GarrisonRankMetric.WIN_STREAK
    assert board.rows[0].longest_win_streak == 1
    assert [result async for result in plugin.shortcut_garrison_total(Event(), "连胜")] == []
    board = render.await_args.args[0]
    assert board.overall and board.metric == GarrisonRankMetric.WIN_STREAK
    assert board.pinned_row.longest_win_streak == 1
    fetch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("group", "expected"), [
    ({"group_id": "G", "member_count": 14, "group_name": "只有名称和人数"}, None),
    ({"group_id": "G", "member_count": 2, "members": [{"user_id": "u"}]}, None),
    ({"group_id": "G", "member_count": 8, "members": []}, None),
    ({"group_id": "wrong", "members": [{"user_id": "u"}]}, None),
    ({"group_id": "G", "members": [{"nickname": "无标识"}]}, None),
    ({"group_id": "G", "member_count": 0, "members": []}, {}),
    ({"group_id": "G", "member_count": 1, "members": [SimpleNamespace(user_id="u", nickname="小陈")]}, {"u": "小陈"}),
])
async def test_only_complete_matching_astrbot_rosters_are_used(group, expected):
    event = Event(group="G")
    event.get_group = AsyncMock(return_value=SimpleNamespace(**group))
    assert await garrison_member_names(event) == expected
    event.get_group.assert_awaited_once_with("G")


@pytest.mark.asyncio
async def test_onebot_reads_only_current_group_and_prefers_qq_nickname():
    event = Event(group="135", name="aiocqhttp")
    event.message_obj.self_id = "robot"
    call = AsyncMock(return_value=[
        {"group_id": 135, "user_id": 42, "card": "群名片", "nickname": "全局昵称"},
        {"group_id": 135, "user_id": 43, "card": "备用名片", "nickname": " "},
        {"group_id": 135, "user_id": 44, "nickname": "44"},
    ])
    event.bot = SimpleNamespace(call_action=call)
    assert await garrison_member_names(event) == {"42": "全局昵称", "43": "备用名片", "44": ""}
    call.assert_awaited_once_with("get_group_member_list", group_id=135, self_id="robot")
    call.return_value = [{"group_id": 136, "user_id": 42}]
    assert await garrison_member_names(event) is None
    call.side_effect = TimeoutError()
    assert await garrison_member_names(event) is None


@pytest.mark.parametrize(("nickname", "display_name", "card", "expected"), [
    ("全局昵称", "群内显示名", "群名片", "全局昵称"),
    ("", "群内显示名", "", "群内显示名"),
    ("42", "42", "备用名片", "备用名片"),
    (None, "42", "", ""),
])
def test_observed_group_member_name(nickname, display_name, card, expected):
    event = Event(owner="42", group="135", name="aiocqhttp")
    event.message_obj.raw_message = {"sender": {"nickname": nickname, "card": card}}
    event.get_sender_name = lambda: display_name
    assert garrison_sender_name(event) == expected


@pytest.mark.asyncio
async def test_commands_show_only_verified_sender_without_roster_and_offer_no_explanations(store, monkeypatch):
    await bind(store, "bot:u", "博士")
    plugin, namespace = make_plugin(store)
    event = Event(group="G")
    fetch = AsyncMock(side_effect=[ValueError("取数失败"), matches(15), matches(20)])
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    namespace["render_garrison_history"] = AsyncMock(return_value=[b"history"])
    namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    delivery = namespace["send_images"] = AsyncMock()
    assert "取数失败" in texts(await run(plugin, event, ["garrison"]))
    assert not (await store.garrison_ranking("bot", "G", None)).rows
    assert await run(plugin, Event(), ["garrison"]) == []
    assert not (await store.garrison_ranking("bot", "G", None)).rows
    assert "在群聊中" in texts(await run(plugin, Event(), ["garrison", "rank"]))
    assert await run(plugin, event, ["garrison", "rank"]) == []
    assert namespace["render_garrison_ranking"].await_args.args[0].rows[0].trophies == 15
    assert await run(plugin, event, ["garrison", "-r", "1"]) == []
    delivery.reset_mock()
    assert [result async for result in plugin.shortcut_garrison_rank(event, " 我 ")] == []
    delivery.assert_awaited_once()
    assert delivery.await_args.args[1] == [b"board"]
    board = namespace["render_garrison_ranking"].await_args.args[0]
    assert board.personal and (board.rows[0].trophies, board.rows[0].member_name) == (20, "用户")
    assert [result async for result in plugin.skland(event, "garrison rank 20")] == []
    group_board = namespace["render_garrison_ranking"].await_args.args[0]
    assert not group_board.personal and group_board.pinned_row == board.rows[0]
    outsider = [result async for result in plugin.shortcut_garrison_rank(Event(owner="outsider", group="G"), "")]
    assert texts(outsider) == "本群暂无可排名的卫戍战绩。"
    assert "在本群暂未入榜" in texts(await run(plugin, Event(owner="outsider", group="G"), ["garrison", "rank", "--me"]))
    assert "用法" in texts(await run(plugin, event, ["garrison", "rank", "-r", "1"]))
    assert delivery.await_count == 2 and fetch.await_count == 3
