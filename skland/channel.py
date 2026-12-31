"""AstrBot boundary for personal queries, opt-in authorization and group management."""
from __future__ import annotations

from collections.abc import Mapping

from .api.channel import ChannelFeedClient, get_ark_channel, resolve_ark_channel_illustrations
from .channel_push import media_context, render_channel
from .channel_store import ChannelStore
from .commands import take_option, take_role
from .exception import LoginException
from .image_output import image_output
from .interactions import send_images, wait_choice
from .schemas.arknights.channel import ArkChannelView


def _manager(event) -> bool:
    if event.is_admin():
        return True
    if event.get_platform_name() != "aiocqhttp":
        return False
    raw = getattr(event.message_obj, "raw_message", None)
    if not isinstance(raw, Mapping):
        return False
    sender = raw.get("sender")
    return (isinstance(sender, Mapping) and sender.get("role") in {"admin", "owner"}
            and str(raw.get("group_id")) == str(event.get_group_id())
            and str(raw.get("user_id")) == str(event.get_sender_id()))


def _status(group) -> str:
    authorization = "有效" if group.uid else ("失效" if group.result == "expired" or group.character_id else "未授权")
    subscription = "推送中" if group.active else ("已订阅，暂停推送" if group.subscribed else "未订阅")
    result = {"sent": "已送达", "failed": "发送失败，待重试", "unknown": "结果未知，不重复发送",
              "unavailable": "待发帖子已不可见", "pending": "等待发送"}.get(group.result)
    return f"本群动态频道：{subscription} · 角色授权：{authorization}" + (f" · 上次推送：{result}" if result else "")


async def _personal_role(plugin, owner, index):
    role = await plugin.service.require_character(owner, "arknights", index)
    account = await plugin.service.require_account(owner, role.account_id)
    if not account.access_token or not account.access_token.strip():
        raise ValueError("所选角色需要 token 或扫码绑定，请先更新所属账号")
    return role, account.access_token


async def _manage(plugin, event, action, args):
    owner = plugin._owner_id(event)
    platform = str(event.get_platform_id())
    group_id = str(event.get_group_id() or "").strip()
    if not group_id and action == "revoke":
        # No user-supplied platform/owner or cross-platform identity mapping.
        target, args = take_option(args, {"-g", "--group"})
        if target and not target.startswith("-") and event.get_sender_id() and platform:
            group_id = target.strip()
    if not group_id:
        raise ValueError("请在目标群操作，私聊撤销可用 /sk channel revoke -g 群ID")
    index, args = take_role(args)
    if args or (index is not None and action not in {"sub", "auth"}):
        raise ValueError("仅订阅和授权可使用 -r 选择本人的角色")
    groups = ChannelStore(plugin.store)
    group = await groups.get(platform, group_id)
    if action == "status":
        return _status(group)
    if action == "revoke":
        if not event.is_admin() and group.owner != owner:
            raise ValueError("仅本群授权人或 AstrBot 管理员可撤销该群授权")
        await groups.configure(group, subscribed=group.subscribed, route=group.route, revoke=True)
        return f"已撤销群 {group_id} 的动态频道授权，订阅状态保留"
    if not _manager(event):
        raise ValueError("请由群主、群管理员或 AstrBot 管理员操作。无法验证群角色时仅支持 AstrBot 管理员")
    if action == "unsub":
        await groups.configure(group, subscribed=False, route=group.route)
        return "已取消本群动态频道订阅，保留已有角色授权"
    if group.uid and (action == "auth" or index is not None):
        raise ValueError("本群已有有效授权，直接订阅即可。如需换角，请先撤销原授权")
    if action == "sub" and group.active:
        return "本群已订阅动态频道"
    role = None
    if group.uid:
        token = await groups.token(group)
        if not token:
            raise ValueError("本群授权已变化，请重新查看状态")
        uid = group.uid
    else:
        role, token = await _personal_role(plugin, owner, index)
        uid = role.uid
        prompt = (f"将用 {role.nickname}（{role.display_server}）为本群授权读取公开动态"
                  + ("并开启推送" if action == "sub" or group.subscribed else "，暂不开启推送")
                  + "。请本人在本群 60 秒内回复“确认”或“取消”。退订会保留授权，可单独撤销。")
        answer = await wait_choice(event, ("确认", "取消"), prompt, timeout=60, tasks=plugin._interaction_tasks)
        if answer != "确认":
            return "已取消或超时，授权及订阅未变更"
    try:
        page, _ = await ChannelFeedClient().fetch(uid=uid, access_token=token, known_ids=None)
    except LoginException:
        if role is None:
            await groups.expire(group, token)
        raise
    subscribed = action == "sub" or group.subscribed
    await groups.configure(group, role=role, token=token, subscribed=subscribed,
                           route=str(event.unified_msg_origin), baseline=(post.id for post in page.posts))
    return "本群已订阅动态频道，仅推送此后的新动态" if subscribed else "已授权本群动态频道，尚未订阅"


async def _media(plugin, event, action):
    reply = plugin._reply_id(event)
    group = str(event.get_group_id() or "")
    data, expired = None, False
    if reply and group:
        data, expired = await plugin.store.get_context_state(
            "channel:" + str(event.get_platform_id()), group, "channel_push", reply
        )
    if not data:
        data, personal_expired = await plugin.store.get_context_state(
            plugin._owner_id(event), str(event.unified_msg_origin), "channel", reply
        )
        expired = expired or personal_expired
    if not data:
        if expired:
            raise ValueError("该动态的引用记录已过期，请用 /动态频道 -i 序号 重新查询并回复详情图片")
        if reply:
            raise ValueError("未找到这条动态的引用记录，可能已过期或未取得消息回执。请回复本群推送或用 /动态频道 -i 序号 重新查询")
        raise ValueError("请回复本群公开推送或本人动态详情图片")
    if action == "audio":
        if not data.get("music"):
            raise ValueError("该动态不是音乐帖")
        return "音乐帖可在塞壬唱片官网查看：https://monster-siren.hypergryph.com/"
    sources = data.get("images") or []
    if not sources:
        raise ValueError("该动态没有可提取的插图")
    from astrbot.api.event import MessageChain
    from astrbot.api.message_components import Image

    urls = await resolve_ark_channel_illustrations(sources)
    for url in urls:
        if url:
            await event.send(MessageChain([Image.fromURL(url)]))
    missing = urls.count(None)
    if missing:
        return f"{missing} 张插图暂不可用或超过发送限制"


async def channel_command(plugin, event, args):
    action = args[0].lower() if args else ""
    if action in {"img", "audio"}:
        if len(args) > 1:
            raise ValueError("请直接回复动态详情或推送")
        return await _media(plugin, event, action)
    target, _ = plugin._target_owner(event, [])
    owner = plugin._owner_id(event)
    if target != owner:
        raise ValueError("动态频道仅支持本人角色")
    if action in {"sub", "auth", "revoke", "status", "unsub"}:
        return await _manage(plugin, event, action, args[1:])
    index, args = take_role(args)
    page, args = take_option(args, {"-p", "--page"}, integer=True)
    post, args = take_option(args, {"-i", "--index"}, integer=True)
    all_posts = any(arg in {"-a", "--all"} for arg in args)
    favored = any(arg in {"-f", "--favored"} for arg in args)
    if (any(arg not in {"-a", "--all", "-f", "--favored"} for arg in args)
            or sum((all_posts, post is not None, page is not None)) > 1
            or any(n is not None and n < 1 for n in (post, page))):
        raise ValueError("用法：/sk channel [-p 页码 | -a | -i 序号] [-f] [-r 角色序号]，页码和序号从 1 开始")
    role, token = await _personal_role(plugin, owner, index)
    number = None if all_posts or post else (page or 1)
    data = await get_ark_channel(uid=role.uid, access_token=token, page_index=number, favored=favored, post_index=post)
    if data is None:
        raise ValueError("指定页码或动态序号不存在")
    feed, emojis, offset = data
    view = ArkChannelView.from_page(feed, emojis, page_index=number, favored=favored, offset=offset, detail=bool(post))
    if post:
        await plugin._send_context_image(event, await render_channel(view), "channel", {"channel": media_context(view)})
    else:
        sheets = view.full_list_pages() if all_posts else [view]
        await send_images(event, [await render_channel(sheet) for sheet in sheets],
                          prepare=image_output.prepare, title="罗德岛动态频道")
