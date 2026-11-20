import asyncio
import builtins
import json
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from skland.api import SklandAPI, SklandLoginAPI
from skland.commands import validate_shortcut
from skland.exception import RequestException, UnauthorizedException
from skland.models import Account, Character
from skland.recruitment import (
    RecruitmentPoolCache, box_potentials, calculate_recruitment,
    normalize_tags, recruitment_sections, tags_from_ocr,
)
from skland.recruitment_image import resolve_recruitment_image
from skland.recruitment_ocr import RecruitmentOCR
from skland.schemas.arknights.recruitment import RecruitmentPool, RecruitmentSnapshot, RecruitmentView
from skland.service import SklandService
from skland.store import SklandStore
from plugin_harness import Event, Image, Reply, make_plugin, run, texts


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parent / "fixtures/recruitment_pool.json").read_text("utf-8"))


@pytest.fixture
def pool(payload):
    return RecruitmentPool.from_api(payload["data"])


def groups_by_tags(groups):
    return {frozenset(group.tags): group for group in groups}


def test_public_pool_converts_rarity_once_and_validates_references(payload):
    pool = RecruitmentPool.from_api(payload["data"])
    assert len(pool.tags) == 29 and len(pool.characters) == 163
    assert all(op.rarity == raw["rarity"] + 1 for op, raw in zip(pool.characters, payload["data"]["characters"]))
    assert RecruitmentPool.model_validate(pool.model_dump()) == pool
    payload["data"]["characters"][0]["tagIds"].append(999)
    with pytest.raises(ValueError, match="未知 TAG"):
        RecruitmentPool.from_api(payload["data"])


@pytest.mark.asyncio
async def test_public_endpoint_never_uses_credentials(monkeypatch, payload):
    seen = []
    def handle(request):
        seen.append(request)
        return httpx.Response(200, json=payload)
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle)))
    sign = AsyncMock(side_effect=AssertionError("public endpoint must not sign"))
    monkeypatch.setattr(SklandAPI, "get_sign_header", sign)
    result = await SklandAPI.get_recruitment_pool()
    assert result.characters[0].rarity == payload["data"]["characters"][0]["rarity"] + 1
    assert str(seen[0].url) == "https://zonai.skland.com/h5/v1/game/recruit/character"
    assert not {"cred", "sign", "token", "uid"} & set(seen[0].headers)
    sign.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body", [(503, None), (200, []), (200, {"code": 1}),
    (200, {"code": False}), (200, {"code": 0, "data": {}}), (200, "not-json")])
async def test_public_endpoint_rejects_bad_responses(monkeypatch, status, body):
    client = httpx.AsyncClient
    def handle(request):
        return httpx.Response(status, text=body) if isinstance(body, str) else httpx.Response(status, json=body)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle)))
    with pytest.raises(RequestException):
        await SklandAPI.get_recruitment_pool()


def test_tag_aliases_duplicates_and_ocr_longest_match(pool):
    assert normalize_tags("高资，群攻+防护、减速 位移 高资", pool) == ("高级资深干员", "群攻", "防护", "减速", "位移")
    assert normalize_tags(["术士干员", "回费", "近战"], pool) == ("术师", "费用回复", "近战位")
    assert tags_from_ocr([
        ("高级 资深 干员", .98), ("招募说明", .99), ("群攻 防护", .95),
        ("减速", .99), ("位移", .99), ("医疗", .3),
    ], pool) == ("高级资深干员", "群攻", "防护", "减速", "位移")
    assert tags_from_ocr([("群攻", .95)], pool) == ("群攻",)
    assert normalize_tags("元素", pool) == ("元素",)


@pytest.mark.parametrize("text", ["", "不存在", "群攻 错别字", "先锋 近卫 重装 狙击 医疗 辅助"])
def test_invalid_manual_tags_are_not_silently_ignored(pool, text):
    with pytest.raises(ValueError):
        normalize_tags(text, pool)


def test_zero_reliable_tags_has_a_useful_error(pool):
    with pytest.raises(ValueError, match="未识别到有效公招 TAG"):
        tags_from_ocr([("群攻", .1), ("招募时限", .99)], pool)


def test_example_combinations_and_six_star_gate(pool):
    tags = ["高级资深干员", "群攻", "防护", "减速", "位移"]
    groups = calculate_recruitment(pool, tags)
    lookup = groups_by_tags(groups)
    assert [op.name for op in lookup[frozenset(["高级资深干员", "位移"])].operators] == ["温蒂"]
    assert [op.name for op in lookup[frozenset(["群攻", "防护"])].operators] == ["蜜蜡"]
    assert {op.name for op in lookup[frozenset(["群攻", "减速"])].operators} == {"白雪", "格雷伊"}
    assert all(1 <= len(group.tags) <= 3 for group in groups)
    assert all(group.min_rarity >= 4 or group.has_robot for group in groups)
    assert all(op.rarity < 6 or "高级资深干员" in group.tags for group in groups for op in group.operators)
    assert [group.tags for group in groups[:5]] == [
        ("高级资深干员", "群攻", "防护"), ("高级资深干员", "位移"),
        ("高级资深干员", "减速"), ("高级资深干员", "群攻"),
        ("高级资深干员", "防护"),
    ]
    all_groups = calculate_recruitment(pool, tags, include_all=True)
    assert len(all_groups) > len(groups)
    assert frozenset(["群攻"]) in groups_by_tags(all_groups)
    assert all(g.min_rarity >= 5 for g in calculate_recruitment(pool, ["资深干员"]))


def test_group_order_and_potential_sort_are_stable(pool):
    base = calculate_recruitment(pool, ["位移"])[0]
    by_name = {op.name: op.char_id for op in base.operators}
    potentials = {by_name["阿消"]: 6, by_name["崖心"]: 1, by_name["暗索"]: 2, by_name["可颂"]: 1}
    group = calculate_recruitment(pool, ["位移"], potentials=potentials)[0]
    assert [op.name for op in group.operators] == ["食铁兽", "可颂", "崖心", "暗索", "阿消"]
    assert group.operators[0].owned is False and group.operators[0].potential is None
    assert all(op.owned is None and op.potential is None for op in base.operators)
    assert [op.name for op in base.operators] == ["可颂", "崖心", "食铁兽", "暗索", "阿消"]


OFFICIAL_REFERENCE = json.loads(
    (Path(__file__).parent / "fixtures/recruitment_official_order.json").read_text("utf-8")
)["cases"]


@pytest.mark.parametrize("case", OFFICIAL_REFERENCE, ids=lambda case: "+".join(case["tags"]))
def test_matches_official_calculator_combinations_and_candidate_order(pool, case):
    # Expected results were captured from the actual official module 27393,
    # not regenerated by the Python implementation under test.
    groups = calculate_recruitment(pool, case["tags"], include_all=True)
    actual = [{"tags": list(group.tags), "character_ids": [op.char_id for op in group.operators]} for group in groups]
    assert actual == case["groups"]


def test_api_response_order_does_not_change_official_display_order(pool):
    reversed_pool = pool.model_copy(update={"characters": list(reversed(pool.characters))})
    tags = ["高级资深干员", "群攻", "防护", "减速", "位移"]
    assert calculate_recruitment(pool, tags, include_all=True) == calculate_recruitment(reversed_pool, tags, include_all=True)


def test_box_never_changes_official_group_order_and_ties_keep_official_candidate_order(pool):
    tags = ["高级资深干员", "群攻", "防护", "减速", "位移"]
    base = calculate_recruitment(pool, tags, include_all=True)
    # Deliberately move different professions/star levels to the start of a group.
    potentials = {op.charId: index % 6 + 1 for index, op in enumerate(pool.characters) if index % 3}
    personalized = calculate_recruitment(pool, tags, potentials=potentials, include_all=True)
    assert [group.tags for group in personalized] == [group.tags for group in base]
    for original, actual in zip(base, personalized):
        assert [op.char_id for op in actual.operators] == sorted(
            [op.char_id for op in original.operators], key=lambda char_id: potentials.get(char_id, 0),
        )
    equal_potentials = {op.charId: 1 for op in pool.characters}
    equal_groups = calculate_recruitment(pool, tags, potentials=equal_potentials, include_all=True)
    assert [[op.char_id for op in group.operators] for group in equal_groups] == [[op.char_id for op in group.operators] for group in base]


@pytest.mark.parametrize("tag,stars,count", [
    ("高级资深干员", {6}, 36), ("资深干员", {5}, 56),
    ("支援机械", {1}, 8), ("新手", {2}, 5),
    ("群攻", {3, 4, 5}, 17), ("减速", {3, 4, 5}, 13), ("位移", {4, 5}, 5),
])
def test_single_tags_include_all_expected_star_levels(pool, tag, stars, count):
    groups = calculate_recruitment(pool, [tag], include_all=True)
    assert len(groups) == 1 and groups[0].tags == (tag,)
    assert len(groups[0].operators) == count
    assert {op.rarity for op in groups[0].operators} == stars


@pytest.mark.parametrize("tag", ["新手", "群攻", "减速"])
def test_low_star_single_tags_remain_available_with_all(pool, tag):
    assert calculate_recruitment(pool, [tag]) == ()
    assert calculate_recruitment(pool, [tag], include_all=True)


@pytest.mark.parametrize("card", [{}, {"chars": None}, {"chars": [{}]}, {"chars": [{"charId": "char_x", "potentialRank": 6}]}, {"chars": [{"charId": "char_x", "potentialRank": True}]}])
def test_incomplete_box_cannot_be_treated_as_unowned(card):
    with pytest.raises(ValueError):
        box_potentials(card)


def test_box_uses_display_potential_levels():
    assert box_potentials({"chars": [{"charId": "char_a", "potentialRank": 0}, {"charId": "char_b", "potentialRank": 5}]}) == {"char_a": 1, "char_b": 6}
    assert box_potentials({"chars": []}) == {}


@pytest.mark.asyncio
async def test_cache_persists_single_load_expires_and_marks_stale(tmp_path, pool):
    now = [1000.0]
    cache = RecruitmentPoolCache(clock=lambda: now[0])
    path = tmp_path / "cache/pool.json"
    loader = AsyncMock(return_value=pool)
    snapshots = await asyncio.gather(*(cache.get(loader, path=path) for _ in range(8)))
    assert all(not snapshot.stale for snapshot in snapshots)
    loader.assert_awaited_once()
    disk_loader = AsyncMock(side_effect=AssertionError("fresh disk cache"))
    assert (await RecruitmentPoolCache(clock=lambda: now[0]).get(disk_loader, path=path)).pool == pool
    now[0] += 6 * 3600 + 1
    loader.side_effect = RequestException("offline")
    stale = await cache.get(loader, path=path)
    assert stale.stale and stale.fetched_at == 1000
    await cache.get(loader, path=path)
    assert loader.await_count == 2
    now[0] += 61
    loader.side_effect = None
    fresh = await cache.get(loader, path=path)
    assert not fresh.stale and fresh.fetched_at == now[0]


@pytest.mark.asyncio
async def test_cache_corruption_no_cache_failure_and_unwritable_disk(tmp_path, pool, monkeypatch):
    path = tmp_path / "pool.json"
    path.write_text("corrupt", "utf-8")
    cache = RecruitmentPoolCache()
    with pytest.raises(ValueError, match="暂时无法获取"):
        await cache.get(AsyncMock(side_effect=RequestException("offline")), path=path)
    # A disk failure must not discard valid online results.
    cache = RecruitmentPoolCache()
    original = Path.write_text
    def fail_temp(self, *args, **kwargs):
        if self.suffix == ".tmp":
            raise PermissionError("read only")
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, "write_text", fail_temp)
    assert (await cache.get(AsyncMock(return_value=pool), path=path)).pool == pool


@pytest.mark.asyncio
@pytest.mark.parametrize("identity,uid,cred", [(None, "222", "cred-2"), (1, "111", "cred-1"), (2, "222", "cred-2")])
async def test_service_uses_selected_account_and_refresh(tmp_path, pool, monkeypatch, identity, uid, cred):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    for number in (1, 2):
        account = Account("bot:u", "access", f"cred-{number}", "old", f"remote-{number}")
        role = Character("bot:u", str(number) * 3, None, "arknights", str(number), f"博士{number}")
        await store.commit_binding(account, [role], await store.owner_version("bot:u"))
    roles = await store.get_characters("bot:u", "arknights")
    await store.set_default("bot:u", "arknights", roles[1].id)
    service = SklandService(store)
    service.recruitment_pool = AsyncMock(return_value=RecruitmentSnapshot(pool, 1000))
    calls = []
    async def api(credentials, selected_uid):
        calls.append((credentials.cred, credentials.token, selected_uid))
        if credentials.token == "old":
            raise UnauthorizedException("expired")
        return {"chars": [{"charId": "char_400_weedy", "potentialRank": 0}]}
    monkeypatch.setattr(SklandAPI, "ark_card_raw", api)
    monkeypatch.setattr(SklandLoginAPI, "refresh_token", AsyncMock(return_value="new"))
    result = await service.recruitment("bot:u", ["高资", "位移"], identity=identity)
    assert result.box_available
    assert calls == [(cred, "old", uid), (cred, "new", uid)]
    assert result.nickname == ("博士1" if uid == "111" else "博士2")
    assert groups_by_tags(result.groups)[frozenset(["高级资深干员", "位移"])].operators[0].potential == 1


@pytest.mark.asyncio
async def test_service_generic_results_and_invalid_explicit_role(tmp_path, pool, monkeypatch):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    service = SklandService(store)
    service.recruitment_pool = AsyncMock(return_value=RecruitmentSnapshot(pool, 1000))
    api = AsyncMock(side_effect=RequestException("offline"))
    monkeypatch.setattr(SklandAPI, "ark_card_raw", api)
    result = await service.recruitment("bot:u", ["位移"])
    assert not result.box_available
    api.assert_not_awaited()
    with pytest.raises(ValueError, match="角色序号无效"):
        await service.recruitment("bot:u", ["位移"], identity=1)
    account = Account("bot:u", "access", "cred", "token", "remote")
    role = Character("bot:u", "111", None, "arknights", "1", "博士")
    await store.commit_binding(account, [role], await store.owner_version("bot:u"))
    failed = await service.recruitment("bot:u", ["位移"])
    assert not failed.box_available and failed.groups == result.groups
    monkeypatch.setattr(SklandAPI, "ark_card_raw", AsyncMock(return_value={"chars": None}))
    malformed = await service.recruitment("bot:u", ["位移"])
    assert not malformed.box_available and malformed.groups == result.groups


def test_long_image_keeps_large_groups_whole_and_in_order(pool):
    groups = calculate_recruitment(pool, ["群攻", "防护", "减速", "位移"], include_all=True)
    groups = (replace(groups[0], operators=groups[0].operators * 150),) + groups[1:]
    view = RecruitmentView(("群攻", "防护", "减速", "位移"), groups, 1000)
    sections = recruitment_sections(view)
    assert tuple(section.group for section in sections) == groups
    assert len(sections[0].group.operators) >= 150
    assert recruitment_sections(replace(view, box_available=True)) == sections
    assert recruitment_sections(replace(view, groups=())) == []


def test_small_groups_share_rows_and_single_top_senior_is_complete(pool):
    tags = ("高级资深干员", "群攻", "防护", "减速", "位移")
    groups = calculate_recruitment(pool, tags)
    view = RecruitmentView(tags, groups, 1000)
    sections = recruitment_sections(view)
    assert [section.columns for section in sections[:4]] == [3, 3, 3, 3]
    assert [section.group.tags for section in sections] == [group.tags for group in groups]
    high = replace(view, tags=("高级资深干员",), groups=calculate_recruitment(pool, ["高资"]))
    sections = recruitment_sections(high)
    assert len(sections) == 1 and sections[0].columns == 6
    assert len(sections[0].group.operators) == 36


@pytest.mark.asyncio
async def test_direct_image_wins_and_quoted_chain_is_supported():
    event = Event()
    event.segments = [Reply("1", [Image("quoted.png")]), Image("direct.png"), Image("ignored.png")]
    assert await resolve_recruitment_image(event, Image, Reply) == "direct.png"
    event.segments = [event.segments[0]]
    assert await resolve_recruitment_image(event, Image, Reply) == "quoted.png"


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [[{"type": "image", "data": {"file": "id", "url": "https://example.test/image.png"}}], "[CQ:image,file=id,url=https://example.test/image.png]"])
async def test_onebot_fetches_a_quote_missing_its_chain(message):
    event = Event(group="123", name="aiocqhttp", reply="42")
    event.bot = SimpleNamespace(call_action=AsyncMock(return_value={"message_id": 42, "group_id": 123, "message": message}))
    assert await resolve_recruitment_image(event, Image, Reply) == "https://example.test/image.png"
    event.bot.call_action.assert_awaited_once_with("get_msg", message_id=42)


@pytest.mark.asyncio
async def test_missing_image_and_unreadable_quote_errors():
    with pytest.raises(ValueError, match="附带或引用"):
        await resolve_recruitment_image(Event(), Image, Reply)
    with pytest.raises(ValueError, match="引用消息"):
        await resolve_recruitment_image(Event(reply="1"), Image, Reply)
    event = Event(group="123", name="aiocqhttp", reply="42")
    event.bot = SimpleNamespace(call_action=AsyncMock(return_value={"group_id": 456, "message": []}))
    with pytest.raises(ValueError, match="无法取得引用图片"):
        await resolve_recruitment_image(event, Image, Reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("args,with_image", [(["位移"], False), ([], True), (["--all"], True)])
async def test_command_routes_text_and_ocr_inputs(tmp_path, pool, args, with_image):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    plugin, ns = make_plugin(store)
    plugin.service.recruitment_pool = AsyncMock(return_value=RecruitmentSnapshot(pool, 1000))
    recognize = AsyncMock(return_value=("位移",))
    ns["recruitment_ocr"] = SimpleNamespace(recognize=recognize)
    render = ns["render_recruitment"] = AsyncMock(return_value=[b"jpeg"])
    send = ns["send_images"] = AsyncMock()
    event = Event()
    if with_image:
        event.segments = [Image("screenshot.png")]
    result = await run(plugin, event, ["recruit", *args])
    assert texts(result) == ""
    view = render.await_args.args[0]
    assert view.tags == ("位移",) and view.include_all == ("--all" in args)
    assert recognize.await_count == int(with_image)
    send.assert_awaited_once()
    validate_shortcut("公招", ["recruit", "位移"], ns["BUILTIN_COMMANDS"], {})


@pytest.mark.asyncio
async def test_command_role_option_and_empty_tag_guidance(tmp_path, pool):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    plugin, ns = make_plugin(store)
    plugin.service.recruitment_pool = AsyncMock(return_value=RecruitmentSnapshot(pool, 1000))
    assert "附带或引用" in texts(await run(plugin, Event(), ["recruit"]))
    assert "角色序号" in texts(await run(plugin, Event(), ["recruit", "位移", "-r", "99"]))
    assert "用法" in texts(await run(plugin, Event(), ["recruit", "--wrong"]))


@pytest.mark.asyncio
async def test_stale_cache_notice_is_sent_in_chat(tmp_path, pool):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    plugin, ns = make_plugin(store)
    plugin.service.recruitment_pool = AsyncMock(return_value=RecruitmentSnapshot(pool, 1000, stale=True))
    ns["render_recruitment"] = AsyncMock(return_value=[b"jpeg"])
    ns["send_images"] = AsyncMock()
    result = await run(plugin, Event(), ["recruit", "位移"])
    assert "索引暂时无法刷新" in texts(result) and "缓存" in texts(result)


@pytest.mark.asyncio
async def test_ocr_worker_is_lazy_and_does_not_block_the_event_loop(pool, monkeypatch):
    engine = RecruitmentOCR()
    assert engine._engine is None
    threads, concurrency = [], []
    active = 0
    def recognize(path):
        nonlocal active
        threads.append(threading.get_ident())
        active += 1
        concurrency.append(active)
        time.sleep(.02)
        active -= 1
        return [("位移", .99)]
    worker = Mock(side_effect=recognize)
    monkeypatch.setattr(engine, "_read", worker)
    results = await asyncio.gather(*(engine.recognize("input.png", pool) for _ in range(3)))
    assert results == [("位移",)] * 3
    assert len(threads) == 3 and threading.get_ident() not in threads
    assert max(concurrency) == 1


@pytest.mark.parametrize("missing", ["numpy", "PIL", "rapidocr", "onnxruntime"])
def test_ocr_missing_dependency_reports_module_and_runtime(monkeypatch, caplog, missing):
    original_import = builtins.__import__
    dependencies = {
        "numpy": SimpleNamespace(),
        "PIL": SimpleNamespace(Image=Mock(), ImageOps=Mock(), UnidentifiedImageError=OSError),
        "rapidocr": SimpleNamespace(RapidOCR=Mock()),
        "onnxruntime": SimpleNamespace(),
    }
    def missing_import(name, *args, **kwargs):
        if name == missing:
            raise ModuleNotFoundError(f"No module named '{missing}'", name=missing)
        return dependencies[name] if name in dependencies else original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", missing_import)
    engine = RecruitmentOCR()
    with pytest.raises(ValueError, match=f"缺少模块 {missing}"):
        engine._read("unused.png")
    assert engine._engine is None
    assert sys.executable in caplog.text and missing in caplog.text
    assert "ModuleNotFoundError" in caplog.text


@pytest.mark.parametrize("error", [ImportError("DLL load failed"), OSError("libGL.so.1 cannot be loaded")])
def test_ocr_native_import_failure_keeps_root_cause(monkeypatch, caplog, error):
    original_import = builtins.__import__
    def failing_import(name, *args, **kwargs):
        if name == "numpy":
            raise error
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", failing_import)
    with pytest.raises(ValueError, match="依赖加载失败") as result:
        RecruitmentOCR()._read("unused.png")
    assert "缺少模块" not in str(result.value)
    assert str(error) in caplog.text and sys.executable in caplog.text
