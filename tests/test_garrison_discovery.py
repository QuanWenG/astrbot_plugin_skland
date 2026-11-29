from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from plugin_harness import Event, make_plugin, run, texts
from skland import qq_message
from skland.api import SklandAPI
from skland.garrison_ranking import GarrisonGroupMember
from skland.models import Account, Character
from skland.schemas.arknights.garrison import GarrisonHistory
from skland.store import SklandStore


@pytest_asyncio.fixture
async def store(tmp_path):
    db = SklandStore(tmp_path / "discovery.sqlite3")
    await db.initialize()
    return db


async def bind(db, owner, uid):
    role = Character(owner, uid, None, "arknights", "1", f"博士-{uid}", is_skland_default=True)
    await db.commit_binding(Account(owner, None, "cred", "token", uid), [role], await db.owner_version(owner))
    return role


def history(cups):
    return GarrisonHistory.model_validate({"records": [{"id": "match", "gameEndTs": 1000,
        "trophyAfter": cups, "completeState": 1}]})


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["qq_official", "qq_official_webhook"])
async def test_one_personal_query_is_visible_in_other_verified_groups_with_different_qq_ids(store, monkeypatch, platform):
    await bind(store, "bot:id-in-A", "player")
    other = await bind(store, "elsewhere:id-in-A", "foreign")
    await store.merge_garrison_history(other.owner_id, other.id, history(300))
    await store.remember_garrison_qq_identity("elsewhere", other.owner_id, "same-qq-user")
    plugin, namespace = make_plugin(store)
    namespace["render_garrison_history"] = AsyncMock(return_value=[b"history"])
    namespace["send_images"] = AsyncMock()
    fetch = AsyncMock(side_effect=[history(90), GarrisonHistory()])
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    event_a = Event(owner="id-in-A", group="A", name=platform)
    event_a.message_obj.raw_message = SimpleNamespace(group_openid="A")
    if platform == "qq_official_webhook":
        event_a.get_extra = lambda key: "same-qq-user" if key == "union_openid" else None
    else:
        event_a.message_obj.raw_message.raw_data = {"author": {"member_openid": "id-in-A", "union_openid": "same-qq-user"}}
    assert await run(plugin, event_a, ["garrison"]) == []

    plugin, namespace = make_plugin(SklandStore(store.path))
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    namespace["send_images"] = AsyncMock()
    monkeypatch.setattr(qq_message, "_make_route", lambda method, path, **params: SimpleNamespace(**params))

    def group_event(group, owner):
        event = Event(owner=owner, group=group, name=platform)
        event.message_obj.raw_message = SimpleNamespace(group_openid=group)
        event.bot = Mock()
        event.bot.api._http = SimpleNamespace(request=AsyncMock())
        return event

    def roster(*members):
        return {"members": list(members), "next_cursor": ""}

    page = roster({"member_openid": "id-in-B", "union_openid": "same-qq-user", "username": "B 群昵称"})
    event_b = group_event("B", "admin")
    event_b.bot.api._http.request.side_effect = [page, roster(), {"code": 11253}]
    assert await run(plugin, event_b, ["garrison", "rank"]) == []
    assert [(row.doctor_name, row.member_name, row.trophies) for row in render.await_args.args[0].rows] == [
        ("博士-player", "B 群昵称", 90)]
    me_b = group_event("B", "id-in-B")
    me_b.bot.api._http.request.return_value = page
    assert await run(plugin, me_b, ["garrison", "rank", "--me"]) == []
    assert render.await_args.args[0].personal and render.await_args.args[0].rows[0].trophies == 90
    event_c = group_event("C", "admin")
    event_c.bot.api._http.request.return_value = roster()
    assert texts(await run(plugin, event_c, ["garrison", "rank"])) == "本群暂无可排名的卫戍战绩。"
    # The user left B. A later roster failure also cannot revive the earlier membership.
    for _ in range(2):
        assert texts(await run(plugin, event_b, ["garrison", "rank"])) == "本群暂无可排名的卫戍战绩。"
    event_b.send.assert_not_awaited()
    assert render.await_count == 2
    assert [call.args[1] for call in fetch.await_args_list] == ["player", "player"]
    assert await store.delete_account("bot:id-in-A")
    assert await store.garrison_qq_aliases("bot", {"id-in-B": "same-qq-user"}) == {}


@pytest.mark.asyncio
async def test_fallback_refreshes_only_this_groups_personal_query_users(store, monkeypatch):
    for owner in ("queried", "other-group", "caller"):
        await bind(store, f"bot:{owner}", owner)
    plugin, namespace = make_plugin(store)
    namespace["garrison_member_names"] = AsyncMock(return_value=None)
    namespace["render_garrison_history"] = AsyncMock(return_value=[b"history"])
    namespace["send_images"] = AsyncMock()
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    fetch = AsyncMock(return_value=history(80))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    for owner, group in (("queried", "G"), ("other-group", "H"), ("caller", "")):
        participant = Event(owner=owner, group=group, name="qq_official")
        assert await run(plugin, participant, ["garrison"]) == []
    fetch.reset_mock()

    admin = Event(owner="caller", group="G", name="qq_official", admin=True)
    assert await run(plugin, admin, ["garrison", "rank"]) == []
    board = render.await_args.args[0]
    assert board.recorded_only and board.pinned_row is None
    assert [row.doctor_name for row in board.rows] == ["博士-queried"]
    assert await run(plugin, admin, ["garrison", "rank"]) == []
    fetch.assert_awaited_once()
    assert await run(plugin, admin, ["garrison", "rank", "--force"]) == []
    assert [call.args[1] for call in fetch.await_args_list] == ["queried", "queried"]
    admin.send.assert_not_awaited()
    assert texts(await run(plugin, admin, ["garrison", "rank", "--me"])) == "你在本群暂未入榜。"
    admin.message_obj.raw_message = SimpleNamespace(group_openid="H")
    assert texts(await run(plugin, admin, ["garrison", "rank"])) == "本群暂无可排名的卫戍战绩。"
    assert fetch.await_count == 2
    assert await store.delete_account("bot:queried")
    rebound = await bind(store, "bot:queried", "replacement")
    await store.merge_garrison_history(rebound.owner_id, rebound.id, history(400))
    assert await store.garrison_group_query_members("bot", "G") == {}
    stale_members = {"queried": "原有昵称"}
    assert await store.claim_garrison_refresh("bot", "G", stale_members, force=True, recorded_only=True) == []
    assert not (await store.garrison_ranking("bot", "G", stale_members, recorded_only=True)).rows


@pytest.mark.asyncio
async def test_full_roster_is_authoritative_even_with_personal_query_entries(store, monkeypatch):
    await bind(store, "bot:current", "current")
    left = await bind(store, "bot:left", "left")
    await store.merge_garrison_history("bot:left", left.id, history(400), group=GarrisonGroupMember("bot", "G", "旧群友"))
    plugin, namespace = make_plugin(store)
    namespace["garrison_member_names"] = AsyncMock(side_effect=[{"current": "现有群友"}, {}])
    namespace["send_images"] = AsyncMock()
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"board")
    fetch = AsyncMock(return_value=history(80))
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    admin = Event(group="G", name="qq_official", admin=True)
    assert await run(plugin, admin, ["garrison", "rank", "--force"]) == []
    board = render.await_args.args[0]
    assert not board.recorded_only and [row.member_name for row in board.rows] == ["现有群友"]
    assert texts(await run(plugin, admin, ["garrison", "rank"])) == "本群暂无可排名的卫戍战绩。"
    assert [call.args[1] for call in fetch.await_args_list] == ["current"]
