import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from plugin_harness import Event, make_plugin, run, texts
from skland import store as store_module
from skland.api import SklandAPI, SklandLoginAPI
from skland.exception import RequestException, UnauthorizedException
from skland.garrison_ranking import GarrisonGroupMember
from skland.models import Account, Character
from skland.schemas.arknights.garrison import GarrisonHistory
from skland.service import SklandService
from skland.store import DDL, GARRISON_DDL, GARRISON_RANK_DDL, SCHEMA_VERSION, SUBSCRIPTION_DDL, SklandStore


@pytest_asyncio.fixture
async def store(tmp_path):
    db = SklandStore(tmp_path / "rank.sqlite3")
    await db.initialize()
    return db


async def bind_role(db, owner, uid, game="arknights"):
    account = Account(owner, None, f"secret-{uid}", f"sign-{uid}", f"account-{uid}")
    role = Character(owner, uid, None, game, "1", f"角色-{uid}", is_skland_default=True)
    await db.commit_binding(account, [role], await db.owner_version(owner))
    return role


def match(cups):
    return GarrisonHistory.model_validate({"records": [{"id": "game", "gameStartTs": 1000,
        "gameEndTs": 1120, "trophyAfter": cups, "completeState": 1}]})


async def board(service, members, *, group="G", limit=10, personal=False, requester="bot:a", force=False):
    return await service.group_garrison_ranking("bot", group, members, limit=limit, requester=requester, personal=personal, force=force)


@pytest.mark.asyncio
async def test_all_bound_members_and_all_roles_refresh_without_individual_grants(store, monkeypatch, caplog):
    primary = await bind_role(store, "bot:a", "primary")
    await bind_role(store, "bot:a", "alt")
    await bind_role(store, "bot:a", "endfield", "endfield")
    stale = await bind_role(store, "bot:b", "expired")
    await bind_role(store, "bot:local", "local")
    await bind_role(store, "bot:left", "left")
    await bind_role(store, "second:a", "other-platform")
    await bind_role(store, "bot:else", "other-group")
    await store.merge_garrison_history("bot:b", stale.id, match(190))
    calls = []

    async def fetch(credentials, uid):
        calls.append((uid, credentials.cred, credentials.token))
        if uid == "expired":
            raise RequestException("secret-from-upstream")
        return match({"primary": 100, "alt": 300, "local": 50}[uid])

    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    members = {"a": "群友甲", "b": "群友乙", "local": "新入榜", "unbound": ""}
    service = SklandService(store)
    top = await board(service, members, limit=1)
    assert sorted(calls) == sorted((uid, f"secret-{uid}", f"sign-{uid}") for uid in ("primary", "alt", "expired", "local"))
    assert top.total == 3 and len(top.rows) == 1 and top.pinned_row is top.rows[0]
    assert (top.rows[0].member_name, top.rows[0].doctor_name, top.rows[0].trophies) == ("群友甲", "角色-alt", 300)
    following = await board(service, members, limit=30)
    assert [row.trophies for row in following.rows] == [300, 190, 50]
    assert (await board(service, members, personal=True)).rows == top.rows
    assert len(calls) == 4 and "secret-from-upstream" not in caplog.text
    assert "secret-" not in repr(following)
    assert not (await board(service, None)).rows
    await store.delete_account("bot:a", [primary.account_id])
    assert (await board(service, members, personal=True)).rows[0].doctor_name == "角色-alt"


@pytest.mark.asyncio
async def test_24h_window_is_shared_persistent_and_independent_between_groups(store, monkeypatch):
    await bind_role(store, "bot:a", "a")
    now = 1000000
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: now))
    fetch = AsyncMock(side_effect=[match(10), match(20), match(30)])
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    service, roster = SklandService(store), {"a": "甲", "b": "乙"}
    assert not (await board(service, None)).rows
    assert not (await board(service, {})).rows
    assert not (await board(service, {"b": "未绑定"})).rows
    assert (await board(service, roster)).rows[0].trophies == 10
    assert (await board(service, roster, group="H")).rows[0].trophies == 20
    restarted = SklandService(SklandStore(store.path))
    now += 86399
    result = await board(restarted, roster, requester="bot:b", limit=30)
    assert result.pinned_row is None and result.rows[0].trophies == 20
    assert fetch.await_count == 2
    now += 1
    assert (await board(restarted, roster, personal=True)).rows[0].trophies == 30
    assert fetch.await_count == 3


@pytest.mark.asyncio
async def test_concurrent_queries_wait_for_one_batch_and_use_atomic_claim(store, monkeypatch):
    await bind_role(store, "bot:a", "a")
    started, finish = asyncio.Event(), asyncio.Event()

    async def fetch(credentials, uid):
        started.set()
        await finish.wait()
        return match(90)

    request = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(SklandAPI, "garrison_history", request)
    service, roster = SklandService(store), {"a": "甲"}
    first = asyncio.create_task(board(service, roster))
    await asyncio.wait_for(started.wait(), 2)
    second = asyncio.create_task(board(service, roster, personal=True))
    try:
        assert await SklandStore(store.path).claim_garrison_refresh("bot", "G", roster) == []
        assert not second.done()
    finally:
        finish.set()
    group, me = await asyncio.gather(first, second)
    assert request.await_count == 1 and group.pinned_row == me.rows[0] and me.rows[0].trophies == 90


@pytest.mark.asyncio
async def test_member_removal_during_fetch_discards_result_and_stops_remaining_roles(store, monkeypatch):
    await bind_role(store, "bot:a", "a")
    await bind_role(store, "bot:a", "b")

    async def leave(credentials, uid):
        await store.claim_garrison_refresh("bot", "G", {})
        return match(99)

    fetch = AsyncMock(side_effect=leave)
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    assert not (await board(SklandService(store), {"a": "甲"})).rows
    assert fetch.await_count == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT COUNT(*) FROM garrison_records").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_refresh_recovers_credentials_and_unbind_clears_known_membership(store, monkeypatch):
    role = await bind_role(store, "bot:a", "a")
    fetch = AsyncMock(side_effect=[UnauthorizedException("expired"), match(88)])
    renew = AsyncMock(return_value="renewed")
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    monkeypatch.setattr(SklandLoginAPI, "refresh_token", renew)
    assert (await board(SklandService(store), {"a": "甲"})).rows[0].trophies == 88
    renew.assert_awaited_once_with("secret-a")
    assert [call.args[0].token for call in fetch.await_args_list] == ["sign-a", "renewed"]
    assert (await store.get_account("bot:a", role.account_id)).cred_token == "renewed"
    await store.delete_account("bot:a")
    rebound = await bind_role(store, "bot:a", "new")
    assert await store.garrison_refresh_account("bot", "G", rebound) is None
    assert not (await board(SklandService(store), None)).rows


@pytest.mark.asyncio
async def test_unavailable_roster_neither_displays_nor_refreshes_previously_known_members(store, monkeypatch):
    role = await bind_role(store, "bot:a", "a")
    await bind_role(store, "bot:outsider", "outsider")
    await store.merge_garrison_history("bot:a", role.id, match(7), group=GarrisonGroupMember("bot", "G", "归档昵称"))
    fetch = AsyncMock(return_value=match(75))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    service = SklandService(store)
    assert not (await board(service, None)).rows
    assert not (await board(service, None, group="H")).rows
    fetch.assert_not_awaited()
    assert (await board(service, {"a": "当前群昵称"})).rows[0].trophies == 75
    assert not (await board(service, {})).rows
    assert not (await board(service, None)).rows
    assert fetch.await_count == 1


@pytest.mark.asyncio
async def test_commands_refresh_without_grants_and_reject_invalid_parameters_before_fetching(store, monkeypatch):
    await bind_role(store, "bot:a", "a")
    plugin, namespace = make_plugin(store)
    event = Event(owner="a", group="G")
    fetch = AsyncMock(return_value=match(75))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    namespace["garrison_member_names"] = AsyncMock(return_value={"a": "平台昵称"})
    namespace["send_images"] = AsyncMock()
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"image")
    assert "请在群聊" in texts(await run(plugin, Event(owner="a"), ["garrison", "rank"]))
    for args in (["授权"], ["on"], ["off"], ["-r", "1"], ["31"]):
        assert "用法" in texts(await run(plugin, event, ["garrison", "rank", *args]))
    fetch.assert_not_awaited()
    assert await run(plugin, event, ["garrison", "rank"]) == []
    assert (render.await_args.args[0].rows[0].member_name, render.await_args.args[0].rows[0].trophies) == ("平台昵称", 75)
    assert await run(plugin, event, ["garrison", "rank", "--me"]) == []
    assert render.await_args.args[0].personal and fetch.await_count == 1


@pytest.mark.asyncio
async def test_failed_batch_obeys_cooldown_and_manual_history_can_still_update(store, monkeypatch):
    role = await bind_role(store, "bot:a", "a")
    await store.merge_garrison_history("bot:a", role.id, match(7))
    fetch = AsyncMock(side_effect=[RequestException("temporarily unavailable"), match(99)])
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    service, members = SklandService(store), {"a": "甲"}
    assert (await board(service, members)).rows[0].trophies == 7
    assert (await board(service, members)).rows[0].trophies == 7
    assert fetch.await_count == 1
    await service.garrison_history("bot:a")
    assert (await board(service, members)).rows[0].trophies == 99
    assert fetch.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["shortcut", "--force", "-f", "强制刷新"])
async def test_only_astrbot_admin_can_force_refresh_before_any_member_or_game_requests(store, monkeypatch, route):
    plugin, namespace = make_plugin(store)
    members = namespace["garrison_member_names"] = AsyncMock()
    fetch = AsyncMock()
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    claim = store.claim_garrison_refresh = AsyncMock()
    event = Event(group="G")
    if route == "shortcut":
        result = [item async for item in plugin.shortcut_garrison_refresh(event, "")]
    else:
        result = await run(plugin, event, ["garrison", "rank", route])
    assert "仅 AstrBot 管理员" in texts(result)
    members.assert_not_awaited()
    claim.assert_not_awaited()
    fetch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["shortcut", "--force", "-f", "强制刷新"])
async def test_admin_forces_current_group_refresh_and_restarts_persistent_24h_window(store, monkeypatch, route):
    await bind_role(store, "bot:a", "a")
    await bind_role(store, "bot:outsider", "outsider")
    now = 1000000
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: now))
    fetch = AsyncMock(side_effect=[match(10), match(20), match(30)])
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    plugin, namespace = make_plugin(store)
    namespace["garrison_member_names"] = AsyncMock(return_value={"a": "甲"})
    namespace["send_images"] = AsyncMock()
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"image")
    roster = {"a": "甲"}
    assert (await board(plugin.service, roster)).rows[0].trophies == 10
    now += 600
    # Administrators need not bind their own account to refresh the group's members.
    event = Event(owner="administrator", group="G", admin=True)
    if route == "shortcut":
        result = [item async for item in plugin.shortcut_garrison_refresh(event, "20")]
    elif route == "--force":
        result = [item async for item in plugin.skland(event, "garrison rank 20 --force")]
    else:
        result = await run(plugin, event, ["garrison", "rank", route, "20"])
    assert result == [] and render.await_args.args[0].rows[0].trophies == 20
    assert fetch.await_count == 2
    namespace["send_images"].assert_awaited_once()
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT platform_id,group_id,next_refresh_at FROM garrison_refresh_windows").fetchall() == [
            ("bot", "G", now + 86400)]
    restarted = SklandService(SklandStore(store.path))
    now += 86399
    assert (await board(restarted, roster, personal=True)).rows[0].trophies == 20
    assert fetch.await_count == 2
    now += 1
    assert (await board(restarted, roster)).rows[0].trophies == 30
    assert [call.args[1] for call in fetch.await_args_list] == ["a", "a", "a"]


@pytest.mark.asyncio
async def test_force_refresh_uses_group_lock_so_normal_queries_wait_for_the_latest_batch(store, monkeypatch):
    await bind_role(store, "bot:a", "a")
    started, finish = asyncio.Event(), asyncio.Event()
    service, roster = SklandService(store), {"a": "甲"}
    fetch = AsyncMock(return_value=match(10))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    await board(service, roster)

    async def slow_fetch(credentials, uid):
        started.set()
        await finish.wait()
        return match(90)

    fetch.side_effect = slow_fetch
    forced = asyncio.create_task(board(service, roster, force=True))
    await asyncio.wait_for(started.wait(), 2)
    normal = asyncio.create_task(board(service, roster))
    try:
        assert not normal.done()
    finally:
        finish.set()
    forced_board, normal_board = await asyncio.gather(forced, normal)
    assert forced_board.rows == normal_board.rows and normal_board.rows[0].trophies == 90
    assert fetch.await_count == 2


@pytest.mark.asyncio
async def test_force_uses_verified_scope_and_empty_scope_keeps_cooldown(store, monkeypatch):
    role = await bind_role(store, "bot:a", "a")
    await bind_role(store, "bot:outsider", "outsider")
    await store.merge_garrison_history("bot:a", role.id, match(7), group=GarrisonGroupMember("bot", "G", "已记录"))
    now = 1000000
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: now))
    fetch = AsyncMock(side_effect=[match(10), match(20)])
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    service = SklandService(store)
    assert (await board(service, {"a": "在群"})).rows[0].trophies == 10
    now += 600
    assert not (await board(service, None, force=True)).rows
    assert (await board(service, {"a": "在群"}, force=True)).rows[0].trophies == 20
    assert [call.args[1] for call in fetch.await_args_list] == ["a", "a"]
    deadline = now + 86400
    now += 600
    assert not (await board(service, {}, force=True)).rows
    assert not (await board(service, None, group="H", force=True)).rows
    assert fetch.await_count == 2
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT group_id,next_refresh_at FROM garrison_refresh_windows").fetchall() == [("G", deadline)]


@pytest.mark.asyncio
async def test_failed_force_refresh_keeps_old_history_and_renews_cooldown(store, monkeypatch):
    await bind_role(store, "bot:a", "a")
    now = 1000000
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: now))
    fetch = AsyncMock(side_effect=[match(7), RequestException("temporarily unavailable")])
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    service, members = SklandService(store), {"a": "甲"}
    assert (await board(service, members)).rows[0].trophies == 7
    now += 600
    assert (await board(service, members, force=True)).rows[0].trophies == 7
    assert (await board(service, members)).rows[0].trophies == 7
    assert fetch.await_count == 2
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT next_refresh_at FROM garrison_refresh_windows").fetchone()[0] == now + 86400


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [7, 8, 9, 10, 11])
async def test_upgrade_preserves_members_and_existing_cooldown_without_individual_grants(tmp_path, version):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:
        for statement in DDL + SUBSCRIPTION_DDL + GARRISON_DDL + GARRISON_RANK_DDL:
            db.execute(statement)
        db.execute("INSERT INTO garrison_group_members VALUES ('bot','G','bot:a','原有昵称')")
        if version == 8:
            db.execute("CREATE TABLE garrison_refresh_grants (platform_id,group_id,owner_id)")
        if version >= 8:
            for statement in store_module.GARRISON_REFRESH_DDL:
                db.execute(statement)
            db.execute("INSERT INTO garrison_refresh_windows VALUES ('bot','G','act3autochess',2000000)")
        if version >= 10:
            for statement in store_module.GARRISON_QQ_IDENTITY_DDL:
                db.execute(statement)
        if version == 11:
            db.execute(store_module.GARRISON_GROUP_QUERY_DDL)
            db.execute("INSERT INTO garrison_group_queries VALUES ('bot','G','bot:a','个人查询昵称')")
        db.execute(f"PRAGMA user_version={version}")
    migrated = SklandStore(path)
    await migrated.initialize()
    await migrated.initialize()
    backup, = tmp_path.glob(f"*.pre-v{SCHEMA_VERSION}-*.bak")
    with sqlite3.connect(backup) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT nickname FROM garrison_group_members").fetchone()[0] == "原有昵称"
        query_names = {7: [("原有昵称",)], 8: [("原有昵称",)], 11: [("个人查询昵称",)]}
        assert db.execute("SELECT nickname FROM garrison_group_queries").fetchall() == query_names.get(version, [])
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='garrison_refresh_grants'").fetchall()
        windows = db.execute("SELECT next_refresh_at FROM garrison_refresh_windows").fetchall()
        assert windows == ([(2000000,)] if version >= 8 else [])
        assert not db.execute("SELECT * FROM garrison_qq_identities").fetchall()


@pytest.mark.asyncio
async def test_v10_recovers_personal_entries_from_v8_backup_without_restoring_removed_bindings(store):
    for owner in ("queried", "rebound", "roster-only"):
        await bind_role(store, f"bot:{owner}", owner)
    backup = store.path.with_name(store.path.name + ".pre-v9-20260101000000000000.bak")
    with sqlite3.connect(store.path) as source, sqlite3.connect(backup) as old:
        source.backup(old)
        old.execute("DROP TABLE garrison_season_trophies")
        old.execute("DROP TABLE role_profile_refresh")
        old.execute("DROP TABLE garrison_group_queries")
        old.execute("DROP TABLE garrison_qq_identities")
        old.execute("INSERT INTO garrison_group_members VALUES ('bot','G','bot:queried','旧查询'), ('bot','G','bot:rebound','解绑过')")
        old.execute("PRAGMA user_version=8")
    assert await store.delete_account("bot:rebound")
    await bind_role(store, "bot:rebound", "rebound")
    await store.claim_garrison_refresh("bot", "G", {"roster-only": "在线名单"})
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE garrison_season_trophies")
        db.execute("DROP TABLE role_profile_refresh")
        db.execute("DROP TABLE garrison_group_queries")
        db.execute("PRAGMA user_version=10")

    migrated = SklandStore(store.path)
    await migrated.initialize()
    await migrated.initialize()
    assert await migrated.garrison_group_query_members("bot", "G") == {"queried": "旧查询"}
    assert await migrated.garrison_group_query_members("bot", "H") == {}
    assert await migrated.claim_garrison_refresh("bot", "G", {"roster-only": "在线名单"}) == []
