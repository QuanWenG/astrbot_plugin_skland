"""Read fresh role snapshots and deliver persistent stamina and mastery reminders."""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from .mastery import mastery_delivery_error, parse_training, training_changes, training_title
from .qq_message import PrivateDeliveryError

logger = logging.getLogger("astrbot")
GAME_NAMES = {"arknights": "明日方舟", "endfield": "终末地"}
GAME_ALIASES = {"ark": "arknights", "arknights": "arknights", "方舟": "arknights", "明日方舟": "arknights",
                "ef": "endfield", "endfield": "endfield", "终末地": "endfield"}
PRIVATE_HINT = "请将 Bot 添加到私聊，并开启允许主动发送；可使用 /理智提醒测试 验证。"
DISPLAY_TIMEZONE = timezone(timedelta(hours=8))
DATA_ERROR_PREFIX = "理智数据获取失败"


@dataclass(frozen=True, slots=True)
class SanityState:
    current: int
    maximum: int
    full_at: float
    remaining_seconds: float


def _integer(value) -> int:
    if isinstance(value, bool):
        raise ValueError("理智数据格式异常")
    return int(str(value))


def _timestamp(value) -> float:
    timestamp = float(value)
    if not math.isfinite(timestamp) or timestamp <= 0:
        raise ValueError("恢复时间缺失或异常")
    # The API normally uses seconds; tolerate millisecond timestamps.
    return timestamp / 1000 if timestamp >= 1_000_000_000_000 else timestamp


def sanity_state(game: str, card, *, now: float) -> SanityState:
    if game == "arknights":
        ap = card["status"]["ap"] if isinstance(card, dict) else card.status.ap
        if isinstance(ap, dict):
            current, maximum = _integer(ap.get("current")), _integer(ap.get("max"))
            recovery_time = ap.get("completeRecoveryTime")
        else:
            current, maximum = _integer(ap.current), _integer(ap.max)
            recovery_time = getattr(ap, "completeRecoveryTime", None)
    elif game == "endfield":
        current, maximum = _integer(card.dungeon.curStamina), _integer(card.dungeon.maxStamina)
    else:
        raise ValueError("不支持的游戏")
    if current < 0 or maximum <= 0:
        raise ValueError("理智数据缺失或异常")
    if current >= maximum:
        return SanityState(current, maximum, now, 0)
    if game == "arknights":
        full_at = _timestamp(recovery_time)
        remaining = max(0, full_at - now)
        current = max(current, maximum - math.ceil(remaining / 360))
    else:
        # Anchor the API's remaining duration to local time to tolerate clock skew.
        remaining = max(0, _timestamp(card.dungeon.maxTs) - _timestamp(card.currentTs))
        full_at = now + remaining
        if remaining == 0:
            current = maximum
    return SanityState(current, maximum, full_at, remaining)


def format_sanity_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, DISPLAY_TIMEZONE).strftime("%m-%d %H:%M")


def sanity_details(state: SanityState) -> list[str]:
    minutes = math.ceil(max(0, state.remaining_seconds) / 60)
    return [f"当前理智：{state.current}/{state.maximum}",
            f"预计 {minutes} 分钟后满" if minutes else "距离满值：0 分钟（理智已满）",
            f"预计满值时间：{format_sanity_time(state.full_at)}" if minutes else "预计满值时间：已满"]


def mastery_details(sub, *, now: float) -> list[str]:
    if sub.trainee_id is None:
        return ["训练室空闲或未建造" if sub.last_checked else "暂无训练室记录"]
    title = training_title(sub)
    if sub.remaining_seconds == 0:
        return [title, "已完成，待领取"]
    minutes = math.ceil(max(0, sub.expected_at - now) / 60)
    countdown = f"预计还需 {minutes} 分钟" if minutes else "预计已到时，等待森空岛更新"
    return [title, f"{countdown}（预计 {format_sanity_time(sub.expected_at)} 结束）"]


def recovered_data_error(subscription) -> dict:
    """A successful fetch resolves only the previous data-fetch failure."""
    if subscription.last_error.startswith(DATA_ERROR_PREFIX):
        return {"last_error": "", "retry_at": 0}
    return {}


def reminder_text(role, state: SanityState) -> str:
    when = format_sanity_time(state.full_at)
    status = "理智已满" if state.remaining_seconds == 0 else f"理智将在约 {math.ceil(state.remaining_seconds / 60)} 分钟后恢复满"
    return (f"{GAME_NAMES[role.app_code]} · {role.nickname}（{role.display_server}）\n"
            f"{status}，当前 {state.current}/{state.maximum}。\n预计恢复时间：{when}")


class SanityMonitor:
    def __init__(self, store, service, send_private, *, clock=time.time):
        self.store, self.service, self.send_private, self.clock = store, service, send_private, clock
        self._owners: dict[str, asyncio.Lock] = {}
        self._checking = asyncio.Lock()

    def owner_lock(self, owner_id: str) -> asyncio.Lock:
        return self._owners.setdefault(owner_id, asyncio.Lock())

    async def run(self) -> None:
        while True:
            started = asyncio.get_running_loop().time()
            try:
                await self.check_once()
            except Exception as exc:
                logger.warning("森空岛提醒检查失败：%s", type(exc).__name__)
            await asyncio.sleep(max(0, 60 - (asyncio.get_running_loop().time() - started)))

    async def check_once(self) -> None:
        async with self._checking:
            subscriptions = [*await self.store.list_sanity_subscriptions(), *await self.store.list_mastery_subscriptions()]
            owners = dict.fromkeys(sub.owner_id for sub in subscriptions)
            semaphore = asyncio.Semaphore(3)

            async def check_owner(owner_id):
                # Serialize an owner's credential refreshes; a slow account
                # must not delay every other user's reminder.
                async with semaphore, self.owner_lock(owner_id):
                    version = await self.store.owner_version(owner_id)
                    sanity = {sub.character_id: sub for sub in await self.store.list_sanity_subscriptions(owner_id)}
                    mastery = {sub.character_id: sub for sub in await self.store.list_mastery_subscriptions(owner_id)}
                    for role in await self.store.get_characters(owner_id):
                        sanity_sub, mastery_sub = sanity.get(role.id), mastery.get(role.id)
                        if sanity_sub is None and mastery_sub is None:
                            continue
                        try:
                            await self._check_role(role, version, sanity_sub, mastery_sub)
                        except Exception as exc:
                            logger.warning("角色 %s 森空岛提醒检查失败：%s", role.id, type(exc).__name__)
            await asyncio.gather(*(check_owner(owner) for owner in owners))

    async def _check_role(self, role, version: int, sanity, mastery) -> None:
        now = self.clock()
        card = None
        if mastery is not None:
            try:
                card = await asyncio.wait_for(self.service.arknights_reminder_card(role), timeout=30)
            except Exception as exc:
                card = exc
            now = self.clock()
        if sanity is not None and sanity.retry_at <= now:
            await self._check_sanity(sanity, role, version, now, card)
        if mastery is not None:
            await self._check_mastery(mastery, role, version, now, card)

    async def _check_sanity(self, sub, role, version: int, now: float, card) -> None:
        try:
            if isinstance(card, Exception):
                raise card
            if card is None:
                state = await asyncio.wait_for(self.service.sanity(role, now=now), timeout=30)
            else:
                state = sanity_state(role.app_code, card, now=now)
        except Exception as exc:
            await self.store.update_sanity_subscription(sub, retry_at=now + 300,
                last_error=f"{DATA_ERROR_PREFIX}（{type(exc).__name__}），请检查登录或稍后重试。")
            return
        if await self.store.owner_version(sub.owner_id) != version:
            return
        outside = state.remaining_seconds > sub.advance_minutes * 60
        changes = dict(last_checked=now, current=state.current, maximum=state.maximum, full_at=state.full_at)
        changes.update(recovered_data_error(sub))
        if outside:
            changes.update(notified=False, retry_at=0)
            if not sub.blocked:
                changes["last_error"] = ""
        if not await self.store.update_sanity_subscription(sub, **changes):
            return
        if outside or sub.notified or sub.blocked:
            return
        # Recheck binding validity immediately before submitting a private message.
        if await self.store.owner_version(sub.owner_id) != version:
            return
        try:
            await asyncio.wait_for(self.send_private(sub.private_umo, reminder_text(role, state)), timeout=30)
        except Exception as exc:
            error = exc if isinstance(exc, PrivateDeliveryError) else PrivateDeliveryError("私信发送失败，请稍后重试。")
            await self.store.update_sanity_subscription(sub, blocked=error.blocked,
                retry_at=0 if error.blocked else self.clock() + 300, last_error=str(error))
            return
        await self.store.update_sanity_subscription(sub, notified=True, retry_at=0, last_error="", last_notified=self.clock())

    async def _check_mastery(self, sub, role, version: int, observed_at: float, card) -> None:
        changes = {}
        confirmed = False
        if isinstance(card, dict):
            try:
                training = parse_training(card)
            except ValueError:
                # Keep the saved deadline when the training data is unreadable.
                pass
            else:
                changes = training_changes(sub, training, observed_at=observed_at)
                confirmed = training is not None and training.remaining_seconds == 0

        current = replace(sub, **changes)
        now = self.clock()
        due = confirmed or (current.expected_at is not None and current.expected_at <= now)
        should_send = due and not current.notified and not current.blocked and current.retry_at <= now
        if not changes and not should_send:
            return
        if await self.store.owner_version(sub.owner_id) != version:
            return
        if should_send:
            # Reserve the retry window before delivery, including after a data failure.
            changes["retry_at"] = now + 300
        if not await self.store.update_mastery_subscription(sub, **changes) or not should_send:
            return
        if await self.store.owner_version(sub.owner_id) != version:
            return

        reserved = replace(current, retry_at=changes["retry_at"])
        status = "已完成，请前往训练室领取。" if confirmed else "预计到时，请在游戏内确认。"
        text = (f"明日方舟 · {role.nickname}（{role.display_server}）\n"
                f"{training_title(reserved)}{status}")
        try:
            await asyncio.wait_for(self.send_private(reserved.private_umo, text), timeout=30)
        except Exception as exc:
            error = mastery_delivery_error(exc, "私信发送失败，请稍后重试。")
            await self.store.update_mastery_subscription(reserved, blocked=error.blocked,
                retry_at=0 if error.blocked else self.clock() + 300, last_error=str(error))
            return
        await self.store.update_mastery_subscription(reserved, notified=True, retry_at=0, last_error="")

    async def test_private(self, owner_id: str, private_umo: str, *, mastery: bool = False) -> None:
        if mastery:
            name, list_subscriptions, update = "专精", self.store.list_mastery_subscriptions, self.store.update_mastery_subscription
        else:
            name, list_subscriptions, update = "理智", self.store.list_sanity_subscriptions, self.store.update_sanity_subscription
        try:
            await asyncio.wait_for(self.send_private(private_umo, f"森空岛{name}提醒测试成功。已确认可以向你发送私信。"), timeout=30)
        except Exception as exc:
            fallback = "测试私信发送失败，请稍后重试。"
            if mastery:
                error = mastery_delivery_error(exc, fallback)
            else:
                error = exc if isinstance(exc, PrivateDeliveryError) else PrivateDeliveryError(fallback)
            for sub in await list_subscriptions(owner_id):
                await update(sub, blocked=error.blocked,
                    retry_at=0 if error.blocked else self.clock() + 300, last_error=str(error))
            raise error from None
        for sub in await list_subscriptions(owner_id):
            await update(sub, blocked=False, retry_at=0, last_error="")
