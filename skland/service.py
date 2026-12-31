import asyncio
import logging
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from time import time
from typing import Any, TypeVar
from weakref import WeakValueDictionary

import httpx
from pydantic import TypeAdapter

from .api import SklandAPI, SklandLoginAPI
from .card_cache import ark_card_cache
from .exception import LoginException, RequestException, UnauthorizedException, RosterExportError, SklandError
from .ef_year import heybox
from .ef_year.battles import merge_records, monument_records, war_records
from .ef_year.report import story_of
from .ef_year.story import Story
from .models import Account, Character, GachaRecord
from .resourcesync import game_data
from .schemas import (
    CRED,
    EfGroupedGachaRecord,
    EndfieldPoolType,
    OperatorRoster,
    OperatorRosterQuery,
    RogueData,
    GarrisonHistory,
)
from .schemas.endfield.gacha.base import EfGachaContentPool
from .store import SklandStore
from .binding import AccountBindings, role_key, roles_from_apps
from .schemas import WarEchoesView, EfGachaView
from .gacha import group_endfield_records
from .garrison_ranking import GarrisonGroupMember, GarrisonRanking, GarrisonRankMetric
from .raw_roster import project_card
from .recruitment import RecruitmentPoolCache, box_potentials, calculate_recruitment, normalize_tags
from .schemas.arknights.recruitment import RecruitmentSnapshot, RecruitmentView
from .sanity import sanity_state

T = TypeVar("T")
ARKNIGHTS = "arknights"
ENDFIELD = "endfield"
ROLE_PROFILE_SCAN_INTERVAL = 10 * 60
ROLE_PROFILE_BATCH_SIZE = 20
ROLE_PROFILE_WAIT_TIMEOUT = 3
ROLE_PROFILE_REQUEST_TIMEOUT = 20
logger = logging.getLogger("astrbot")


def _ark_card_cache_subject(character: Character) -> str:
    return f"{character.account_id}:{character.app_code}:{character.channel_master_id}:{character.role_id or character.uid}:{character.uid}"


def _unique_arknights_roles(roles: list[Character]) -> list[Character]:
    unique = {}
    for role in sorted(roles, key=lambda r: (not r.isdefault, r.account_id or 0)):
        unique.setdefault((role.channel_master_id, role.uid), role)
    return list(unique.values())


def _arknights_role_profile(role: Character) -> dict[str, str]:
    return {"uid": role.uid, "server_id": role.channel_master_id, "nickname": role.nickname}


def _catalog_gaps(characters: list[Character]) -> list[str]:
    catalog = getattr(game_data.operator_catalog, "by_id", {})
    return sorted(
        {
            char_id
            for character in characters
            if (char_id := str(character.charId).strip())
            and (
                (entry := catalog.get(char_id)) is None
                or not str(getattr(entry, "profession", "")).strip()
            )
        }
    )


class SklandService:
    """Framework-independent application service for every command use case."""

    def __init__(self, store: SklandStore) -> None:
        self.store = store
        self.bindings = AccountBindings(store)
        self._recruitment_cache = RecruitmentPoolCache()
        self._garrison_group_locks = WeakValueDictionary()
        self._garrison_owner_locks = WeakValueDictionary()
        self._garrison_refresh_slots = asyncio.Semaphore(2)
        self._role_profile_tasks: dict[str, asyncio.Task[None]] = {}
        self._role_profile_slots = asyncio.Semaphore(2)
        self._role_profile_stopping = False

    async def recruitment_pool(self) -> RecruitmentSnapshot:
        return await self._recruitment_cache.get(SklandAPI.get_recruitment_pool)

    async def recruitment(
        self, owner_id: str, tags: str | Sequence[str], *, identity: int | None = None,
        include_all: bool = False,
    ) -> RecruitmentView:
        snapshot = await self.recruitment_pool()
        names = normalize_tags(tags, snapshot.pool)
        potentials, nickname, server_name = None, "", ""
        # Explicit role selection retains normal validation instead of silently
        # falling back to another role or a generic result for an invalid index.
        roles = await self.store.get_characters(owner_id, ARKNIGHTS)
        role = None
        if identity is not None:
            if type(identity) is not int or identity < 1 or identity > len(roles):
                raise ValueError("角色序号无效，请查看 /sk char")
            role = roles[identity - 1]
        else:
            role = next((item for item in roles if item.isdefault), None)
        if role is not None:
            try:
                account = await self.require_account(owner_id, role.account_id)
                raw = await self._with_refresh(account, lambda cred: SklandAPI.ark_card_raw(cred, role.uid))
                potentials = box_potentials(raw)
                nickname, server_name = role.nickname, role.display_server
            except (ValueError, RequestException, LoginException, UnauthorizedException) as exc:
                logger.warning("公招 BOX 暂时不可用，使用基础索引结果：%s", type(exc).__name__)
        return RecruitmentView(
            tags=names,
            groups=calculate_recruitment(snapshot.pool, names, potentials=potentials, include_all=include_all),
            fetched_at=snapshot.fetched_at, stale=snapshot.stale,
            nickname=nickname, server_name=server_name,
            box_available=potentials is not None, include_all=include_all,
        )

    async def _ensure_operator_catalog(self, characters: list[Character]) -> None:
        if (
            not game_data.operator_catalog.entries
            or not getattr(game_data, "variant_groups_checked", True)
        ):
            await game_data.load()

        gaps = _catalog_gaps(characters)
        if not gaps:
            return

        logger.warning(
            "森空岛返回了本地干员目录缺少的干员，强制刷新游戏数据：%s",
            ", ".join(gaps),
        )
        await game_data.load(force=True)
        gaps = _catalog_gaps(characters)
        if gaps:
            raise RequestException(
                "游戏数据目录仍缺少账号中的干员职业信息："
                f"{', '.join(gaps)}。请执行“资源更新 --data --force”后重试。"
            )

    async def bind(self, owner_id: str, secret: str) -> list[Character]:
        """Programmatic binding, using the same prepare/commit flow as commands."""
        async with self.bindings.exclusive(owner_id):
            prepared = await self.bindings.prepare(owner_id, secret)
            await self.bindings.commit(prepared)
            await ark_card_cache.invalidate_owner(owner_id)
            return await self.store.get_characters(owner_id)

    async def bind_scan_token(self, owner_id: str, token: str) -> list[Character]:
        return await self.bind(owner_id, token)

    async def unbind(self, owner_id: str, account_ids=None, *, expected_version=None) -> bool:
        deleted = await self.store.delete_account(owner_id, account_ids, expected_version=expected_version)
        await ark_card_cache.invalidate_owner(owner_id)
        return deleted

    async def require_account(self, owner_id: str, account_id: int | None = None) -> Account:
        account = await self.store.get_account(owner_id, account_id)
        if not account:
            raise ValueError("尚未绑定森空岛账号，请使用 /扫码绑定")
        return account

    async def sync_characters(self, owner_id: str) -> list[Character]:
        failures = []
        async with self.bindings.exclusive(owner_id):
            accounts = await self.store.list_accounts(owner_id)
            if not accounts:
                raise ValueError("尚未绑定森空岛账号，请使用 /扫码绑定")
            for account in accounts:
                try:
                    if not account.user_id:
                        account.user_id = await self._with_refresh(account, SklandAPI.get_user_ID)
                        await self.store.save_account(account)
                    version = await self.store.owner_version(owner_id)
                    apps = await self._with_refresh(account, SklandAPI.get_binding)
                    await self.store.replace_characters(owner_id, roles_from_apps(account, apps), account.id, expected_version=version)
                    await ark_card_cache.invalidate_owner(owner_id)
                except Exception as exc:
                    logger.warning("账号 %s 同步失败：%s", account.id, type(exc).__name__)
                    failures.append(f"账号 {account.id}: {exc}")
        if failures:
            raise RequestException("其他账号已独立同步；以下账号保留原角色：" + "；".join(failures))
        return await self.store.get_characters(owner_id)

    async def watch_role_profiles(self) -> None:
        self._role_profile_stopping = False
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                accounts = await self.store.due_role_profile_accounts(int(time()), limit=ROLE_PROFILE_BATCH_SIZE)
                by_owner: dict[str, list[int]] = {}
                for owner_id, account_id in accounts:
                    by_owner.setdefault(owner_id, []).append(account_id)
                await asyncio.gather(*(self._start_role_profile_refresh(owner, ids) for owner, ids in by_owner.items()))
            except Exception:
                logger.exception("角色昵称刷新扫描失败")
            await asyncio.sleep(max(0, started + ROLE_PROFILE_SCAN_INTERVAL - loop.time()))

    async def stop_role_profile_refresh(self) -> None:
        self._role_profile_stopping = True
        tasks = tuple(self._role_profile_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._role_profile_tasks.clear()

    def _start_role_profile_refresh(self, owner_id: str, account_ids: list[int] | None = None) -> asyncio.Task[None]:
        task = self._role_profile_tasks.get(owner_id)
        if task is None or task.done():
            task = asyncio.create_task(self._refresh_role_profiles(owner_id, account_ids))
            self._role_profile_tasks[owner_id] = task
        return task

    async def refresh_role_profiles_if_due(self, owner_id: str) -> None:
        if self._role_profile_stopping:
            return
        task = self._start_role_profile_refresh(owner_id)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=ROLE_PROFILE_WAIT_TIMEOUT)
        except asyncio.TimeoutError:
            pass

    async def _refresh_role_profiles(self, owner_id: str, account_ids: list[int] | None) -> None:
        try:
            if account_ids is None:
                due = await self.store.due_role_profile_accounts(int(time()), owner_id=owner_id)
                account_ids = [account_id for _, account_id in due]
            if not account_ids:
                return
            async with self._role_profile_slots:
                for account_id in account_ids:
                    if self.bindings.is_busy(owner_id):
                        break
                    try:
                        await self._refresh_role_profile_account(owner_id, account_id)
                    except Exception as exc:
                        logger.warning("账号 %s 角色昵称刷新未保存：%s", account_id, type(exc).__name__)
        except Exception as exc:
            logger.warning("角色昵称刷新未完成：%s", type(exc).__name__)
        finally:
            self._role_profile_tasks.pop(owner_id, None)

    async def _refresh_role_profile_account(self, owner_id: str, account_id: int) -> None:
        target = await self.store.get_due_role_profile_account(owner_id, account_id, int(time()))
        if target is None:
            return
        account, version, scheduled_at = target
        nicknames = {}
        try:
            apps = await asyncio.wait_for(self._with_refresh(account, SklandAPI.get_binding), ROLE_PROFILE_REQUEST_TIMEOUT)
            roles = roles_from_apps(account, apps)
            if len({role_key(role) for role in roles}) != len(roles):
                raise ValueError("接口返回了重复角色")
            nicknames = {role_key(role): role.nickname for role in roles if role.is_available}
        except Exception as exc:
            logger.warning("账号 %s 获取角色昵称失败：%s", account_id, type(exc).__name__)
        if self.bindings.is_busy(owner_id):
            return
        changed = await self.store.apply_role_profile_check(owner_id, account_id, nicknames,
            expected_version=version, expected_check_at=scheduled_at, now=int(time()))
        if changed:
            await ark_card_cache.invalidate_owner(owner_id)
            logger.info("账号 %s 已更新角色昵称", account_id)

    async def arknights_role_profiles(self, owner_ids: list[str]) -> dict:
        by_owner = await self.store.get_arknights_characters_by_owner(owner_ids)
        return {"schema_version": 1, "roles_by_owner": {
            owner_id: [_arknights_role_profile(role) for role in _unique_arknights_roles(roles)]
            for owner_id, roles in by_owner.items()
        }}

    async def require_character(
        self, owner_id: str, game: str, identity: str | None = None
    ) -> Character:
        chars = await self.store.get_characters(owner_id, game)
        if identity:
            if isinstance(identity, int):
                if identity < 1 or identity > len(chars):
                    raise ValueError("角色序号无效，请查看 /sk char")
                return chars[identity - 1]
            ids = [c for c in chars if identity in {c.uid, c.role_id}]
            chars = ids or [c for c in chars if identity == c.nickname]
            if len(chars) == 1:
                return chars[0]
            raise ValueError("角色标识不唯一或不存在，请使用 -r 序号")
        if not chars:
            raise ValueError(f"未找到 {game} 角色，请先使用 角色更新")
        selected = next((c for c in chars if c.isdefault), None)
        if selected is None:
            raise ValueError("尚未设置默认角色，请查看 /sk char 并使用 char set 切换")
        return selected

    async def card(
        self, owner_id: str, game: str, identity: str | None = None
    ) -> tuple[Character, Any]:
        char = await self.require_character(owner_id, game, identity)
        return char, await self._card_for_character(char)

    async def ark_avatar(self, char: Character) -> str:
        """A missing avatar must not prevent displaying saved records."""
        try:
            cached = await ark_card_cache.peek(char.owner_id, _ark_card_cache_subject(char))
            if cached is not None:
                return cached.status.avatar.url
            account = await self.require_account(char.owner_id, char.account_id)
            return await self._with_refresh(account, lambda cred: SklandAPI.ark_avatar(cred, char.uid))
        except Exception as exc:
            logger.debug("角色头像不可用：%s", type(exc).__name__)
            return ""

    async def _card_for_character(self, char: Character):
        owner_id, game = char.owner_id, char.app_code
        account = await self.require_account(owner_id, char.account_id)
        if game == ARKNIGHTS:
            card = await ark_card_cache.get(
                owner_id,
                _ark_card_cache_subject(char),
                lambda: self._with_refresh(
                    account, lambda cred: SklandAPI.ark_card(cred, char.uid)
                ),
            )
        else:
            card = await self._with_refresh(
                account,
                lambda cred: SklandAPI.endfield_card(cred, account.user_id or "", char),
            )
        return card

    async def arknights_reminder_card(self, character: Character) -> dict:
        """Read the shared Arknights reminder data with the role's own account."""
        if character.app_code != ARKNIGHTS:
            raise ValueError("专精提醒仅支持明日方舟")
        account = await self.require_account(character.owner_id, character.account_id)
        return await self._with_refresh(account, lambda cred: SklandAPI.ark_card_raw(cred, character.uid))

    async def sanity(self, character: Character, *, now: float):
        """Fetch a fresh snapshot without the card display cache or rendering."""
        account = await self.require_account(character.owner_id, character.account_id)
        if character.app_code == ARKNIGHTS:
            card = await self._with_refresh(account, lambda cred: SklandAPI.ark_card(cred, character.uid))
        elif character.app_code == ENDFIELD:
            card = await self._with_refresh(account, lambda cred: SklandAPI.endfield_card(cred, account.user_id or "", character))
        else:
            raise ValueError("不支持的游戏")
        return sanity_state(character.app_code, card, now=now)

    async def operator_roster(
        self,
        owner_id: str,
        *,
        identity: int | None = None,
        character: Character | None = None,
        filters: tuple[str, ...] = (),
        options: dict[str, str] | None = None,
    ) -> OperatorRoster:
        if character is not None:
            if character.owner_id != owner_id or character.app_code != ARKNIGHTS:
                raise ValueError("角色归属不匹配")
            card = await self._card_for_character(character)
        else:
            _, card = await self.card(owner_id, ARKNIGHTS, identity)
        await self._ensure_operator_catalog(card.chars)
        query = OperatorRosterQuery.from_input(
            game_data.operator_catalog, filters=filters, **(options or {})
        )
        return OperatorRoster.build(
            status=card.status,
            catalog=game_data.operator_catalog,
            characters=card.chars,
            query=query,
            equipment_map=card.equipmentInfoMap,
        )

    async def operator_rosters(
        self,
        owner_id: str,
        *,
        allow_empty: bool = False,
    ) -> list[tuple[Character, OperatorRoster]]:
        """Build a complete roster for every bound Arknights role."""
        roles = await self.store.get_characters(owner_id, ARKNIGHTS)
        if not roles:
            if allow_empty:
                return []
            raise ValueError(f"未找到 {ARKNIGHTS} 角色，请先使用 角色更新")
        role_cards: list[tuple[Character, Any]] = []
        all_characters: list[Any] = []
        for role in _unique_arknights_roles(roles):
            account = await self.require_account(owner_id, role.account_id)
            card = await ark_card_cache.get(
                owner_id,
                _ark_card_cache_subject(role),
                lambda current=role: self._with_refresh(
                    account,
                    lambda cred: SklandAPI.ark_card(cred, current.uid),
                ),
            )
            role_cards.append((role, card))
            all_characters.extend(card.chars)

        await self._ensure_operator_catalog(all_characters)
        query = OperatorRosterQuery.from_input(game_data.operator_catalog)
        return [
            (
                role,
                OperatorRoster.build(
                    status=card.status,
                    catalog=game_data.operator_catalog,
                    characters=card.chars,
                    query=query,
                    equipment_map=card.equipmentInfoMap,
                ),
            )
            for role, card in role_cards
        ]

    async def raw_operator_rosters(self, owner_id: str, *, allow_empty: bool = False) -> dict:
        """An atomic projection of committed roles, independent of game resources."""
        try:
            version = await self.store.owner_version(owner_id)
            roles = await self.store.get_characters(owner_id, ARKNIGHTS)
            if not roles and not allow_empty:
                raise RosterExportError("not_bound", "当前没有可用的明日方舟角色。")
            rows = []
            for role in _unique_arknights_roles(roles):
                account = await self.require_account(owner_id, role.account_id)
                data = await self._with_refresh(account, lambda cred, r=role: SklandAPI.ark_card_raw(cred, r.uid))
                # Explicit projection excludes credentials and unrelated account data.
                rows.append({
                    "role": {**_arknights_role_profile(role), "server_name": role.display_server},
                    **project_card(data),
                })
            if await self.store.owner_version(owner_id) != version:
                raise RosterExportError("binding_changed", "账号或角色在取数期间发生变化，请重试。")
            return json.loads(json.dumps({
                "schema_version": 1, "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "binding_revision": version, "complete_role_set": True, "roles": rows,
            }))
        except RosterExportError:
            raise
        except (UnauthorizedException, LoginException) as exc:
            raise RosterExportError("auth_failed", "森空岛认证失效，请重新绑定。") from exc
        except RequestException as exc:
            code = "auth_failed" if "cred 已失效" in str(exc) or "刷新后的账号身份" in str(exc) else "network_failed"
            raise RosterExportError(code, "森空岛认证失效，请重新绑定。" if code == "auth_failed" else "森空岛请求失败，请稍后重试。") from exc
        except ValueError as exc:
            if "尚未绑定" in str(exc):
                raise RosterExportError("not_bound", "森空岛账号不可用，请检查绑定。") from exc
            logger.error("Raw roster validation failed: %s", type(exc).__name__)
            raise RosterExportError("invalid_response", "森空岛返回的干员数据格式无效。") from exc
        except Exception as exc:
            logger.error("Raw roster export failed: %s", type(exc).__name__)
            raise RosterExportError("invalid_response", "森空岛原始干员数据获取异常，请检查日志。") from exc

    async def sign(
        self,
        owner_id: str,
        game: str,
        *,
        all_roles: bool = False,
        identity: str | None = None,
    ) -> list[tuple[Character, str]]:
        chars = await self.store.get_characters(owner_id, game)
        if identity or not all_roles:
            chars = [await self.require_character(owner_id, game, identity)]
        if not chars:
            raise ValueError(f"未找到 {game} 角色，请先使用 角色更新")
        results = []
        for char in chars:
            try:
                account = await self.require_account(owner_id, char.account_id)
                if game == ARKNIGHTS:
                    value = await self._with_refresh(
                        account,
                        lambda cred, c=char: SklandAPI.ark_sign(
                            cred, c.uid, c.channel_master_id
                        ),
                    )
                    awards = "、".join(
                        f"{award.resource.name} x{award.count}"
                        for award in value.awards
                    )
                else:
                    if not char.role_id:
                        raise ValueError("终末地角色缺少 roleId")
                    value = await self._with_refresh(
                        account,
                        lambda cred, c=char: SklandAPI.endfield_sign(
                            cred, c.role_id or "", c.channel_master_id
                        ),
                    )
                    awards = value.award_summary
                text = f"✅ {awards or '签到成功'}"
            except (RequestException, LoginException, UnauthorizedException, ValueError) as exc:
                text = f"❌ {exc}"
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            await self.store.save_sign_result(game, owner_id, char.nickname, text, now, character_id=char.id)
            results.append((char, text))
        return results

    async def sign_all_accounts(self, game: str) -> list[tuple[str, Character, str]]:
        output = []
        seen = set()
        for account in await self.store.list_accounts():
            if account.owner_id in seen:
                continue
            seen.add(account.owner_id)
            try:
                output.extend(
                    (account.owner_id, char, text)
                    for char, text in await self.sign(
                        account.owner_id, game, all_roles=True
                    )
                )
            except Exception as exc:
                output.append(
                    (
                        account.owner_id,
                        Character(account.owner_id, "", None, game, "", "未知角色"),
                        f"❌ {exc}",
                    )
                )
        return output

    async def rogue(
        self, owner_id: str, topic: str | None = None, identity: int | None = None
    ) -> tuple[Character, RogueData]:
        char = await self.require_character(owner_id, ARKNIGHTS, identity)
        account = await self.require_account(owner_id, char.account_id)
        topic_map = {
            "傀影": "rogue_1",
            "水月": "rogue_2",
            "萨米": "rogue_3",
            "萨卡兹": "rogue_4",
            "界园": "rogue_5",
            "黑流树海": "rogue_6",
        }
        topic_id = topic_map.get(topic or "", topic or "")
        data = await self._with_refresh(
            account,
            lambda cred: SklandAPI.get_rogue(
                CRED(cred=cred.cred, token=cred.token, userId=account.user_id),
                char.uid,
                topic_id,
            ),
        )
        await self.store.save_rogue_cache(owner_id, data.model_dump(mode="json"))
        return char, data

    async def rogue_detail(self, owner_id: str) -> RogueData:
        payload = await self.store.get_rogue_cache(owner_id)
        if not payload:
            raise ValueError("暂无肉鸽战绩缓存，请先查询一次肉鸽战绩")
        return TypeAdapter(RogueData).validate_python(payload)

    async def garrison_history(
        self, owner_id: str, identity: int | None = None, *, group: GarrisonGroupMember | None = None,
    ) -> tuple[Character, GarrisonHistory]:
        lock = self._garrison_owner_locks.setdefault(owner_id, asyncio.Lock())
        async with lock:
            char = await self.require_character(owner_id, ARKNIGHTS, identity)
            account = await self.require_account(owner_id, char.account_id)
            return char, await self._sync_garrison_role(char, account, group=group)

    async def garrison_view(self, role: Character, history: GarrisonHistory, *,
                            index: int | None, favored: bool = False):
        """Single-match detail or career. Extra presentation data is best effort."""
        from .garrison import ordered_garrison_records
        from .schemas.arknights.garrison import GARRISON_SEASON
        from .schemas.arknights.garrison_detail import (
            GarrisonCareer, GarrisonData, GarrisonMatchStats, GarrisonPlayer, GarrisonResource,
            GarrisonResources, GarrisonTeammate, GarrisonVersion, GarrisonView,
        )

        ordered = ordered_garrison_records(history, favored)
        if index is not None and not 1 <= index <= len(ordered):
            label = "收藏战绩" if favored else "已归档战绩"
            raise ValueError(f"{label}编号超出范围，共 {len(ordered)} 局")
        selected = ordered[index - 1] if index is not None else None
        activity = (selected.activityId if selected else None) or GARRISON_SEASON
        account = await self.require_account(role.owner_id, role.account_id)
        try:
            resources = await SklandAPI.garrison_resources(
                CRED(account.cred, account.cred_token, account.user_id), activity)
            resources.current_resource(activity)
        except (RequestException, ValueError):
            resources = GarrisonResources(resources=[GarrisonResource(versionInfo=GarrisonVersion(
                activityId=activity, versionId=(selected.versionId if selected else None) or "unknown",
                seasonName="卫戍协议"))])

        async def teammate(peer, match):
            stats = GarrisonMatchStats.from_record(match)
            view = GarrisonTeammate.from_match(peer.nickname, resources.for_version(
                match.versionId, match.activityId), match.bandId, None, stats.bond_layers)
            # An optional portrait must never refresh another account's credentials.
            try:
                source = await self.require_account(peer.owner_id, peer.account_id)
                view.avatar_url = await SklandAPI.ark_avatar(
                    CRED(source.cred, source.cred_token, source.user_id), peer.uid)
            except Exception as exc:
                logger.debug("卫戍队友头像不可用：%s", type(exc).__name__)
            return view

        peers = await self.store.garrison_teammates(role, selected) if selected and selected.joint_scene_id else []
        teammates = await asyncio.gather(*(teammate(peer, match) for peer, match in peers))
        try:
            career = GarrisonCareer.model_validate({k: v for k, v in history.career.items() if v is not None})
        except ValueError:
            career = GarrisonCareer.model_validate({k: v for k, v in history.career.items()
                                                     if k.startswith("total") and type(v) is int})
        try:
            player = GarrisonPlayer.model_validate({k: v for k, v in history.player.items() if v is not None})
        except ValueError:
            player = GarrisonPlayer()
        player.name = player.name or role.nickname
        player.level = player.level or role.level or 0
        data = GarrisonData(history=history.model_copy(update={"records": ordered_garrison_records(history)}),
                            career=career, gameUserInfo=player)
        return GarrisonView.from_data(
            data, resources, uid=role.uid, server_name=role.display_server, channel_master_id=role.channel_master_id,
            activity_id=activity, record_index=index, favored=favored, teammates=teammates,
            archived_stats=[GarrisonMatchStats.from_record(record) for record in history.records],
        )

    async def _sync_garrison_role(
        self, role: Character, account: Account, *, group: GarrisonGroupMember | None = None,
        refresh_scope: tuple[str, str] | None = None,
    ) -> GarrisonHistory:
        history = await self._with_refresh(account, lambda cred: SklandAPI.garrison_history(cred, role.uid))
        return await self.store.merge_garrison_history(role.owner_id, role.id, history, group=group, refresh_scope=refresh_scope)

    async def _refresh_garrison_owner(self, platform_id: str, group_id: str, owner_id: str) -> None:
        lock = self._garrison_owner_locks.setdefault(owner_id, asyncio.Lock())
        async with lock, self._garrison_refresh_slots:
            for role in await self.store.get_characters(owner_id, ARKNIGHTS):
                account = await self.store.garrison_refresh_account(platform_id, group_id, role)
                if account is None:
                    continue
                try:
                    await asyncio.wait_for(
                        self._sync_garrison_role(role, account, refresh_scope=(platform_id, group_id)), timeout=180,
                    )
                except Exception as exc:
                    logger.warning("卫戍排行单个角色刷新失败，保留已有档案：%s", type(exc).__name__)

    async def group_garrison_ranking(
        self, platform_id: str, group_id: str, members: dict[str, str] | None, *, limit: int, requester: str, personal: bool,
        force: bool = False, refresh: bool = True, metric: GarrisonRankMetric = GarrisonRankMetric.TROPHIES,
        recorded_only: bool = False, strategy_id: str | None = None, bond_id: str | None = None,
    ) -> GarrisonRanking:
        if not platform_id or not group_id:
            raise ValueError("请在群聊中使用卫戍协议排行")
        if not 1 <= limit <= 30:
            raise ValueError("排行人数必须在 1–30 之间")
        lock = self._garrison_group_locks.setdefault((platform_id, group_id), asyncio.Lock())
        async with lock:
            owners = await self.store.claim_garrison_refresh(platform_id, group_id, members,
                force=force, recorded_only=recorded_only) if refresh else []
            tasks = [asyncio.create_task(self._refresh_garrison_owner(platform_id, group_id, owner)) for owner in owners]
            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            return await self.store.garrison_ranking(platform_id, group_id, members,
                limit=limit, personal_owner=requester, pin_personal=not personal, metric=metric,
                recorded_only=recorded_only, strategy_id=strategy_id, bond_id=bond_id)

    async def arknights_gacha(
        self, owner_id: str, identity: int | None = None
    ) -> tuple[Character, list[GachaRecord], int]:
        if not game_data.gacha_table:
            await game_data.load()
        char = await self.require_character(owner_id, ARKNIGHTS, identity)
        account = await self.require_account(owner_id, char.account_id)
        token = self._require_access_token(account)
        grant = await SklandLoginAPI.get_grant_code(token, 1)
        role_token = await SklandLoginAPI.get_role_token_by_uid(char.uid, grant)
        cookie = await SklandLoginAPI.get_ak_cookie(role_token)
        categories = await SklandAPI.get_gacha_categories(
            char.uid, role_token, token, cookie
        )
        fetched = []
        async with httpx.AsyncClient() as client:
            for category in categories:
                page = await SklandAPI.get_gacha_history(
                    char.uid, role_token, token, cookie, category.id, client=client
                )
                seen = set()
                while page and page.gacha_list:
                    fetched.extend(page.gacha_list)
                    cursor = (page.next_ts, page.next_pos)
                    if not page.hasMore or cursor in seen:
                        break
                    seen.add(cursor)
                    page = await SklandAPI.get_gacha_history(
                        char.uid,
                        role_token,
                        token,
                        cookie,
                        category.id,
                        gachaTs=page.next_ts,
                        pos=page.next_pos,
                        client=client,
                    )
        records = [
            GachaRecord(
                owner_id,
                char.uid,
                ARKNIGHTS,
                "char",
                item.poolId,
                item.poolName,
                item.charId,
                item.charName,
                item.rarity,
                item.isNew,
                False,
                item.gacha_ts_sec,
                item.pos,
                character_id=char.id,
            )
            for item in fetched
        ]
        added = await self.store.save_gacha_records(records)
        return (
            char,
            await self.store.get_gacha_records(owner_id, char.uid, ARKNIGHTS, character_id=char.id),
            added,
        )

    async def endfield_gacha(
        self, owner_id: str, *, update: bool = True, identity: int | None = None
    ) -> tuple[Character, list[GachaRecord], int]:
        char = await self.require_character(owner_id, ENDFIELD, identity)
        account = await self.require_account(owner_id, char.account_id)
        added = await self._sync_endfield_gacha(char, account) if update else 0
        cached = await self.store.get_gacha_records(owner_id, char.uid, ENDFIELD, character_id=char.id)
        return char, cached, added

    async def _sync_endfield_gacha(
        self, char: Character, account: Account, *, characters_only: bool = False,
    ) -> int:
        token = self._require_access_token(account)
        grant = await SklandLoginAPI.get_grant_code(token, 1)
        role_token = await SklandLoginAPI.get_role_token_by_uid(char.uid, grant)
        batches = await asyncio.gather(
            *(self._all_ef_records(pool, char, role_token) for pool in EndfieldPoolType
              if not characters_only or pool != EndfieldPoolType.WEAPON)
        )
        records = [
            GachaRecord(
                char.owner_id,
                char.uid,
                ENDFIELD,
                item.item_type,
                item.poolId,
                item.poolName,
                item.item_id,
                item.item_name,
                item.rarity,
                item.isNew,
                item.is_free_pull,
                item.gacha_ts_sec,
                item.seq_id_int,
                character_id=char.id,
                pool_version=item.poolVersion,
            )
            for batch in batches
            for item in batch
        ]
        return await self.store.save_gacha_records(records)

    async def import_endfield_year(self, owner_id: str, number: str, *, identity: int | None = None) -> int:
        char = await self.require_character(owner_id, ENDFIELD, identity)
        if not char.role_id:
            raise ValueError("账号身份尚未同步，请执行 /sk char update")
        pools = await heybox.fetch(number, char.role_id)
        records = await self.store.get_gacha_records(owner_id, char.uid, ENDFIELD, character_id=char.id)
        extra, skipped = heybox.supplement(char, pools, records)
        if skipped:
            raise ValueError("小黑盒与官方历史有冲突或缺少时间，请更新记录后重试。原数据未修改")
        await self.store.save_ef_year_source(char, "heybox", pools)
        return len(extra)

    async def endfield_year(self, owner_id: str, *, identity: int | None = None) -> Story:
        """Resolve the role once, even if the default changes while collecting the report."""
        char = await self.require_character(owner_id, ENDFIELD, identity)
        account = await self.require_account(owner_id, char.account_id)
        if not account.user_id or not char.role_id:
            raise ValueError("账号身份尚未同步，请执行 /sk char update")
        card = await self._with_refresh(account, lambda cred: SklandAPI.endfield_card(
            cred, account.user_id, char, year_report=True))
        if card.base.roleId != char.role_id:
            raise ValueError("森空岛返回的终末地角色不匹配，请执行 /sk char update")
        sources = await self.store.ef_year_sources(char)
        params = dict(user_id=account.user_id, role_id=char.role_id, server_id=char.channel_master_id)
        notices = []
        unavailable = (SklandError, httpx.HTTPError, ValueError, KeyError, TypeError, asyncio.TimeoutError)
        try:
            await asyncio.wait_for(self._sync_endfield_gacha(char, account, characters_only=True), 30)
        except unavailable:
            notices.append("抽卡未同步，仅统计本地记录")
        records = await self.store.get_gacha_records(owner_id, char.uid, ENDFIELD, character_id=char.id)

        if "heybox" in sources:
            extra, skipped = heybox.supplement(char, sources["heybox"], records)
            records.extend(extra)
            if skipped:
                notices.append(f"{skipped} 个卡池无法核对，仅使用官方历史")

        # Keep authenticated requests sequential so a credential refresh cannot race another.
        async def battles(key, label, fetch, project, fallback=None):
            cached = sources.get(key, {})
            try:
                data = await asyncio.wait_for(self._with_refresh(account, lambda cred: fetch(cred, **params)), 20)
                current = project(data)
            except unavailable:
                if not fallback:
                    notices.append(label + ("使用缓存" if cached else "阵容暂缺"))
                current = {}
            else:
                if key == "monuments" and not card.indieHard.indieHardGroups:
                    card.indieHard = data
                if not current and cached and not fallback:
                    notices.append(label + "使用缓存")
            merged = merge_records(current, fallback or {}, cached)
            if merged != cached:
                await self.store.save_ef_year_source(char, key, merged)
            return merged

        war = await battles("war", "战争回响", SklandAPI.endfield_war_echoes, war_records)
        hard = await battles("monuments", "影拓丰碑", SklandAPI.endfield_indie_hard, monument_records,
                             monument_records(card.indieHard))
        return story_of(card, records, war | hard, notices=tuple(notices))

    async def endfield_history_view(self, owner_id: str, *, identity=None, begin=None, limit=None) -> EfGachaView:
        char = await self.require_character(owner_id, ENDFIELD, identity)
        notice, is_cached, added = "", False, 0
        try:
            char, records, added = await self.endfield_gacha(owner_id, identity=identity, update=True)
        except (RequestException, LoginException, UnauthorizedException, ValueError, httpx.HTTPError) as exc:
            records = await self.store.get_gacha_records(owner_id, char.uid, ENDFIELD, character_id=char.id)
            if not records:
                raise RequestException(f"抽卡同步失败且暂无缓存：{exc}") from exc
            notice = "同步失败，本次展示本地缓存；请稍后重试或更新账号凭证"
            is_cached = True
        grouped = group_endfield_records(records)
        await self.enrich_endfield_pools(grouped, char)
        avatar = ""
        try:
            _, card = await self.card(owner_id, ENDFIELD, identity)
            avatar = card.base.avatarUrl
        except Exception as exc:
            logger.warning("终末地头像读取失败：%s", type(exc).__name__)
        return EfGachaView.from_record(grouped, nickname=char.nickname, role_id=char.role_id or char.uid,
            server_name=char.display_server, avatar_url=avatar, new_count=added, is_cached=is_cached,
            notice=notice, begin=begin, limit=limit)

    async def war_echoes(self, owner_id: str, *, identity=None, season_id=None, week_id=None) -> WarEchoesView:
        char = await self.require_character(owner_id, ENDFIELD, identity)
        account = await self.require_account(owner_id, char.account_id)
        if not account.user_id:
            raise ValueError("账号身份尚未同步，请执行 /sk char update")

        async def fetch(season):
            return await self._with_refresh(account, lambda cred: SklandAPI.endfield_war_echoes(
                cred, user_id=account.user_id, role_id=char.role_id or char.uid,
                server_id=char.channel_master_id, season_id=season))

        data = await fetch(None if season_id is not None and season_id < 0 else season_id)
        if season_id is not None and season_id < 0:
            season_id = data.select_season(season_id).id
            data = await fetch(season_id)
        avatar = ""
        try:
            _, card = await self.card(owner_id, ENDFIELD, identity)
            avatar = card.base.avatarUrl
        except Exception as exc:
            logger.warning("战争回响头像读取失败：%s", type(exc).__name__)
        return WarEchoesView.from_data(data, season_id=season_id, week_id=week_id, nickname=char.nickname,
            role_id=char.role_id or char.uid, server_name=char.display_server, avatar_url=avatar)

    async def import_heybox(self, owner_id: str, url: str, identity: int | None = None) -> tuple[int, int]:
        if not game_data.gacha_table:
            await game_data.load()
        char = await self.require_character(owner_id, ARKNIGHTS, identity)
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(url)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RequestException(f"小黑盒记录下载失败：{exc}") from exc
        if str(payload.get("info", {}).get("uid")) != char.uid:
            raise ValueError("导入的抽卡记录与当前默认角色不匹配")
        records = []
        unknown = set()
        for timestamp, group in payload.get("data", {}).items():
            gacha_ts = int(timestamp)
            pool_name = group.get("p", "未知寻访")
            pool_id = game_data.pool_id(pool_name, gacha_ts)
            if pool_id == "NORM_1_0_1":
                pool_name = "未知寻访"
            for pos, item in enumerate(group.get("c", [])):
                char_name = "麒麟R夜刀" if str(item[0]) == "麒麟X夜刀" else str(item[0])
                char_id = game_data.char_id(char_name)
                if not char_id:
                    unknown.add(char_name)
                    continue
                records.append(
                    GachaRecord(
                        owner_id,
                        char.uid,
                        ARKNIGHTS,
                        "char",
                        pool_id,
                        pool_name,
                        char_id,
                        char_name,
                        int(item[1]),
                        bool(item[2]),
                        False,
                        gacha_ts,
                        pos,
                        character_id=char.id,
                    )
                )
        if unknown:
            raise ValueError("存在未识别干员，未导入任何记录，请先更新资源：" + "、".join(sorted(unknown)[:10]))
        return len(records), await self.store.save_gacha_records(records)

    async def enrich_endfield_pools(
        self, grouped: EfGroupedGachaRecord, char: Character
    ) -> None:
        pools = grouped.special_pools + grouped.rerun_pools + grouped.joint_pools + grouped.weapon_pools

        async def hydrate(pool) -> None:
            try:
                raw = game_data.ef_pool_table.get(pool.pool_id)
                if raw:
                    content_pool = EfGachaContentPool(**raw)
                else:
                    response = await SklandAPI.get_ef_gacha_content(
                        pool.pool_id, char.channel_master_id
                    )
                    content_pool = response.pool
                pool.up_six_chars = content_pool.up_six_char_ids
                pool.up6_img = content_pool.up6_image or content_pool.rotate_image
                pool.up6_name = content_pool.up_six_display_name
            except Exception as exc:
                logger.warning(
                    "获取终末地卡池 %s 的 UP 信息失败：%s", pool.pool_id, exc
                )

        await asyncio.gather(*(hydrate(pool) for pool in pools))

    async def _all_ef_records(
        self, pool_type, char: Character, token: str
    ) -> list[Any]:
        records = []
        page = await SklandAPI.get_ef_gacha_history(
            pool_type, char.channel_master_id, token
        )
        previous = None
        while True:
            if page is None:
                raise RequestException("终末地抽卡分页数据不完整")
            records.extend(page.gacha_list)
            cursor = page.next_seq
            if not page.hasMore:
                break
            if not cursor or not cursor.isdecimal() or (previous is not None and int(cursor) >= previous):
                raise RequestException("抽卡记录翻页游标缺失或重复，无法确认历史完整性，请稍后重试")
            previous = int(cursor)
            page = await SklandAPI.get_ef_gacha_history(
                pool_type, char.channel_master_id, token, seq_id=cursor
            )
        return records

    @staticmethod
    def _require_access_token(account: Account) -> str:
        if not account.access_token:
            raise ValueError(
                "抽卡查询需要 24 位 token，请用 森空岛绑定 <token> 更新绑定"
            )
        return account.access_token

    async def _with_refresh(
        self, account: Account, request: Callable[[CRED], Awaitable[T]]
    ) -> T:
        def cred() -> CRED:
            return CRED(account.cred, account.cred_token, account.user_id)

        token_refreshed = credentials_regenerated = False
        while True:
            try:
                return await request(cred())
            except UnauthorizedException:
                if credentials_regenerated:
                    raise UnauthorizedException("更新认证后仍未通过验证，请重新扫码绑定。") from None
                if not token_refreshed:
                    token_refreshed = True
                    try:
                        token = await SklandLoginAPI.refresh_token(account.cred)
                    except (LoginException, UnauthorizedException):
                        # The cred itself expired; fall through to the saved
                        # login token instead of repeatedly refreshing it.
                        pass
                    else:
                        candidate = replace(account, cred_token=token)
                        await self.store.save_refreshed_credentials(candidate, (account.cred, account.cred_token))
                        account.cred_token = token
                        continue
            except LoginException:
                if credentials_regenerated:
                    raise LoginException("更新登录后仍未通过验证，请重新扫码绑定。") from None
            if not account.access_token:
                raise RequestException("cred 已失效且未保存 token，无法自动刷新；请重新扫码绑定。")
            grant = await SklandLoginAPI.get_grant_code(account.access_token, 0)
            new_cred = await SklandLoginAPI.get_cred(grant)
            if not new_cred.userId:
                new_cred.userId = await SklandAPI.get_user_ID(new_cred)
            if not new_cred.userId:
                raise RequestException("无法确认刷新后的账号身份，请重新扫码绑定。")
            new_cred.userId = str(new_cred.userId)
            if account.user_id and new_cred.userId and account.user_id != new_cred.userId:
                raise RequestException("刷新后的账号身份不一致，请重新绑定")
            candidate = replace(account, cred=new_cred.cred, cred_token=new_cred.token,
                                user_id=new_cred.userId or account.user_id)
            await self.store.save_refreshed_credentials(candidate, (account.cred, account.cred_token))
            account.cred, account.cred_token, account.user_id = candidate.cred, candidate.cred_token, candidate.user_id
            credentials_regenerated = True
