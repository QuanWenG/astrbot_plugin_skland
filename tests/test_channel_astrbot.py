from contextlib import closing
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from plugin_harness import At, Event, Image, MessageChain, make_plugin, run, texts
from skland import channel, channel_push, store as store_module
from skland.channel_store import ChannelGroup, ChannelStore
from skland.channel_push import ChannelMonitor, Delivery
from skland.exception import LoginException, RequestException
from skland.models import Account, Character
from skland.schemas.arknights.channel import ArkChannelPage, ArkChannelEmojis
from skland.store import SklandStore, SCHEMA_VERSION

pytestmark = pytest.mark.asyncio


def feed(*ids):
    return (ArkChannelPage(posts=[{"id": key, "type": "text", "title": key, "content": "<unsafe>",
                "likedBy": [{"name": "Private"}], "isFavorited": True, "isNew": True} for key in ids],
                hasMore=False), ArkChannelEmojis())


@pytest_asyncio.fixture
async def setup(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "test.db")
    await store.initialize()
    obj, ns = make_plugin(store)
    roles = [Character("bot:u", uid, uid, "arknights", "1", "Dr" + uid, is_skland_default=uid == "1")
             for uid in ["1", "2"]]
    account = Account("bot:u", "user-token", "cred", "token", "uid")
    await store.commit_binding(account, roles, 0)
    confirm = AsyncMock(return_value="确认")
    fetch = AsyncMock(return_value=feed("old"))
    render = AsyncMock(return_value=b"image")
    send = AsyncMock(return_value=Delivery("sent", "42"))
    monkeypatch.setattr(channel, "wait_choice", confirm)
    monkeypatch.setattr(channel.ChannelFeedClient, "fetch", fetch)
    monkeypatch.setattr(channel_push, "render_channel", render)
    monkeypatch.setattr(channel_push, "send_group_image", send)

    async def command(group, *args, **kwargs):
        kwargs.setdefault("admin", True)
        return texts(await run(obj, Event(group=group, **kwargs), ["channel", *args]))

    return SimpleNamespace(store=store, plugin=obj, ns=ns, roles=roles, command=command, groups=ChannelStore(store),
                           monitor=ChannelMonitor(store, obj.context), confirm=confirm, fetch=fetch, render=render,
                           send=send, account=account)


async def test_groups_keep_separate_authorizations_and_cursors_across_restart(setup):
    s = setup
    assert "已订阅" in await s.command("A", "sub", "-r", "2")
    assert "已订阅" in await s.command("B", "sub")
    assert s.confirm.await_count == 2 and s.confirm.await_args.kwargs["timeout"] == 60
    assert not (await s.groups.get("other", "A")).subscribed
    assert "已有有效授权" in await s.command("B", "sub", "-r", "2")
    await s.store.set_default("bot:u", "arknights", s.roles[1].id)
    await s.store.replace_characters("bot:u", s.roles, s.account.id)
    assert (await s.groups.get("bot", "B")).uid == "1"
    assert (await s.groups.get("bot", "A")).uid == "2"
    s.fetch.return_value = feed("new", "old")
    s.send.side_effect = lambda _, group, image: Delivery("failed") if group.group_id == "A" else Delivery("sent", "42")
    await s.monitor.check_once()
    assert s.send.await_count == 2
    assert (await s.groups.get("bot", "A")).pending == ("new",)
    assert not (await s.groups.get("bot", "B")).pending
    assert await s.store.get_context("channel:bot", "B", "channel_push", "42")
    assert not await s.store.get_context("channel:bot", "A", "channel_push", "42")
    for call in s.render.await_args_list:
        post = call.args[0].posts[0]
        assert call.args[0].push and not post.favorite and not post.is_new and not post.likes and not post.index
    assert "保留" in await s.command("A", "unsub")
    state = await s.groups.get("bot", "A")
    assert state.uid == "2" and not state.pending and not state.subscribed
    s.fetch.return_value = feed("gap", "new", "old")
    assert "已订阅" in await s.command("A", "sub")
    assert s.confirm.await_count == 2
    store = SklandStore(s.store.path)
    await store.initialize()
    await ChannelMonitor(store, None).check_once()
    assert s.send.await_count == 3 and s.send.await_args.args[1].group_id == "B"
    assert "仅本群授权人" in await s.command("A", "revoke", owner="other", admin=False)
    assert "已撤销" in await s.command("", "revoke", "-g", "A", admin=False)
    assert (await s.groups.get("bot", "B")).active
    assert "暂停" in await s.command("A", "status", admin=False)
    assert "已订阅" in await s.command("A", "auth")
    assert s.confirm.await_count == 3


async def test_only_explicit_failures_retry_and_unreadable_posts_are_dropped(setup):
    s = setup
    await s.command("A", "sub")
    await s.command("B", "sub")
    s.fetch.return_value = feed(*map(str, range(10)))
    results = {"A": [Delivery("sent", "r1"), Delivery("failed")], "B": [Delivery("unknown"), Delivery("sent", "r2")]}
    s.send.side_effect = lambda _, group, image: results[group.group_id].pop(0)
    await s.monitor.check_once()
    assert "未知" in await s.command("B", "status")
    assert (await s.groups.get("bot", "A")).pending == ("8", "9")
    results["A"].append(Delivery("sent", "r3"))
    s.fetch.return_value = feed(*map(str, range(9)))
    await ChannelMonitor(s.store, None).check_once()
    assert s.send.await_count == 5 and s.send.await_args.args[1].group_id == "A"
    assert [post.title for post in s.render.await_args.args[0].posts] == ["8"]
    await s.monitor.check_once()
    assert s.send.await_count == 5


async def test_network_rejection_unbind_and_no_cross_role_pause(setup):
    s = setup
    for group, role in (("A", "1"), ("B", "1"), ("C", "2")):
        await s.command(group, "sub", "-r", role)
    s.fetch.side_effect = RequestException("timeout")
    await s.monitor.check_once()
    assert (await s.groups.get("bot", "A")).active
    s.fetch.side_effect = LoginException("expired")
    await s.monitor._poll(await s.groups.get("bot", "A"))
    for key in ["A", "B"]:
        assert "失效" in await s.command(key, "status")
    assert (await s.groups.get("bot", "C")).active
    await s.store.delete_account("bot:u")
    state = await s.groups.get("bot", "C")
    assert not state.active and state.subscribed and not state.character_id
    s.send.assert_not_called()


async def test_authorization_needs_trusted_group_role_bound_token_and_confirmation(setup):
    s = setup
    assert "管理员" in await s.command("A", "sub", admin=False)
    assert "目标群" in await s.command("", "sub")
    s.confirm.return_value = None
    assert "超时" in await s.command("A", "sub")
    s.fetch.assert_not_called()
    event = Event(group="A", name="aiocqhttp")
    event.message_obj.raw_message = {"group_id": "A", "user_id": "u", "sender": {"role": "admin"}}
    s.confirm.return_value = "确认"
    assert "尚未订阅" in texts(await run(s.plugin, event, ["channel", "auth"]))
    assert not (await s.groups.get("bot", "A")).active
    async with s.store.connection() as db:
        await db.execute("UPDATE accounts SET access_token=NULL")
    assert "扫码" in await s.command("B", "sub")
    assert s.confirm.await_count == 2


async def test_inflight_revocation_before_send_and_changed_confirmation(setup):
    s = setup
    await s.command("A", "sub")
    s.fetch.return_value = feed("fresh")
    async def render(_):
        await s.command("A", "unsub")
        return b"png"
    s.render.side_effect = render
    await s.monitor.check_once()
    s.send.assert_not_called()
    assert not (await s.groups.get("bot", "A")).pending
    async def conflict(*args, **kwargs):
        await s.command("B", "unsub")
        return "确认"
    s.confirm.side_effect = conflict
    assert "变更" in await s.command("B", "sub")


async def test_personal_queries_and_context_do_not_cross_sessions(setup, monkeypatch):
    s = setup
    query = AsyncMock(return_value=(*feed("post"), 8))
    monkeypatch.setattr(channel, "get_ark_channel", query)
    monkeypatch.setattr(channel, "render_channel", s.render)
    s.plugin._send_context_image = AsyncMock()
    event = Event(group="A")
    event.segments = [At("other")]
    assert "仅支持本人" in texts(await run(s.plugin, event, ["channel"]))
    assert "用法" in await s.command("A", "-i", "0")
    assert "用法" in await s.command("A", "-p", "1", "-a")
    query.assert_not_called()
    await s.command("A", "-f", "-i", "9", "-r", "2")
    query.assert_awaited_once_with(uid="2", access_token="user-token", page_index=None, favored=True, post_index=9)
    assert s.render.await_args.args[0].posts[0].favorite
    assert s.render.await_args.args[0].posts[0].index == 9
    await s.store.save_context("bot:u", event.unified_msg_origin, "channel", {"music": True}, message_id="9")
    await s.store.save_context("channel:bot", "A", "channel_push", {"music": True}, message_id="10")
    assert "官网" in await s.command("A", "audio", reply="9")
    assert "官网" not in await s.command("A", "audio", reply="9", owner="v")
    assert "官网" in await s.command("A", "audio", reply="10", owner="v")
    assert "官网" not in await s.command("B", "audio", reply="10")
    assert "官网" not in await s.command("A", "audio", reply="10", platform="other")
    assert "官网" not in await s.command("A", "audio", owner="v")


async def test_push_image_after_five_minutes_survives_restart_and_expires_after_seven_days(setup, monkeypatch):
    s = setup
    now = 1_800_000_000
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: now))
    await s.command("A", "sub")
    source = "https://web.hycdn.cn/arknights/communication_channel/post-image/v1/record-w800.jpg"
    s.fetch.return_value = (ArkChannelPage(posts=[
        {"id": "fresh", "type": "pic", "assets": [{"type": "image", "url": source}]}
    ], hasMore=False), ArkChannelEmojis())
    await s.monitor.check_once()
    resolve = AsyncMock(return_value=[source])
    monkeypatch.setattr(channel, "resolve_ark_channel_illustrations", resolve)
    monkeypatch.setitem(sys.modules, "astrbot.api.event", SimpleNamespace(MessageChain=MessageChain))
    monkeypatch.setitem(sys.modules, "astrbot.api.message_components", SimpleNamespace(Image=Image))
    restarted = SklandStore(s.store.path)
    await restarted.initialize()
    plugin, _ = make_plugin(restarted)

    async def img(group="A", reply="42"):
        event = Event(group=group, owner="other", name="qq_official_webhook", reply=reply, message="/img")
        result = texts([item async for item in plugin.shortcut_channel_images(event, "")])
        return result, event.send

    now += 360
    text, send = await img()
    assert not text and send.await_count == 1
    resolve.assert_awaited_once_with([source])
    assert "未找到" in (await img("B"))[0]
    assert "未找到" in (await img(reply="incorrect"))[0]
    assert "请回复" in (await img(reply=""))[0]
    now += 604_800 - 360 - 1
    assert (await img())[1].await_count == 1
    now += 1
    assert "已过期" in (await img())[0]
    # A later save cleans expired rows. Never substitute a newer push for an old reply.
    await restarted.save_context("channel:bot", "A", "channel_push", {"images": [source]}, message_id="99")
    assert "可能已过期" in (await img())[0]
    assert resolve.await_count == 2


async def test_custom_channel_ttl_is_independent_for_personal_and_group_contexts(setup, monkeypatch):
    s = setup
    now = 1_800_000_000
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(channel_push.config, "channel_context_ttl", 900)
    await s.command("A", "sub")
    s.fetch.return_value = feed("new")
    await s.monitor.check_once()
    s.ns["send_with_receipt"] = AsyncMock(return_value=SimpleNamespace(message_id="personal"))
    event = Event(group="A")
    s.plugin._image_result = AsyncMock(return_value=MessageChain([]))
    await s.plugin._send_context_image(event, b"card", "channel", {
        "channel": {"music": True}, "background": {"uri": "example"}
    })
    assert await s.plugin._query_context(event, "background")
    now += 300
    assert not await s.plugin._query_context(event, "background")
    assert "官网" in await s.command("A", "audio", reply="personal")
    assert "官网" not in await s.command("A", "audio", reply="personal", owner="other")
    assert "官网" not in await s.command("B", "audio", reply="personal")
    assert await s.store.get_context("channel:bot", "A", "channel_push", "42")
    now += 600
    assert "已过期" in await s.command("A", "audio", reply="personal")
    assert "已过期" in await s.command("A", "img", reply="42")


async def test_v16_backup_and_upgrade(tmp_path):
    store = SklandStore(tmp_path / "up.db")
    await store.initialize()
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("DROP TRIGGER channel_role_unavailable")
        db.execute("DROP TRIGGER channel_role_deleted")
        db.execute("DROP TABLE channel_groups")
        db.execute("PRAGMA user_version=16")
    await store.initialize()
    with closing(sqlite3.connect(store.migration_summary["backup"])) as old, old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 16
    assert SCHEMA_VERSION >= 17 and await ChannelStore(store).subscriptions() == []


async def test_native_receipts_and_ambiguous_transport(monkeypatch):
    monkeypatch.setattr(channel_push.image_output, "prepare", lambda _, data, purpose: data)
    group = ChannelGroup("bot", "123", "bot:GroupMessage:123")
    action = AsyncMock(side_effect=[{"message_id": 77}, {}, {"status": "failed"}, TimeoutError()])
    bot = SimpleNamespace(call_action=action)
    platform = SimpleNamespace(get_client=lambda: bot, meta=lambda: SimpleNamespace(name="aiocqhttp"))
    context = SimpleNamespace(get_platform_inst=lambda _: platform)
    for expected in [Delivery("sent", "77"), Delivery("unknown"), Delivery("failed"), Delivery("unknown")]:
        assert await channel_push.send_group_image(context, group, b"file") == expected
    assert action.await_args.kwargs["group_id"] == 123
    platform.meta = lambda: SimpleNamespace(name="qq_official")
    platform.client = SimpleNamespace(api=SimpleNamespace(_http=None))
    monkeypatch.setattr(channel_push, "_make_route", lambda method, url, **kwargs: url)
    api = AsyncMock(side_effect=[(200, {"file_info": "media"}), (200, {"id": "msg"}),
                                 (200, {"file_info": "media"}), (200, {}), (403, {"code": 1})])
    monkeypatch.setattr(channel_push, "qq_json_request", api)
    for expected in [Delivery("sent", "msg"), Delivery("unknown"), Delivery("failed")]:
        assert await channel_push.send_group_image(context, group, b"file") == expected


async def test_render_channel_escapes_post_and_hides_personal_status(tmp_path, monkeypatch):
    from io import BytesIO
    from PIL import Image
    from skland.renderer import renderer
    from skland.schemas.arknights.channel import ArkChannelView

    renderer.configure(tmp_path)
    await renderer.start()
    new_context = renderer._browser.new_context
    texts = []

    async def offline(**kwargs):
        context = await new_context(**kwargs)
        await context.route("https://**/*", lambda route: route.abort())
        close = context.close
        async def finish():
            for page in context.pages:
                texts.append(await page.locator(".ark-channel-page").inner_text())
            await close()
        context.close = finish
        return context

    monkeypatch.setattr(renderer._browser, "new_context", offline)
    try:
        for detail in [True, False]:
            page, emojis = feed(*(["post"] if detail else map(str, range(8))))
            view = ArkChannelView.from_page(page, emojis, page_index=None, favored=False, detail=detail, push=True)
            image = Image.open(BytesIO(await channel_push.render_channel(view)))
            assert image.width > 800 and 100 < image.height <= 8000
            assert "Private" not in texts[-1] and "我的赞" not in texts[-1] and "<unsafe>" in texts[-1]
    finally:
        await renderer.close()


async def test_custom_channel_shortcut_enforces_caller_permissions(setup):
    s = setup
    await run(s.plugin, Event(admin=True), ["shortcut", "add", "群动态", "channel", "sub"])
    assert s.plugin._shortcuts.get("群动态") == ["channel", "sub"]
    replies = [reply async for reply in s.plugin.dynamic_shortcut(Event(message="群动态", group="A"))]
    assert "管理员" in texts(replies)
    s.confirm.assert_not_called()


async def test_full_personal_list_keeps_page_offsets_and_favorites(setup, monkeypatch):
    s = setup
    query = AsyncMock(return_value=(*feed(*map(str, range(9))), 0))
    monkeypatch.setattr(channel, "get_ark_channel", query)
    monkeypatch.setattr(channel, "render_channel", s.render)
    deliver = AsyncMock()
    monkeypatch.setattr(channel, "send_images", deliver)
    assert await s.command("A", "-f", "-a") == ""
    assert query.await_args.kwargs["page_index"] is None
    assert query.await_args.kwargs["favored"]
    assert [call.args[0].posts[0].index for call in s.render.await_args_list] == [1, 9]
    assert len(deliver.await_args.args[1]) == 2
