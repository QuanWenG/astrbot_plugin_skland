import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from plugin_harness import Event, make_plugin, run, texts
from skland.api import SklandAPI, SklandLoginAPI
from skland.exception import UnauthorizedException
from skland.qq_message import PrivateDeliveryError
from skland.sanity import SanityMonitor
from skland.store import SCHEMA_VERSION, SklandStore
from test_account_migration import add_account


pytestmark = pytest.mark.asyncio
NOW = 1_800_000_000
PRIVATE = "bot:FriendMessage:u"


def card(remaining, *, trainee="char_example", skill=1, level=0):
    return {
        "building": {"training": {"trainee": {"charId": trainee, "targetSkill": skill}, "remainSecs": remaining}},
        "charInfoMap": {trainee: {"name": "测试干员"}},
        "chars": [{"charId": trainee, "skills": [{"specializeLevel": level} for _ in range(3)]}],
        "status": {"ap": {"current": 120, "max": 120}},
    }


@pytest_asyncio.fixture
async def app(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "skland.sqlite3")
    await store.initialize()
    account, role = await add_account(store)
    plugin, _ = make_plugin(store)
    sent = AsyncMock()
    clock = [NOW]
    monitor = plugin._sanity_monitor
    monitor.send_private = sent
    monitor.clock = lambda: clock[0]
    fetch = AsyncMock(return_value=card(120))
    monkeypatch.setattr(SklandAPI, "ark_card_raw", fetch)
    await store.subscribe_mastery(role.owner_id, role.id, PRIVATE)
    return SimpleNamespace(store=store, service=plugin.service, account=account, role=role, plugin=plugin,
                           monitor=monitor, fetch=fetch, clock=clock, sent=sent)


async def subscription(app):
    return (await app.store.list_mastery_subscriptions(app.role.owner_id))[0]


async def test_confirmed_completion_once_after_restart_and_next_mastery(app):
    await app.monitor.check_once()
    app.fetch.return_value = card(0)
    await asyncio.gather(app.monitor.check_once(), app.monitor.check_once())
    app.sent.assert_awaited_once()
    destination, message = app.sent.await_args.args
    assert destination == PRIVATE
    assert "测试干员的第2技能专精已完成" in message
    assert (await subscription(app)).notified

    await app.store.subscribe_mastery(app.role.owner_id, app.role.id, PRIVATE)
    restarted = SanityMonitor(SklandStore(app.store.path), app.service, app.sent, clock=lambda: app.clock[0])
    await restarted.check_once()
    app.sent.assert_awaited_once()

    app.fetch.return_value = card(120, level=1)
    await restarted.check_once()
    assert not (await subscription(app)).notified
    app.fetch.return_value = card(0, level=1)
    await restarted.check_once()
    assert app.sent.await_count == 2


@pytest.mark.parametrize("late_snapshot", ["same", "unavailable", "missing_training"])
async def test_saved_estimate_survives_repeated_snapshots_and_restart(app, late_snapshot):
    await app.monitor.check_once()
    app.clock[0] = NOW + 60
    await app.monitor.check_once()
    assert (await subscription(app)).expected_at == NOW + 120
    app.sent.assert_not_awaited()

    app.clock[0] = NOW + 120
    if late_snapshot == "unavailable":
        app.fetch.side_effect = TimeoutError("本轮无法取数")
    elif late_snapshot == "missing_training":
        app.fetch.return_value = {"building": {}}
    restarted = SanityMonitor(SklandStore(app.store.path), app.service, app.sent, clock=lambda: app.clock[0])
    await restarted.check_once()
    app.sent.assert_awaited_once()
    assert "预计到时，请在游戏内确认" in app.sent.await_args.args[1]
    assert (await subscription(app)).notified

    app.fetch.side_effect = None
    app.fetch.return_value = card(0)
    await restarted.check_once()
    app.sent.assert_awaited_once()
    assert (await subscription(app)).remaining_seconds == 0


async def test_positive_countdown_change_adjusts_estimate_and_level_rearms(app):
    await app.monitor.check_once()
    app.clock[0] = NOW + 30
    app.fetch.return_value = card(30)
    await app.monitor.check_once()
    assert (await subscription(app)).expected_at == NOW + 60
    app.clock[0] = NOW + 60
    app.fetch.return_value = card(120)
    await app.monitor.check_once()
    assert (await subscription(app)).expected_at == NOW + 180
    app.sent.assert_not_awaited()

    app.clock[0] = NOW + 180
    await app.monitor.check_once()
    assert (await subscription(app)).notified
    app.clock[0] = NOW + 240
    app.fetch.return_value = card(120, level=1)
    await app.monitor.check_once()
    current = await subscription(app)
    assert current.specialize_level == 1 and current.expected_at == NOW + 360
    assert not current.notified
    app.sent.assert_awaited_once()


async def test_new_training_at_deadline_supersedes_the_old_estimate(app):
    await app.monitor.check_once()
    app.clock[0] = NOW + 120
    app.fetch.return_value = card(120, trainee="char_other", skill=0)
    await app.monitor.check_once()
    app.sent.assert_not_awaited()
    current = await subscription(app)
    assert (current.trainee_id, current.target_skill, current.expected_at) == ("char_other", 0, NOW + 240)


@pytest.mark.parametrize("invalid_remaining", [False, -1, None])
async def test_invalid_countdown_for_active_target_never_confirms_completion(app, invalid_remaining):
    app.fetch.return_value = card(invalid_remaining)
    await app.monitor.check_once()
    assert (await subscription(app)).last_checked == 0
    app.sent.assert_not_awaited()


@pytest.mark.parametrize("training", [None, {"trainee": None, "remainSecs": -1},
                                      {"trainee": {"targetSkill": -1}, "remainSecs": 0}])
async def test_explicit_idle_clears_due_estimate(app, training):
    await app.monitor.check_once()
    app.clock[0] = NOW + 120
    app.fetch.return_value = {"building": {"training": training}}
    await app.monitor.check_once()
    assert (await subscription(app)).expected_at is None
    app.fetch.side_effect = TimeoutError()
    await app.monitor.check_once()
    app.sent.assert_not_awaited()


@pytest.mark.parametrize("bad_field,expected_sanity,expected_mastery", [
    (None, True, True), ("status", False, True), ("building", True, False),
])
async def test_sanity_and_mastery_share_one_fetch_and_parse_independently(app, bad_field, expected_sanity, expected_mastery):
    await app.store.subscribe_sanity(app.role.owner_id, app.role.id, PRIVATE)
    response = card(0)
    if bad_field:
        del response[bad_field]
    app.fetch.return_value = response
    await app.monitor.check_once()

    app.fetch.assert_awaited_once()
    sanity = (await app.store.list_sanity_subscriptions(app.role.owner_id))[0]
    assert bool(sanity.notified) is expected_sanity
    assert bool((await subscription(app)).notified) is expected_mastery
    assert app.sent.await_count == expected_sanity + expected_mastery


async def test_shared_role_fetch_refreshes_authentication(app, monkeypatch):
    await app.store.subscribe_sanity(app.role.owner_id, app.role.id, PRIVATE)
    app.fetch.side_effect = [UnauthorizedException("expired"), card(0)]
    refresh = AsyncMock(return_value="fresh-signature")
    monkeypatch.setattr(SklandLoginAPI, "refresh_token", refresh)
    await app.monitor.check_once()
    refresh.assert_awaited_once_with(app.account.cred)
    assert app.fetch.await_count == 2
    assert (await app.store.get_account(app.role.owner_id, app.account.id)).cred_token == "fresh-signature"
    assert app.sent.await_count == 2


async def test_temporary_delivery_error_retries_after_fresh_completion(app):
    app.fetch.return_value = card(0)
    app.sent.side_effect = PrivateDeliveryError("平台暂时不可用")
    await app.monitor.check_once()
    assert (await subscription(app)).retry_at == NOW + 300
    assert not (await subscription(app)).notified

    app.sent.side_effect = None
    app.clock[0] = NOW + 299
    await app.monitor.check_once()
    app.sent.assert_awaited_once()
    app.clock[0] = NOW + 300
    await app.monitor.check_once()
    assert app.sent.await_count == 2
    assert (await subscription(app)).notified


async def test_blocked_delivery_resumes_after_mastery_private_test(app):
    app.fetch.return_value = card(0)
    app.sent.side_effect = PrivateDeliveryError("请执行 /理智提醒测试", blocked=True)
    await app.monitor.check_once()
    current = await subscription(app)
    assert current.blocked and "/专精提醒测试" in current.last_error
    await app.monitor.check_once()
    app.sent.assert_awaited_once()

    app.sent.side_effect = None
    event = Event()
    event.unified_msg_origin = "bot:FriendMessage:confirmed-target"
    result = texts(await run(app.plugin, event, ["mastery", "test"]))
    assert "已恢复投递" in result
    await app.monitor.check_once()
    assert app.sent.await_count == 3
    assert app.sent.await_args.args[0] == event.unified_msg_origin
    assert (await subscription(app)).notified


@pytest.mark.parametrize("mutation", ["cancel", "resubscribe", "unbind"])
async def test_subscription_or_binding_change_during_fetch_prevents_stale_delivery(app, mutation):
    async def change_during_fetch(*args):
        if mutation == "unbind":
            await app.store.delete_account(app.role.owner_id, [app.account.id])
        else:
            await app.store.unsubscribe_mastery(app.role.owner_id, app.role.id)
            if mutation == "resubscribe":
                await app.store.subscribe_mastery(app.role.owner_id, app.role.id, PRIVATE)
        return card(0)

    app.fetch.side_effect = change_during_fetch
    await app.monitor.check_once()
    app.sent.assert_not_awaited()
    subscriptions = await app.store.list_mastery_subscriptions(app.role.owner_id)
    if mutation == "resubscribe":
        assert len(subscriptions) == 1 and subscriptions[0].last_checked == 0
    else:
        assert not subscriptions


async def test_mastery_commands_scope_roles_and_keep_status_read_only(app):
    _, second = await add_account(app.store, "remote-2", uid="102")
    _, foreign = await add_account(app.store, "other-user", owner="bot:other")
    with pytest.raises(ValueError, match="角色已不可用"):
        await app.store.subscribe_mastery(app.role.owner_id, foreign.id, PRIVATE)
    await app.store.subscribe_mastery(foreign.owner_id, foreign.id, "bot:FriendMessage:other")

    group = Event(group="testing")
    result = texts([item async for item in app.plugin.shortcut_mastery_subscribe(group, "-r 2")])
    assert "已订阅" in result and "/专精提醒测试" in result
    await app.store.set_default(app.role.owner_id, "arknights", second.id)
    before = await app.store.list_mastery_subscriptions(app.role.owner_id)
    assert [sub.character_id for sub in before] == [app.role.id, second.id]

    result = texts(await run(app.plugin, Event(), ["mastery", "status"]))
    assert result.count("测试干员的第2技能专精") == 2
    assert "预计还需 2 分钟" in result and "等待到时" in result
    assert app.fetch.await_count == 2
    assert await app.store.list_mastery_subscriptions(app.role.owner_id) == before
    assert await app.store.private_session(app.role.owner_id) is None
    app.sent.assert_not_awaited()

    result = texts(await run(app.plugin, group, ["mastery", "unsubscribe", "-r", "1"]))
    assert "已取消" in result
    assert (await subscription(app)).character_id == second.id
    result = texts(await run(app.plugin, group, ["mastery", "unsubscribe", "--all"]))
    assert "已取消 1 项" in result
    assert [sub.character_id for sub in await app.store.list_mastery_subscriptions()] == [foreign.id]


async def test_status_marks_previous_snapshot_when_fetch_fails(app):
    await app.monitor.check_once()
    before = await subscription(app)
    app.fetch.side_effect = TimeoutError("private-response")
    result = texts(await run(app.plugin, Event(), ["mastery", "status"]))
    assert "上次记录" in result and "测试干员" in result
    assert "private-response" not in result
    assert await subscription(app) == before
    app.sent.assert_not_awaited()


async def test_v14_database_upgrade_preserves_existing_roles_subscriptions_and_trophies(app):
    await app.store.subscribe_sanity(app.role.owner_id, app.role.id, PRIVATE)
    with sqlite3.connect(app.store.path) as db:
        db.execute("DROP TABLE mastery_subscriptions")
        db.execute("PRAGMA user_version=14")
        db.execute("INSERT INTO garrison_season_trophies(character_id,season_id,trophies,pending_trophies) VALUES (?,?,?,?)",
                   (app.role.id, "season", 120, 5))
    await app.store.initialize()
    await app.store.initialize()

    with sqlite3.connect(app.store.migration_summary["backup"]) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 14
    with sqlite3.connect(app.store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT trophies,pending_trophies FROM garrison_season_trophies").fetchone() == (120, 5)
    assert (await app.store.get_characters(app.role.owner_id))[0].id == app.role.id
    assert (await app.store.list_sanity_subscriptions(app.role.owner_id))[0].private_umo == PRIVATE
    assert not await app.store.list_mastery_subscriptions()
    await app.store.subscribe_mastery(app.role.owner_id, app.role.id, PRIVATE)
    assert (await subscription(app)).character_id == app.role.id
