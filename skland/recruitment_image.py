"""Resolve a command attachment or quoted image through AstrBot's media API."""

import html
import re


def _first_image(chain, image_type):
    if isinstance(chain, str):
        match = re.search(r"\[CQ:image,([^\]]+)\]", chain)
        if not match:
            return None
        data = dict(item.split("=", 1) for item in match[1].split(",") if "=" in item)
        data = {key: html.unescape(value) for key, value in data.items()}
        chain = [{"type": "image", "data": data}]
    if not isinstance(chain, (list, tuple)):
        return None
    for component in chain:
        if isinstance(component, image_type):
            return component
        if isinstance(component, dict) and component.get("type") == "image":
            data = component.get("data")
            if isinstance(data, dict) and (data.get("url") or data.get("file")):
                return image_type(file=data.get("file") or data["url"], url=data.get("url", ""))
    return None


async def resolve_recruitment_image(event, image_type, reply_type) -> str:
    messages = event.get_messages()
    image = _first_image(messages, image_type)
    replies = [item for item in messages if isinstance(item, reply_type)]
    if image is None:
        for reply in replies:
            image = _first_image(getattr(reply, "chain", None), image_type)
            if image is not None:
                break
    if image is None and replies and event.get_platform_name() == "aiocqhttp":
        bot = getattr(event, "bot", None)
        if bot is not None:
            try:
                payload = await bot.call_action("get_msg", message_id=int(replies[0].id))
                if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
                    payload = payload["data"]
                if isinstance(payload, dict):
                    group = payload.get("group_id")
                    if group is not None and str(group) != str(event.get_group_id()):
                        raise ValueError("引用消息不属于当前会话")
                    image = _first_image(payload.get("message"), image_type)
            except Exception as exc:
                raise ValueError("无法取得引用图片，请将 /公招识别 与截图一起发送。") from exc
    if image is None:
        if replies:
            raise ValueError("引用消息中没有可读取的图片，请将 /公招识别 与截图一起发送。")
        raise ValueError("请附带或引用公招截图，也可输入 /公招识别 TAG1 TAG2。")
    try:
        return await image.convert_to_file_path()
    except Exception as exc:
        raise ValueError("图片读取失败，请重新发送截图后重试。") from exc
