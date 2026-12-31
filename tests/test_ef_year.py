from dataclasses import replace
from datetime import date, datetime
from io import BytesIO
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from plugin_harness import At, Event, make_plugin, run, texts
from test_service_port import endfield_account

from skland.api import SklandAPI, SklandLoginAPI
from skland.ef_year import font_cache, heybox, pulls, render
from skland.ef_year.battles import merge_records, monument_records, war_records
from skland.ef_year.models import Monuments, YearCard, index
from skland.ef_year.render import _road
from skland.ef_year.report import story_of
from skland.ef_year.story import CN, END, START, day_of, days_since, this_year
from skland.exception import RequestException
from skland.models import GachaRecord
from skland.schemas import CRED
from skland.schemas.endfield.gacha.base import EfCharGachaInfo, EndfieldPoolType
from skland.schemas.endfield.war_echoes import WarEchoes
from skland.service import SklandService
from skland.store import SklandStore


def ts(month=1, day=22):
    return int(datetime(2026, month, day, tzinfo=CN).timestamp())


def operator(name, code, stamp, level=90):
    return dict(ownTs=str(stamp), level=level,
                charData=dict(id=code, name=name, illustrationUrl="https://web.hycdn.cn/" + code,
                              rarity=dict(key="rarity_6"), skills=[dict(id="atk")],
                              abilityTalents=[dict(id="power")], combatTalents=[dict(id="passive_1")]),
                talent=dict(attrNodes=["power"], latestPassiveSkillNodes=["passive_1"]),
                userSkills={"atk": {"level": 12}}, weapon=None)


def stage(name, who="a", seconds=60):
    return dict(name=name, isPass=True, bestRecord=dict(chars=[dict(charId=who)], ts=str(ts(5, 14)),
                                                       passTs=str(seconds)))


def monuments():
    return Monuments.model_validate(dict(indieHardGroups=[dict(name="大地的弃子", dungeonGroups=[
        dict(hardDungeon=stage("关一·苦难")), dict(dungeons=[
            stage("系列·关二Ⅰ", "b"), stage("系列·关二Ⅱ", "b")])])]))


def war():
    return WarEchoes.model_validate(dict(seasons=[
        dict(id=str(i), weeks=[dict(dungeonGroups=[dict(
            name="回响", cruelDungeon=stage("回响", who, speed), normalDungeon=stage("回响")
        )])]) for i, (who, speed) in enumerate((("b", 88), ("a", 53)))
    ]))


def card():
    return YearCard.model_validate(dict(base=dict(roleId="role", name="测试", createTime=str(ts()), charNum=4),
        chars=[operator("管理员", "m", ts()), operator("黎风", "b", ts(1, 23), 1),
               operator("洁尔佩塔", "a", ts(5, 14)), operator("诀", "c", ts(7, 16), 75)],
        domain=[dict(levels=[dict(trchestCount=dict(count="17", total="17")), dict(trchestCount=1000)])],
        indieHard=monuments()))


def draw(i, name="", *, pool="special_1", stamp=None, free=False, kind="char"):
    return GachaRecord("bot:u", "binding", "endfield", kind, pool, "寻访", "operator", name or "秋栗",
                       6 if name else 4, False, free, stamp or ts(), i)


def test_beijing_calendar_training_chests_and_stage_deduplication():
    assert this_year(START) and this_year(END - 1) and not this_year(START - 1) and not this_year(END)
    assert days_since(day_of(ts()), date(2027, 1, 3)) == 344
    clears = war_records(war()) | monument_records(monuments())
    assert clears["回响|残酷"]["team"] == ["a"]
    assert set(clears) == {"回响|普通", "回响|残酷", "关一|苦难", "关二|Ⅰ", "关二|Ⅱ"}
    report = story_of(card(), [], clears, today=date(2026, 12, 29))
    assert report.starring == "上场最多 洁尔佩塔，2 关"
    assert report.art.endswith("/a")
    assert report.figures[:2] == (("一起走过", "342", "天"), ("等级技能天赋全满", "2", "位"))
    assert report.figures[-1] == ("打开储藏箱", "1,017", "个")
    assert report.panels[0].figures == (("影拓丰碑最高难度", "2", "/ 2 关"), ("战争回响残酷", "1", "关"))
    assert [moment.who.name for moment in report.moments] == ["黎风", "洁尔佩塔", "诀"]
    assert _road(report.newcomers)[0] == 1 and -2 in _road(report.newcomers)
    assert index()["costs"]["unpriced"] == []


def test_hidden_or_missing_acquisition_dates():
    data = card()
    data.chars[0].ownTs = 0
    assert story_of(data, [], {}).notices
    data.chars = []
    with pytest.raises(ValueError, match="加入时间"):
        story_of(data, [], {})
    data.chars = [card().chars[0].model_copy(update={"ownTs": END})]
    with pytest.raises(ValueError, match="2026"):
        story_of(data, [], {})


def test_paid_counts_link_special_pool_only_and_ignore_weapons_free_and_out_of_year():
    records = [draw(i) for i in range(1, 73)] + [
        draw(73, "骏卫", stamp=ts(3, 29), pool="special_2"),
        draw(74, "赠送", stamp=ts(4, 1), pool="special_2", free=True),
        draw(75, "洁尔佩塔", stamp=ts(5, 14), pool="special_2"),
        draw(76, "无关", kind="weapon"), draw(77, "跨年", stamp=END),
    ]
    result = pulls.endfield(records[::-1], lambda *_: "", day_of(ts()))
    assert result.figures == (("角色池", "74", "抽"), ("六星", "2", "位"), ("平均", "37", "抽一位"))
    assert [m.said for m in result.moments] == ["1 抽，5 月 14 日", "73 抽，3 月 29 日"]
    assert not result.note


def test_partial_gacha_history_never_claims_unknown_first_interval():
    rows = [draw(i, {1: "骏卫", 11: "诀", 16: "诀"}.get(i), stamp=ts(10, 1)) for i in range(1, 17)]
    result = pulls.endfield(rows, lambda *_: "", day_of(ts()))
    assert result.note == "10 月 1 日起的记录"
    assert [m.said for m in result.moments] == ["5 抽，10 月 1 日", "10 抽，10 月 1 日", "16 抽，3 位六星", "来了 2 次"]
    assert pulls.endfield(rows[:9], lambda *_: "", day_of(ts())) is None


def overview(uid="role", name="洁尔佩塔"):
    return dict(is_bind=True, user_info={"uid": uid}, gacha_record=[dict(pool_records=[dict(
        pool_id="special_1", total_count=13, current_pity=1,
        records=[dict(id=uid + "_x_0", name="骏卫", diff=7, timestamp=ts() * 1000),
                 dict(id=uid + "_y_0", name=name, diff=5, timestamp=ts(5, 14) * 1000)])])])


@pytest.mark.asyncio
async def test_heybox_uid_overlap_and_persistent_history_never_modify_official_records(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    account, char = await endfield_account(store)
    service = SklandService(store)
    with pytest.raises(ValueError, match="UID"):
        heybox.snapshot(overview("foreign"), char.role_id)
    data = overview()
    data["gacha_record"][0]["pool_records"][0]["records"][0]["id"] = "another_x_0"
    with pytest.raises(ValueError, match="其他角色"):
        heybox.snapshot(data, char.role_id)
    paid = [replace(draw(i, "洁尔佩塔" if i == 12 else "", stamp=ts(5, 14) + i - 12), character_id=char.id)
            for i in range(10, 14)]
    await store.save_gacha_records(paid)
    mock = AsyncMock(return_value=overview())
    monkeypatch.setattr(heybox, "_public_result", mock)
    for _ in range(2):
        assert await service.import_endfield_year("bot:u", "1234") == 9
    pools = (await store.ef_year_sources(char))["heybox"]
    extra, skipped = heybox.supplement(char, pools, paid)
    assert not skipped and len(extra) == 9 and all(r.pos < 0 for r in extra)
    assert sum(r.rarity == 6 for r in extra) == 1
    mock.return_value = overview(name="不匹配")
    with pytest.raises(ValueError, match="冲突"):
        await service.import_endfield_year("bot:u", "1234")
    assert (await store.ef_year_sources(char))["heybox"] == pools
    assert len(await store.get_gacha_records("bot:u", char.uid, "endfield", character_id=char.id)) == 4
    assert not await store.ef_year_sources(replace(char, owner_id="bot:v"))
    await store.delete_account("bot:u", [account.id])
    async with store.connection() as db:
        assert await (await db.execute("SELECT * FROM ef_year_sources")).fetchall() == []


@pytest.mark.asyncio
async def test_signed_api_returns_year_projection_and_monuments(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    _, role = await endfield_account(store)
    requests = []

    async def get(client, url, **kwargs):
        requests.append(httpx.URL(url))
        assert kwargs["headers"] == {"test": "signed"}
        data = {"detail": card().model_dump()} if "/detail?" in url else {"indieHard": monuments().model_dump()}
        return httpx.Response(200, request=httpx.Request("GET", url), json={"code": 0, "data": data})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(SklandAPI, "get_sign_header", AsyncMock(return_value={"test": "signed"}))
    cred = CRED("cred", "token", "remote")
    annual = await SklandAPI.endfield_card(cred, "remote", role, year_report=True)
    assert annual.chars[0].talent.attrNodes == ["power"]
    stages = await SklandAPI.endfield_indie_hard(cred, user_id="remote", role_id="role", server_id="1")
    assert stages.indieHardGroups[0].dungeonGroups[-1].topped
    assert requests[-1].path.endswith("/game/endfield/card/indie-hard")
    assert all(dict(r.params) == {"roleId": "role", "userId": "remote", "serverId": "1"} for r in requests)


@pytest.mark.asyncio
async def test_service_sync_cache_failure_and_role_guard(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    _, char = await endfield_account(store)
    service = SklandService(store)
    api = AsyncMock(return_value=card())
    monkeypatch.setattr(SklandAPI, "endfield_card", api)
    monkeypatch.setattr(SklandAPI, "endfield_war_echoes", AsyncMock(return_value=war()))
    monkeypatch.setattr(SklandAPI, "endfield_indie_hard", AsyncMock(return_value=monuments()))
    monkeypatch.setattr(SklandLoginAPI, "get_grant_code", AsyncMock(return_value="grant"))
    monkeypatch.setattr(SklandLoginAPI, "get_role_token_by_uid", AsyncMock(return_value="test"))

    async def fetch(pool, role, token):
        assert role.id == char.id and token == "test" and pool != EndfieldPoolType.WEAPON
        if pool == EndfieldPoolType.SPECIAL:
            return [EfCharGachaInfo(poolId="special_1", poolName="寻访", charId="c", charName="诀", rarity=6,
                                    isNew=False, isFree=False, gachaTs=str(ts() * 1000), seqId=str(i))
                    for i in range(1, 11)]
        return []

    service._all_ef_records = AsyncMock(side_effect=fetch)
    report = await service.endfield_year("bot:u", identity=1)
    assert not report.notices and report.panels[0].figures[0] == ("角色池", "10", "抽")
    assert set(await store.ef_year_sources(char)) == {"war", "monuments"}
    api.assert_awaited_once()
    assert api.await_args.kwargs == {"year_report": True}
    for func in (service._all_ef_records, SklandAPI.endfield_war_echoes, SklandAPI.endfield_indie_hard):
        func.side_effect = RequestException("confidential")
    cached = await service.endfield_year("bot:u")
    assert cached.panels == report.panels
    assert cached.notices == ("抽卡未同步，仅统计本地记录", "战争回响使用缓存")
    assert "confidential" not in str(cached)
    api.return_value.base.roleId = "wrong"
    with pytest.raises(ValueError, match="角色不匹配"):
        await service.endfield_year("bot:u")


@pytest.mark.asyncio
async def test_astrbot_command_aliases_role_arguments_and_group_access(tmp_path):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    plugin, ns = make_plugin(store)
    plugin.service.endfield_year = AsyncMock(return_value=story_of(card(), [], {}))
    buffer = BytesIO()
    Image.new("RGB", (32, 48)).save(buffer, format="WEBP")
    ns["render_ef_year"] = AsyncMock(return_value=buffer.getvalue())
    for cmd in ("ef2026", "终末地2026", "zmd2026"):
        results = await run(plugin, Event(), [cmd, "-r2"] if cmd == "ef2026" else [cmd, "-r", "2"])
        plugin.service.endfield_year.assert_awaited_with("bot:u", identity=2)
        assert results[0].chain[0].data == buffer.getvalue()
    group = Event(group="chat")
    group.segments = [At("guest")]
    result = [item async for item in plugin.shortcut_ef_year(group, "")]
    assert result[0].chain[0].data == buffer.getvalue()
    plugin.service.endfield_year.assert_awaited_with("bot:guest", identity=None)
    assert "默认角色" in texts(await run(plugin, group, ["zmd2026", "-r", "1"]))
    assert "用法" in texts(await run(plugin, Event(), ["zmd2026", "bad"]))
    assert "私聊" in texts(await run(plugin, group, ["efyearimport", "1234"]))
    assert plugin.service.endfield_year.await_count == 4


@pytest.mark.asyncio
async def test_v17_upgrade_keeps_roles_and_makes_backup(tmp_path):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    _, char = await endfield_account(store)
    async with store.connection() as db:
        await db.execute("DROP TABLE ef_year_sources")
        await db.execute("PRAGMA user_version=17")
    await store.initialize()
    assert list(tmp_path.glob("db.pre-v18-*.bak"))
    await store.save_ef_year_source(char, "war", {"record": {}})
    assert (await store.ef_year_sources(char))["war"] == {"record": {}}


def test_fastest_team_across_incomplete_rotations_and_numeric_monument_times():
    old, current = war_records(war()), war_records(war())
    current.pop("回响|普通")
    current["回响|残酷"].update(time=99, team=["c"])
    assert merge_records(current, old) == old
    numeric = stage("关三·苦难")
    numeric["bestRecord"].update(passTs=44, ts=ts())
    data = Monuments.model_validate({"indieHardGroups": [{"dungeonGroups": [{"hardDungeon": numeric}]}]})
    assert monument_records(data)["关三|苦难"]["time"] == 44
    numeric["bestRecord"]["ts"] = END
    data = Monuments.model_validate({"indieHardGroups": [{"dungeonGroups": [{"hardDungeon": numeric}]}]})
    assert not monument_records(data)


@pytest.mark.asyncio
async def test_missing_face_cache_and_font_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(render.paths, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(render.paths, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(render.paths.config, "ef_year_download_fonts", False)
    download = AsyncMock()
    monkeypatch.setattr(font_cache, "_download", download)
    await font_cache.ensure_fonts()
    download.assert_not_awaited()
    with pytest.raises(ValueError, match="archive changed"):
        font_cache._extract(tmp_path, b"invalid font archive")

    image = BytesIO()
    Image.new("RGB", (32, 32)).save(image, format="PNG")
    requests = []

    async def handle(request):
        requests.append(request.url)
        return httpx.Response(200, content=image.getvalue())

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
    rows = [draw(i, "骏卫" if i in (2, 9) else "") for i in range(1, 11)]
    story = replace(story_of(card(), rows, {}), art="https://invalid.example.com/test")
    art, faces = await render._images(story)
    assert art.startswith("file:") and faces["骏卫"].startswith("file:")
    assert all(req.host == "data.akedata.wiki" for req in requests)
    requests.clear()
    assert await render._images(story) == (art, faces)
    assert not requests


def test_separate_rerun_and_standard_pity_and_late_ties():
    rows = [draw(1, "骏卫", pool="rerun_chr_1"), draw(2, pool="rerun_chr_1"),
            draw(3, "诀", stamp=ts(3, 29), pool="rerun_chr_2"),
            draw(4, "黎风", stamp=ts(5, 14), pool="standard")]
    rows += [draw(i, pool="special_1") for i in range(5, 12)]
    result = pulls.endfield(rows, lambda *_: "", day_of(ts()))
    assert result.moments[0].who.name == "黎风"
    assert result.moments[1].said == "2 抽，3 月 29 日"
