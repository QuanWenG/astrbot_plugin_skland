import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from plugin_harness import Event, make_plugin, run
from skland import garrison_members, qq_message
from skland.api import SklandAPI
from skland.garrison_ranking import GarrisonGroupMember
from skland.models import Account, Character
from skland.schemas.arknights.garrison import GarrisonHistory
from skland.store import SklandStore


@pytest.fixture
def make_route(monkeypatch):
    factory = Mock(return_value=object())
    monkeypatch.setattr(qq_message, "_make_route", factory)
    return factory


def qq_event(platform, *pages):
    event = Event(owner="member", platform="instance", group="test-group", name=platform)
    event.message_obj.raw_message = SimpleNamespace(group_openid="test-group")
    event.bot = Mock()
    request = AsyncMock(side_effect=pages)
    event.bot.api._http = SimpleNamespace(request=request)
    return event, request


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["qq_official", "qq_official_webhook"])
async def test_qq_reads_until_terminal_cursor_using_member_openids(platform, make_route):
    members = [{"member_openid": f"id-{index}", "username": f"群友{index}"} for index in range(30)]
    last = {"member_openid": "last", "union_openid": "not-the-owner-key", "username": "最后一位", "bot": False}
    event, request = qq_event(platform, {"members": members, "next_cursor": "p+/="}, {
        "members": [members[0], last, {"member_openid": "bot", "bot": True}, {"member_openid": "unnamed"}],
        "next_cursor": "",
    })
    union_ids = {}
    names = await garrison_members.garrison_member_names(event, union_ids=union_ids)
    assert names == {**{f"id-{index}": f"群友{index}" for index in range(30)}, "last": "最后一位", "unnamed": ""}
    assert union_ids == {"last": "not-the-owner-key"}
    make_route.assert_called_once_with("GET", "/v2/groups/{group_openid}/members", group_openid="test-group")
    assert [item.args for item in request.await_args_list] == [(make_route.return_value,)] * 2
    assert [item.kwargs for item in request.await_args_list] == [{"params": {"cursor": ""}}, {"params": {"cursor": "p+/="}}]


@pytest.mark.asyncio
@pytest.mark.parametrize("last", [
    {"code": 11253}, {"code": 429}, TimeoutError(), {"next_cursor": ""}, {"members": []},
    {"members": [], "next_cursor": None}, {"members": [], "next_cursor": "repeat"},
    {"members": [{"union_openid": "not-member-id"}], "next_cursor": ""},
])
async def test_incomplete_or_denied_qq_list_never_returns_first_page(last, make_route):
    event, request = qq_event("qq_official", {"members": [{"member_openid": "first"}], "next_cursor": "repeat"}, last)
    diagnostics = garrison_members.QqRosterDiagnostics()
    assert await garrison_members.garrison_member_names(event, diagnostics=diagnostics) is None
    assert (diagnostics.pages, diagnostics.listed_members, diagnostics.source) == (1, 1, "")
    assert request.await_count == 2


@pytest.mark.asyncio
async def test_permission_failure_has_an_explicit_safe_reason(make_route):
    event, _ = qq_event("qq_official", {"code": 11253, "message": "private-token-must-not-be-shown"})
    issues = []
    assert await garrison_members.garrison_member_names(event, issues=issues) is None
    assert len(issues) == 1 and "11253" in issues[0] and "访问权限" in issues[0]
    assert "private-token" not in issues[0]


@pytest.mark.asyncio
async def test_native_botpy_http_preserves_permission_code_on_http_error(make_route):
    event, request = qq_event("qq_official_webhook")
    make_route.return_value = SimpleNamespace(method="GET", url="https://api.sgroup.qq.com/example")
    http = event.bot.api._http
    http.check_session = AsyncMock()
    http.is_sandbox = False
    http._headers = {"Authorization": "test-auth"}
    response = SimpleNamespace(status=403, json=AsyncMock(return_value={"code": 11253, "message": "private-value"}))
    response_context = MagicMock()
    response_context.__aenter__.return_value = response
    session_request = Mock(return_value=response_context)
    http._session = SimpleNamespace(request=session_request)

    issues = []
    diagnostics = garrison_members.QqRosterDiagnostics()
    assert await garrison_members.garrison_member_names(event, issues=issues, diagnostics=diagnostics) is None
    assert issues == ["QQ 群成员接口未开通访问权限（11253）"]
    assert diagnostics.list_result == "请求失败 HTTP=403 QQ=11253"
    request.assert_not_awaited()
    http.check_session.assert_awaited_once()
    session_request.assert_called_once_with(method="GET", url=make_route.return_value.url,
        headers=http._headers, params={"cursor": ""})


@pytest.mark.asyncio
async def test_empty_last_page_full_roster_and_cancellation_are_distinct(make_route):
    event, request = qq_event("qq_official", {"members": [], "next_cursor": ""}, asyncio.CancelledError())
    assert await garrison_members.garrison_member_names(event) == {}
    with pytest.raises(asyncio.CancelledError):
        await garrison_members.garrison_member_names(event)
    assert request.await_count == 2


@pytest.mark.asyncio
async def test_qq_roster_only_requests_current_group_not_guild_or_private(make_route):
    event, request = qq_event("qq_official_webhook")
    event.message_obj.raw_message = {"group_openid": "different-group"}
    assert await garrison_members.garrison_member_names(event) is None
    event.message_obj.raw_message = SimpleNamespace(channel_id="test-group", guild_id="guild")
    event.get_group = AsyncMock(return_value=SimpleNamespace(group_id="test-group", member_count=1,
        members=[SimpleNamespace(user_id="guild-member", nickname="频道昵称")]))
    assert await garrison_members.garrison_member_names(event) == {"guild-member": "频道昵称"}
    event.get_group.assert_awaited_once_with("test-group")
    event.group = ""
    assert await garrison_members.garrison_member_names(event) is None
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_qq_page_rate_budget_is_shared_across_groups_but_not_bot_instances(make_route, monkeypatch):
    now = 1000
    monkeypatch.setattr(garrison_members, "monotonic", lambda: now)
    monkeypatch.setattr(garrison_members, "QQ_MEMBER_QPM", 2)
    end = {"members": [], "next_cursor": ""}
    event, request = qq_event("qq_official", {"members": [], "next_cursor": "one"},
                               {"members": [], "next_cursor": "two"}, end)
    assert await garrison_members.garrison_member_names(event) is None
    event.group = event.message_obj.raw_message.group_openid = "other-group"
    assert await garrison_members.garrison_member_names(event) is None
    assert request.await_count == 2
    other_event, _ = qq_event("qq_official", end)
    assert await garrison_members.garrison_member_names(other_event) == {}
    now += 60
    assert await garrison_members.garrison_member_names(event) == {}
    assert request.await_count == 3


@pytest.mark.asyncio
async def test_qq_rank_uses_only_personal_query_entries_when_roster_fails(tmp_path, make_route, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="astrbot")
    store = SklandStore(tmp_path / "skland.sqlite3")
    await store.initialize()
    for owner, cups, group_id in [("instance:member", 100, "test-group"), ("instance:recorded", 120, "test-group"),
                                  ("instance:private", 150, None), ("instance:outsider", 500, "another-group"),
                                  ("elsewhere:private", 700, "test-group")]:
        role = Character(owner, "game-uid", None, "arknights", "1", "游戏博士", is_skland_default=True)
        await store.commit_binding(Account(owner, None, "test", "test", "account"), [role], await store.owner_version(owner))
        history = GarrisonHistory.model_validate({"records": [{"id": "m", "trophyAfter": cups, "completeState": 1}]})
        await store.merge_garrison_history(owner, role.id, history,
            group=GarrisonGroupMember(owner.partition(":")[0], group_id, "本群已记录") if group_id else None)
    plugin, namespace = make_plugin(store)
    fetch = AsyncMock(return_value=GarrisonHistory())
    monkeypatch.setattr(SklandAPI, "garrison_history", fetch)
    render = namespace["render_garrison_ranking"] = AsyncMock(return_value=b"image")
    namespace["send_images"] = AsyncMock()
    first = {"members": [{"member_openid": "member", "username": "群友"}], "next_cursor": "next"}
    last = {"members": [
        {"member_openid": "private", "username": "群昵称", "union_openid": "outsider"},
        {"member_openid": "recorded", "username": "记录成员"},
        {"member_openid": "unbound-member", "username": "未绑定群友"},
    ], "next_cursor": ""}
    denied = {"code": 11253, "message": "private-token"}
    event, request = qq_event("qq_official", first, last, first, denied)
    assert await run(plugin, event, ["garrison", "rank"]) == []
    board = render.await_args.args[0]
    assert not board.recorded_only
    assert [(row.member_name, row.trophies) for row in board.rows] == [("群昵称", 150), ("记录成员", 120), ("群友", 100)]
    assert board.pinned_row.rank == 3
    assert await run(plugin, event, ["garrison", "rank"]) == []
    fallback = render.await_args.args[0]
    assert fallback.recorded_only
    assert [(row.member_name, row.trophies) for row in fallback.rows] == [("本群已记录", 120), ("本群已记录", 100)]
    assert fallback.pinned_row.rank == 2
    event.send.assert_not_awaited()
    assert fetch.await_count == 3
    assert request.await_count == 4
    roster, ranking, failed_roster, fallback_ranking = [
        record.getMessage() for record in caplog.records if record.getMessage().startswith("[卫戍群榜]")
    ]
    assert "名单来源=QQ名单 QQ名单请求=成功 完整页=2 名单成员=4" in roster
    assert "候选成员=4 跨群标识=1 跨群匹配=0 方舟绑定=3" in roster
    assert "入榜=3 榜单条目=3" in ranking
    assert "名单来源=本群卫戍查询记录 QQ名单请求=请求失败 QQ=11253 完整页=1 名单成员=1" in failed_roster
    assert "候选成员=2 跨群标识=0 跨群匹配=0 方舟绑定=2" in failed_roster
    assert "入榜=2 榜单条目=2" in fallback_ranking
    for sensitive_value in ("test-group", "群昵称", "未绑定群友", "unbound-member", "outsider", "private-token"):
        assert sensitive_value not in caplog.text
