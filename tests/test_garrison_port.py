from io import BytesIO
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image

from plugin_harness import At, Event, make_plugin, run, texts
from skland.api import SklandAPI
from skland.cards import render_garrison_detail
from skland.exception import RequestException
from skland.garrison import build_garrison_pages, recent_garrison_records
from skland.renderer import renderer
from skland.schemas import CRED, GarrisonHistory
from skland.schemas.arknights.garrison import GARRISON_SEASON
from skland.schemas.arknights.garrison_detail import GarrisonResources
from skland.service import SklandService
from skland.store import SklandStore
from test_account_migration import add_account
from test_garrison import history


def detailed():
    data = history(23)
    data.favourRecords = [data.records[3], data.records[17]]
    data.career = {"totalSingleBattleCnt": 35, "totalSingleBattleWinCnt": 7,
                   "totalMultiBattleCnt": 65, "totalMultiBattleWinCnt": 52,
                   "normalTitles": [{"id": "title", "name": "领袖", "count": 7}]}
    record = data.records[3]
    record.sceneId, record.activityId, record.versionId = "joint", GARRISON_SEASON, "V3_1"
    record.killCnt, record.coinCost = 25, 50
    return data


def test_garrison_orders_and_totals_are_independent():
    data = detailed()
    default = build_garrison_pages(data, "博士")[0]
    assert [row["id"] for row in default.records] == [r.id for r in recent_garrison_records(data)]
    assert len(default.records) == 20
    assert default.overview["official_total"] == 100 and default.overview["total"] == 23
    whole = build_garrison_pages(data, "博士", show_all=True)
    assert [r["index"] for page in whole for r in page.records] == list(range(1, 24))
    assert len(whole) == 2
    fav = build_garrison_pages(data, "博士", favored=True)[0]
    assert [r["id"] for r in fav.records] == ["3", "17"]
    assert [r["index"] for r in fav.records] == [1, 2]
    del data.career["totalMultiBattleCnt"]
    assert build_garrison_pages(data, "博士")[0].overview["official_total"] is None


@pytest.mark.asyncio
async def test_favorites_and_career_api(monkeypatch):
    data = detailed()
    response = httpx.Response(200, request=httpx.Request("GET", "https://zonai.skland.com/"),
                              json={"code": 0, "data": {"history": data.model_dump(exclude_unset=True),
                                                        "career": data.career}})
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=response))
    actual = await SklandAPI.garrison_history(CRED("test", "test"), "100")
    assert [entry.id for entry in actual.favourRecords] == ["3", "17"]
    assert len(actual.records) == 23 and actual.career["totalMultiBattleCnt"] == 65


@pytest.mark.asyncio
async def test_detail_teammates_exact_scene_and_legacy_fallback(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    account, role = await add_account(store)
    service = SklandService(store)
    merged = await store.merge_garrison_history(role.owner_id, role.id, detailed())
    assert [item.id for item in merged.favourRecords] == ["3", "17"]
    for i in range(6):
        _, other = await add_account(store, owner=f"bot:{i}", uid=["100", "200", "300", "400", "400", "500"][i])
        data = detailed()
        record = data.records[3]
        if i == 1:
            record.activityId = "other"
        if i == 2:
            record.modeType = "SINGLE"
        await store.merge_garrison_history(other.owner_id, other.id, data)
    monkeypatch.setattr(SklandAPI, "ark_avatar", AsyncMock(side_effect=RequestException("offline")))
    monkeypatch.setattr(SklandAPI, "garrison_resources", AsyncMock(side_effect=RequestException("offline")))
    detail = await service.garrison_view(role, merged, index=1, favored=True)
    assert detail.records[0].record_id == "3" and detail.records[0].index == 1
    assert detail.records[0].kill_count == 25
    assert len(detail.teammates) == 2 and not detail.teammates[0].avatar_url
    assert "已归档 23 场" in detail.recent_scope and "官方 100 场" in detail.recent_scope
    with pytest.raises(ValueError, match="收藏战绩编号"):
        await service.garrison_view(role, merged, index=3, favored=True)
    archived = await store.merge_garrison_history(role.owner_id, role.id, GarrisonHistory())
    assert len(archived.records) == 23 and not archived.favourRecords
    regular = await service.garrison_view(role, archived, index=21)
    assert regular.records[0].record_id == "2" and not regular.records[0].is_favored
    assert not regular.teammates and regular.records[0].trophy_change is None


@pytest.mark.asyncio
async def test_garrison_query_other_does_not_register_group_member(tmp_path):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    _, other = await add_account(store, owner="bot:other")
    obj, ns = make_plugin(store)
    obj.service.garrison_history = AsyncMock(return_value=(other, detailed()))
    obj.service.garrison_view = AsyncMock()
    ns["render_garrison_history"] = AsyncMock(return_value=[b"page"])
    ns["render_garrison_detail"] = AsyncMock(return_value=b"detail")
    ns["send_images"] = AsyncMock()
    event = Event(group="g")
    event.segments = [At("other")]
    assert await run(obj, event, ["garrison", "-a", "-f"]) == []
    obj.service.garrison_history.assert_awaited_once_with("bot:other", None, group=None)
    assert ns["render_garrison_history"].await_args.kwargs == {"favored": True, "show_all": True}
    assert "不能指定" in texts(await run(obj, event, ["garrison", "-r", "2"]))
    assert "用法" in texts(await run(obj, event, ["garrison", "-i", "0"]))
    assert "用法" in texts(await run(obj, event, ["garrison", "-a", "-i", "1"]))
    for options in [["-c"], ["-i", "1", "-f"]]:
        assert await run(obj, event, ["garrison", *options]) == []
    assert obj.service.garrison_view.await_args.kwargs == {"index": 1, "favored": True}


@pytest.mark.asyncio
async def test_career_and_match_chromium_offline(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    _, role = await add_account(store)
    resources = GarrisonResources.model_validate({"resources": [{
        "versionInfo": {"activityId": GARRISON_SEASON, "versionId": "V3_1", "seasonName": "规程"},
        "bandInfo": {"band_ducklord": {"name": "测试策略"}}}]})
    monkeypatch.setattr(SklandAPI, "garrison_resources", AsyncMock(return_value=resources))
    service = SklandService(store)
    renderer.configure(tmp_path)
    await renderer.start()
    new_context = renderer._browser.new_context
    rendered = []
    async def offline(**kwargs):
        context = await new_context(**kwargs)
        await context.route("https://**/*", lambda route: route.abort())
        close = context.close
        async def finish():
            for page in context.pages:
                rendered.append(await page.locator("#garrison-card").inner_text())
            await close()
        context.close = finish
        return context
    monkeypatch.setattr(renderer._browser, "new_context", offline)
    try:
        for index, width in [(1, 1620), (None, 1059)]:
            view = await service.garrison_view(role, detailed(), index=index, favored=index is not None)
            image = Image.open(BytesIO(await render_garrison_detail(view)))
            assert image.width == width and image.height > 300
        assert "测试策略" in rendered[0] and "#01" in rendered[0]
        assert "生涯概览" in rendered[1] and "官方 100 场" in rendered[1] and "称号记录" in rendered[1]
    finally:
        await renderer.close()
