import asyncio
import sqlite3
from unittest.mock import AsyncMock

import pytest

from skland.api import SklandAPI
from skland.binding import roles_from_apps
from skland.card_cache import ark_card_cache
from skland.models import Account
from skland.schemas import GarrisonHistory
from skland.schemas.binding import BindingApp, BindingCharacter, Role
from skland.service import ARKNIGHTS, ENDFIELD, SklandService
from skland.store import ROLE_PROFILE_INTERVAL, ROLE_PROFILE_RETRY_INTERVAL, SCHEMA_VERSION, SklandStore
from test_account_migration import record


OWNER = "bot:u"
NOW = 2_000_000_000


def arknights_role(uid, server_id, nickname, *, default=False, deleted=False):
    return BindingCharacter(uid=uid, isOfficial=server_id == "1", isDefault=default,
        channelMasterId=server_id, channelName="官服" if server_id == "1" else "B服",
        nickName=nickname, isDelete=deleted, gameName="明日方舟", gameId=1, roles=[], defaultRole=None)


def arknights_app(*roles):
    return BindingApp(appCode=ARKNIGHTS, appName="明日方舟", bindingList=list(roles))


def endfield_app(first_name, second_name, *, banned=False):
    roles = [Role(serverId="china", roleId=role_id, nickname=nickname, level=1, isDefault=default,
                  isBanned=banned and not default, serverType="1", serverName="China")
             for role_id, nickname, default in (("200", first_name, True), ("201", second_name, False))]
    binding = BindingCharacter(uid="shared-ef", isOfficial=True, isDefault=True, channelMasterId="1",
        channelName="国服", nickName="母账号", isDelete=False, gameName="终末地", gameId=3, roles=roles, defaultRole=None)
    return BindingApp(appCode=ENDFIELD, appName="终末地", bindingList=[binding])


async def bind(store, apps, remote="remote"):
    account = Account(OWNER, None, "cred", "token", remote)
    roles = roles_from_apps(account, apps)
    await store.commit_binding(account, roles, await store.owner_version(OWNER))
    return account, roles


async def mark_due(store, account):
    async with store.connection() as db:
        await db.execute("UPDATE role_profile_refresh SET next_check_at=0 WHERE account_id=?", (account.id,))


async def check_times(store, account):
    async with store.connection() as db:
        row = await (await db.execute("SELECT last_checked_at,next_check_at FROM role_profile_refresh WHERE account_id=?",
            (account.id,))).fetchone()
    return tuple(row)


@pytest.mark.asyncio
async def test_rename_keeps_role_identity_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr("skland.store.time.time", lambda: NOW)
    monkeypatch.setattr("skland.service.time", lambda: NOW)
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    account, (ark, other_server, ef, other_ef) = await bind(store, [
        arknights_app(arknights_role("100", "1", "旧名#1234", default=True), arknights_role("100", "2", "B服博士")),
        endfield_app("管理员", "200"),
    ])
    await bind(store, [arknights_app(arknights_role("100", "1", "另一账号"))], remote="other")
    await store.save_sign_result(ARKNIGHTS, OWNER, ark.nickname, "ok", "today", character_id=ark.id)
    await store.save_gacha_records([record(ark)])
    await store.subscribe_sanity(OWNER, ark.id, "bot:FriendMessage:u")
    await store.merge_garrison_history(OWNER, ark.id, GarrisonHistory.model_validate({
        "records": [{"id": "match-1", "completeState": 1, "gameEndTs": 10}], "total_trophies": 25,
    }))
    await mark_due(store, account)
    fetch = AsyncMock(return_value=[
        arknights_app(arknights_role("100", "1", "新名#5678"), arknights_role("900", "2", "新角色")),
        endfield_app("新管理员", "禁止覆盖", banned=True),
    ])
    monkeypatch.setattr(SklandAPI, "get_binding", fetch)
    invalidate = AsyncMock()
    monkeypatch.setattr(ark_card_cache, "invalidate_owner", invalidate)
    version = await store.owner_version(OWNER)
    service = SklandService(store)
    await service.refresh_role_profiles_if_due(OWNER)

    roles = {role.id: role for role in await store.get_characters(OWNER)}
    assert len(roles) == 5
    assert (roles[ark.id].nickname, roles[ark.id].isdefault) == ("新名#5678", True)
    assert roles[other_server.id].nickname == "B服博士"
    assert roles[ef.id].nickname == "新管理员"
    assert roles[other_ef.id].nickname == "200"
    assert roles[other_ef.id].is_available
    assert "另一账号" in {role.nickname for role in roles.values()}
    sign_result, = await store.get_sign_results(ARKNIGHTS, OWNER, character_id=ark.id)
    assert (sign_result["nickname"], sign_result["result"]) == ("新名#5678", "ok")
    assert (await store.list_sanity_subscriptions(OWNER))[0].character_id == ark.id
    assert len(await store.get_gacha_records(OWNER, ark.uid, ARKNIGHTS, character_id=ark.id)) == 1
    history = await store.merge_garrison_history(OWNER, ark.id, GarrisonHistory())
    assert ([item.id for item in history.records], history.total_trophies) == (["match-1"], 25)
    assert await store.owner_version(OWNER) == version + 1
    last, next_check = await check_times(store, account)
    assert last == NOW and NOW + ROLE_PROFILE_INTERVAL <= next_check <= NOW + ROLE_PROFILE_INTERVAL + 3600

    assert await service.arknights_role_profiles([OWNER, "bot:unknown", OWNER]) == {
        "schema_version": 1, "roles_by_owner": {OWNER: [
            {"uid": "100", "server_id": "1", "nickname": "新名#5678"},
            {"uid": "100", "server_id": "2", "nickname": "B服博士"},
        ], "bot:unknown": []},
    }
    fetch.assert_awaited_once()
    with pytest.raises(ValueError, match="角色标识不唯一"):
        await service.require_character(OWNER, ARKNIGHTS, "100")
    assert (await service.require_character(OWNER, ENDFIELD, "200")).id == ef.id

    await mark_due(store, account)
    await service.refresh_role_profiles_if_due(OWNER)
    assert await store.owner_version(OWNER) == version + 1
    invalidate.assert_awaited_once_with(OWNER)


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [True, False])
async def test_unusable_refresh_preserves_name_and_backs_off(tmp_path, monkeypatch, empty):
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    account, (role,) = await bind(store, [arknights_app(arknights_role("100", "1", "旧名#1234"))])
    checked_at, _ = await check_times(store, account)
    await mark_due(store, account)
    monkeypatch.setattr("skland.service.time", lambda: NOW)
    apps = [arknights_app(arknights_role("100", "1", "\t  "))]
    fetch = AsyncMock(return_value=apps) if empty else AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(SklandAPI, "get_binding", fetch)
    service = SklandService(store)
    version = await store.owner_version(OWNER)
    await service.refresh_role_profiles_if_due(OWNER)
    await service.refresh_role_profiles_if_due(OWNER)
    fetch.assert_awaited_once()

    assert await check_times(store, account) == (checked_at, NOW + ROLE_PROFILE_RETRY_INTERVAL)
    assert await store.owner_version(OWNER) == version
    assert (await service.require_character(OWNER, ARKNIGHTS)).nickname == role.nickname
    fetch.side_effect = None
    fetch.return_value = apps
    assert (await service.sync_characters(OWNER))[0].nickname == role.nickname
    assert fetch.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("unbind", [True, False])
async def test_late_refresh_after_binding_change_is_discarded(tmp_path, monkeypatch, unbind):
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    account, _ = await bind(store, [arknights_app(arknights_role("100", "1", "旧名#1234"))])
    await mark_due(store, account)
    service = SklandService(store)
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(_):
        started.set()
        await release.wait()
        return [arknights_app(arknights_role("100", "1", "过期昵称"))]

    monkeypatch.setattr(SklandAPI, "get_binding", delayed)
    task = service._start_role_profile_refresh(OWNER, [account.id])
    await asyncio.wait_for(started.wait(), 3)
    if unbind:
        await store.delete_account(OWNER, [account.id])
    else:
        updated = roles_from_apps(account, [arknights_app(arknights_role("100", "1", "手动更新"))])
        await store.replace_characters(OWNER, updated, account.id)
    release.set()
    await task
    assert [role.nickname for role in await store.get_characters(OWNER)] == ([] if unbind else ["手动更新"])


@pytest.mark.asyncio
async def test_foreground_timeout_shares_and_preserves_background_refresh(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    account, _ = await bind(store, [arknights_app(arknights_role("100", "1", "旧昵称"))])
    await mark_due(store, account)
    service = SklandService(store)
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(_):
        started.set()
        await release.wait()
        return [arknights_app(arknights_role("100", "1", "新昵称"))]

    fetch = AsyncMock(side_effect=delayed)
    monkeypatch.setattr(SklandAPI, "get_binding", fetch)
    monkeypatch.setattr("skland.service.ROLE_PROFILE_WAIT_TIMEOUT", 0.01)
    background = service._start_role_profile_refresh(OWNER, [account.id])
    await asyncio.wait_for(started.wait(), 3)
    await asyncio.gather(service.refresh_role_profiles_if_due(OWNER), service.refresh_role_profiles_if_due(OWNER))
    assert (await service.require_character(OWNER, ARKNIGHTS)).nickname == "旧昵称"
    assert not background.done()
    release.set()
    await background
    fetch.assert_awaited_once()
    assert (await service.require_character(OWNER, ARKNIGHTS)).nickname == "新昵称"


@pytest.mark.asyncio
async def test_fresh_profile_check_completes_when_request_slots_are_busy(tmp_path):
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    await bind(store, [arknights_app(arknights_role("100", "1", "新昵称"))])
    service = SklandService(store)
    async with service._role_profile_slots, service._role_profile_slots:
        task = service._start_role_profile_refresh(OWNER)
        await asyncio.wait_for(task, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [12, 13])
async def test_upgrade_preserves_trophies_and_profile_schedule(tmp_path, monkeypatch, version):
    store = SklandStore(tmp_path / "db.sqlite3")
    await store.initialize()
    account, (role,) = await bind(store, [arknights_app(arknights_role("100", "1", "博士#1234"))])
    await store.merge_garrison_history(OWNER, role.id, GarrisonHistory(total_trophies=25))
    original_schedule = await check_times(store, account)
    with sqlite3.connect(store.path) as db:
        for column in ("pending_trophies", "fetched_at", "covered_before"):
            db.execute(f"ALTER TABLE garrison_season_trophies DROP COLUMN {column}")
        if version == 12:
            db.execute("DROP TABLE role_profile_refresh")
        db.execute(f"PRAGMA user_version={version}")
    monkeypatch.setattr("skland.store.time.time", lambda: NOW)
    await store.initialize()
    await store.initialize()

    with sqlite3.connect(store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT trophies,covered_before,pending_trophies FROM garrison_season_trophies").fetchall() == [
            (25, None, 0),
        ]
    with sqlite3.connect(store.migration_summary["backup"]) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
    last, next_check = await check_times(store, account)
    if version == 12:
        assert last == 0 and NOW <= next_check <= NOW + 3600
    else:
        assert (last, next_check) == original_schedule
    assert await store.due_role_profile_accounts(next_check - 1, limit=20) == []
    assert await store.due_role_profile_accounts(next_check, limit=20) == [(OWNER, account.id)]
