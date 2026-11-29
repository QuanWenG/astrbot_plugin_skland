"""Resolve the current chat's member list without treating group metadata as a roster."""
import asyncio
import logging
from collections import deque
from dataclasses import dataclass
from time import monotonic
from urllib.parse import quote
from weakref import WeakKeyDictionary

from . import qq_message


logger = logging.getLogger(__name__)
QQ_MEMBER_QPM = 60
_qq_member_requests = WeakKeyDictionary()


@dataclass
class QqRosterDiagnostics:
    source: str = ""
    list_result: str = "未请求"
    pages: int = 0
    listed_members: int = 0


def _field(item, name):
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _display_name(sender_id, *choices) -> str:
    for choice in choices:
        if isinstance(choice, str):
            name = choice.strip()
            if name and name != str(sender_id):
                return name
    return ""


def garrison_sender_name(event) -> str:
    sender = None
    if event.get_platform_name() == "aiocqhttp":
        sender = _field(getattr(event.message_obj, "raw_message", None), "sender")
    return _display_name(event.get_sender_id(), _field(sender, "nickname"), event.get_sender_name(), _field(sender, "card"))


def garrison_group_sender_id(event) -> str:
    group_id = str(event.get_group_id() or "").strip()
    if not group_id:
        return ""
    if event.get_platform_name() in qq_message.QQ_OFFICIAL_PLATFORMS:
        source = getattr(event.message_obj, "raw_message", None)
        reported_group = _field(source, "group_openid") or _field(source, "channel_id")
        if reported_group and reported_group != group_id:
            return ""
    return str(event.get_sender_id() or "").strip()


def _union_openid(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def garrison_sender_union_openid(event) -> str:
    if event.get_platform_name() not in qq_message.QQ_OFFICIAL_PLATFORMS:
        return ""
    source = getattr(event.message_obj, "raw_message", None)
    author = _field(source, "author")
    if isinstance(raw := _field(source, "raw_data"), dict):
        author = raw.get("author") or author
    sender_id = _field(author, "member_openid") or _field(author, "user_openid")
    if sender_id and sender_id != event.get_sender_id():
        return ""
    if identity := _union_openid(_field(author, "union_openid")):
        return identity
    get_extra = getattr(event, "get_extra", None)
    return _union_openid(get_extra("union_openid")) if callable(get_extra) else ""


def _member_names(members, group_id: str, count) -> dict[str, str] | None:
    if not isinstance(members, (list, tuple)):
        return None
    names = {}
    for member in members:
        member_group = _field(member, "group_id")
        if member_group is not None and str(member_group) != group_id:
            return None
        sender_id = _field(member, "user_id")
        if type(sender_id) not in (str, int) or not str(sender_id).strip():
            return None
        sender_id = str(sender_id)
        names[sender_id] = _display_name(sender_id, _field(member, "nickname"), _field(member, "card"))
    if count is not None and (not str(count).isdecimal() or int(count) != len(names)):
        return None
    return names


def _allow_qq_member_request(client) -> bool:
    history = _qq_member_requests.setdefault(client, deque())
    now = monotonic()
    while history and history[0] <= now - 60:
        history.popleft()
    if len(history) >= QQ_MEMBER_QPM:
        return False
    history.append(now)
    return True


def _qq_number(value) -> str:
    if type(value) is int and 0 <= value < 10**12:
        return str(value)
    if isinstance(value, str) and len(value) <= 12 and value.isascii() and value.isdecimal():
        return value
    return ""


def _qq_result(reason: str, status=None, code=None) -> str:
    parts = [reason]
    if status_number := _qq_number(status):
        parts.append(f"HTTP={status_number}")
    if code_number := _qq_number(code):
        parts.append(f"QQ={code_number}")
    return " ".join(parts)


def _qq_member_issue(issues, code=None, *, reason, status=None, diagnostics=None):
    if diagnostics is not None:
        diagnostics.list_result = _qq_result(reason, status, code)
    if issues is None:
        return
    code = _qq_number(code) or (_qq_number(status) if status != 200 else "")
    if code == "11253":
        reason = "QQ 群成员接口未开通访问权限（11253）"
    elif code:
        reason = f"QQ 群成员接口请求失败（错误码 {code}）"
    if reason not in issues:
        issues.append(reason)


async def _qq_group_member_names(
    client, group_id: str, *, issues=None, union_ids=None, diagnostics: QqRosterDiagnostics | None = None,
) -> dict[str, str] | None:
    route = qq_message._make_route("GET", "/v2/groups/{group_openid}/members", group_openid=quote(group_id, safe=""))
    http = client.api._http
    names = {}
    identities = {}
    cursors = set()
    cursor = ""
    while _allow_qq_member_request(client):
        status, page = await qq_message.qq_json_request(http, route, params={"cursor": cursor})
        code = page.get("code", 0) if isinstance(page, dict) else 0
        if status not in (None, 200) or code not in (0, "0"):
            _qq_member_issue(issues, code if code not in (0, "0") else None, reason="请求失败",
                             status=status, diagnostics=diagnostics)
            return None
        members, next_cursor = (page.get("members"), page.get("next_cursor")) if isinstance(page, dict) else (None, None)
        if not isinstance(members, list) or not isinstance(next_cursor, str):
            _qq_member_issue(issues, reason="响应缺少有效的 members 或 next_cursor",
                             status=status, diagnostics=diagnostics)
            return None
        if next_cursor in cursors:
            _qq_member_issue(issues, reason="分页游标重复", status=status, diagnostics=diagnostics)
            return None
        for member in members:
            openid = member.get("member_openid") if isinstance(member, dict) else None
            if not isinstance(openid, str) or not openid.strip():
                _qq_member_issue(issues, reason="成员缺少有效的 member_openid",
                                 status=status, diagnostics=diagnostics)
                return None
            if member.get("bot") is not True:
                names[openid] = _display_name(openid, member.get("username")) or names.get(openid, "")
                if identity := _union_openid(member.get("union_openid")):
                    if openid in identities and identities[openid] != identity:
                        _qq_member_issue(issues, reason="分页中的成员关联标识冲突",
                                         status=status, diagnostics=diagnostics)
                        return None
                    identities[openid] = identity
        if diagnostics is not None:
            diagnostics.pages += 1
            diagnostics.listed_members = len(names)
        if not next_cursor:
            if union_ids is not None:
                union_ids.update(identities)
            if diagnostics is not None:
                diagnostics.source = "QQ名单"
                diagnostics.list_result = _qq_result("成功", status)
            return names
        cursors.add(next_cursor)
        cursor = next_cursor
    _qq_member_issue(issues, reason="达到本地频率限制", diagnostics=diagnostics)
    return None


async def garrison_member_names(
    event, *, issues=None, union_ids=None, diagnostics: QqRosterDiagnostics | None = None,
) -> dict[str, str] | None:
    group_id = str(event.get_group_id() or "").strip()
    if not group_id:
        return None
    inbound = getattr(event.message_obj, "group", None)
    if str(_field(inbound, "group_id")) != group_id:
        inbound = None
    requesting_qq_list = False
    try:
        platform = event.get_platform_name()
        if platform in qq_message.QQ_OFFICIAL_PLATFORMS:
            source = getattr(event.message_obj, "raw_message", None)
            openid = _field(source, "group_openid")
            if openid and openid != group_id:
                _qq_member_issue(issues, reason="事件群标识与当前群不一致", diagnostics=diagnostics)
                return None
            if openid or not (_field(source, "channel_id") or _field(source, "guild_id")):
                requesting_qq_list = True
                names = await asyncio.wait_for(
                    _qq_group_member_names(event.bot, group_id, issues=issues, union_ids=union_ids,
                                           diagnostics=diagnostics), timeout=15,
                )
                requesting_qq_list = False
                if names is not None:
                    return names
            elif diagnostics is not None:
                diagnostics.list_result = "频道事件，未请求群名单"
        call_action = getattr(getattr(event, "bot", None), "call_action", None)
        if platform == "aiocqhttp" and callable(call_action):
            routing = {}
            self_id = getattr(event.message_obj, "self_id", None)
            if self_id:
                routing["self_id"] = self_id
            members = await asyncio.wait_for(call_action(
                "get_group_member_list", group_id=int(group_id) if group_id.isdecimal() else group_id, **routing,
            ), timeout=5)
            return _member_names(members, group_id, _field(inbound, "member_count"))
        get_group = getattr(event, "get_group", None)
        group = await asyncio.wait_for(get_group(group_id), timeout=5) if callable(get_group) else inbound
        if str(_field(group, "group_id")) == group_id:
            names = _member_names(_field(group, "members"), group_id, _field(group, "member_count"))
            if diagnostics is not None and names is not None:
                diagnostics.source = "适配器名单"
            return names
    except Exception as exc:
        code = qq_message._exception_code(exc)
        _qq_member_issue(issues, code, reason=f"群成员名单暂不可用（{type(exc).__name__}）",
                         status=getattr(exc, "status", None), diagnostics=diagnostics if requesting_qq_list else None)
        logger.warning("卫戍排行未取得完整群名单：%s", type(exc).__name__)
    return None
