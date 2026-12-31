"""Channel polling and AstrBot delivery. Do not infer delivery from platform discovery."""
from __future__ import annotations

import asyncio
import logging
import secrets
from base64 import b64encode
from dataclasses import dataclass
from typing import Literal

from .api.channel import ChannelFeedClient
from .channel_store import ChannelGroup, ChannelStore
from .config import TEMPLATES_DIR, config
from .exception import LoginException
from .image_output import image_output
from .qq_message import QQ_OFFICIAL_PLATFORMS, _make_route, qq_json_request
from .renderer import template_to_pic
from .schemas.arknights.channel import ARK_CHANNEL_PAGE_SIZE, ArkChannelPage, ArkChannelView

logger = logging.getLogger("astrbot")


async def render_channel(view: ArkChannelView) -> bytes:
    return await template_to_pic(template_path=str(TEMPLATES_DIR), template_name="ark_channel.html.jinja2",
                                 templates={"view": view}, readiness="resources", type="jpeg", quality=90,
                                 device_scale_factor=1.5, pages={"viewport": {"width": 760, "height": 1}})


def media_context(view: ArkChannelView) -> dict:
    return {"images": [image.source_url for post in view.posts for image in post.illustrations],
            "music": any(post.kind == "music" for post in view.posts)}


@dataclass(frozen=True)
class Delivery:
    result: Literal["sent", "failed", "unknown"]
    receipt: str = ""


async def send_group_image(context, group: ChannelGroup, content: bytes) -> Delivery:
    platform = context.get_platform_inst(group.platform_id)
    if platform is None:
        return Delivery("failed")
    name = platform.meta().name
    image = image_output.prepare(name, content, "channel")
    attempted = False
    try:
        if name == "aiocqhttp":
            bot = platform.get_client()
            if not bot or not group.group_id.isdecimal():
                return Delivery("failed")
            message = [{"type": "image", "data": {"file": "base64://" + b64encode(image).decode("ascii")}}]
            attempted = True
            response = await bot.call_action("send_group_msg", group_id=int(group.group_id), message=message)
            if isinstance(response, dict) and (response.get("status") == "failed" or response.get("retcode")):
                return Delivery("failed")
            receipt = response.get("message_id") if isinstance(response, dict) else None
        elif name in QQ_OFFICIAL_PLATFORMS and getattr(platform, "client", None):
            http = platform.client.api._http
            route = _make_route("POST", "/v2/groups/{group_openid}/files", group_openid=group.group_id)
            status, media = await qq_json_request(http, route, json={
                "file_data": b64encode(image).decode("ascii"), "file_type": 1, "srv_send_msg": False})
            if not isinstance(media, dict) or not media.get("file_info") or media.get("code"):
                return Delivery("failed")
            route = _make_route("POST", "/v2/groups/{group_openid}/messages", group_openid=group.group_id)
            attempted = True
            status, response = await qq_json_request(http, route, json={
                "msg_seq": secrets.randbelow(1_000_000_000) + 1, "msg_type": 7,
                "media": {"file_info": media["file_info"]}})
            if (status and 400 <= status < 500) or (isinstance(response, dict) and response.get("code")):
                return Delivery("failed")
            receipt = response.get("id") if isinstance(response, dict) else None
        else:
            from astrbot.api.event import MessageChain
            from astrbot.api.message_components import Image

            if not group.route.startswith(f"{group.platform_id}:GroupMessage:"):
                return Delivery("failed")
            attempted = True
            found = await context.send_message(group.route, MessageChain([Image.fromBytes(image)]))
            return Delivery("failed" if found is False else "unknown")
        return Delivery("sent", str(receipt)) if receipt else Delivery("unknown")
    except Exception as exc:
        logger.warning("动态频道发送异常：%s", type(exc).__name__)
        return Delivery("unknown" if attempted and not getattr(exc, "retcode", None) else "failed")


class ChannelMonitor:
    def __init__(self, store, context):
        self.groups = ChannelStore(store)
        self.context = context
        self._clients = {}

    async def run(self):
        try:
            while True:
                try:
                    await self.check_once()
                except Exception as exc:
                    logger.warning("动态频道轮询异常：%s", type(exc).__name__)
                await asyncio.sleep(config.channel_check_interval * 60)
        finally:
            self._clients.clear()

    async def check_once(self):
        keys = await self.groups.subscriptions()
        for key in self._clients.keys() - set(keys):
            del self._clients[key]
        for key in keys:
            try:
                await self._poll(await self.groups.get(*key))
            except Exception as exc:
                logger.warning("动态频道本轮检查失败：%s", type(exc).__name__)

    async def _poll(self, group: ChannelGroup):
        if not group.active or not (token := await self.groups.token(group)):
            return
        client = self._clients.setdefault(group.key, ChannelFeedClient())
        known = set(group.seen) - set(group.pending)
        try:
            page, emojis = await client.fetch(uid=group.uid, access_token=token, known_ids=known)
        except LoginException:
            await self.groups.expire(group, token)
            self._clients.pop(group.key, None)
            return
        posts = {post.id: post for post in page.posts}
        pending = tuple(post_id for post_id in posts if post_id not in known)
        seen = tuple(dict.fromkeys((*group.seen, *posts)))
        if not pending and not group.pending:
            return
        group = await self.groups.progress(group, token, seen=seen, pending=pending,
                                           result="pending" if pending else "unavailable")
        if not group:
            return
        result = "sent"
        for start in range(0, len(pending), ARK_CHANNEL_PAGE_SIZE):
            batch = pending[start:start + ARK_CHANNEL_PAGE_SIZE]
            selection = ArkChannelPage(posts=[posts[key] for key in batch], hasMore=False)
            view = ArkChannelView.from_page(selection, emojis, page_index=None, favored=False,
                                            detail=len(batch) == 1, push=True)
            image = await render_channel(view)
            # Persist the attempt first. If interrupted during delivery, never replay
            # the ambiguous batch on restart. Explicit rejection puts it back.
            remaining = tuple(key for key in group.pending if key not in batch)
            current = await self.groups.progress(group, token, pending=remaining, result="unknown")
            if not current:
                return
            try:
                delivery = await send_group_image(self.context, current, image)
            except Exception as exc:
                logger.warning("动态频道准备消息失败：%s", type(exc).__name__)
                delivery = Delivery("failed")
            if delivery.result == "failed":
                await self.groups.progress(current, token, pending=group.pending, result="failed")
                return
            if delivery.result == "unknown":
                result = "unknown"
            group = await self.groups.progress(current, token, result=result)
            if not group:
                return
            if delivery.receipt and delivery.result == "sent":
                await self.groups.store.save_context("channel:" + group.platform_id, group.group_id,
                    "channel_push", media_context(view), message_id=delivery.receipt, ttl=config.channel_context_ttl)
