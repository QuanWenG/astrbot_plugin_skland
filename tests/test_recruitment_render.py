"""Real Chromium acceptance for a single recruitment long image and delivery limits."""

import json
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

import skland.cards as cards
from skland.config import RES_DIR
from skland.image_output import image_output
from skland.recruitment import calculate_recruitment
from skland.renderer import renderer
from skland.schemas.arknights.recruitment import RecruitmentPool, RecruitmentView


@pytest.mark.asyncio
async def test_recruitment_cards_render_one_long_image_and_empty_state(tmp_path, monkeypatch):
    data = json.loads((Path(__file__).parent / "fixtures/recruitment_pool.json").read_text("utf-8"))
    pool = RecruitmentPool.from_api(data["data"])
    tags = ("高级资深干员", "群攻", "防护", "减速", "位移")
    potentials = {op.charId: index % 6 + 1 for index, op in enumerate(pool.characters) if index % 4 != 0}
    groups = calculate_recruitment(pool, tags, potentials=potentials, include_all=True)
    # Exercise escaping, a two-line name and an oversized group, using local assets.
    first = groups[0]
    long_name = replace(first.operators[0], name="<特种>超长名称测试干员")
    first = replace(first, operators=(long_name,) + first.operators * 150)
    groups = (first,) + groups[1:]
    view = RecruitmentView(tags, groups, 1000, stale=True, nickname="测试<博士>", server_name="官服", box_available=True, include_all=True)
    placeholder = (RES_DIR / "images/garrison/operator_empty.svg").as_uri()
    monkeypatch.setattr(cards, "garrison_avatar_url", lambda char_id: placeholder)
    renderer.configure(tmp_path)
    diagnostics = []
    try:
        await renderer.start()
        original_context = renderer._browser.new_context
        async def context_with_checks(**kwargs):
            context = await original_context(**kwargs)
            await context.route("https://**/*", lambda route: route.abort())
            original_close = context.close
            async def checked_close():
                for page in context.pages:
                    diagnostics.append(await page.evaluate("""() => ({
                        width: document.body.scrollWidth,
                        height: document.body.scrollHeight,
                        text: document.body.innerText,
                        maxGroupOverflow: Math.max(0, ...[...document.querySelectorAll('.group')].map(el => el.scrollWidth - el.clientWidth)),
                        badNames: [...document.querySelectorAll('.name')].filter(el => el.scrollHeight > el.clientHeight).map(el => el.innerText),
                        failedImages: [...document.images].filter(el => !el.naturalWidth).length,
                        correctColumns: [...document.querySelectorAll('.operators')].every(el => getComputedStyle(el).gridTemplateColumns.split(' ').length === Number(el.closest('.group').dataset.columns)),
                        groups: document.querySelectorAll('.group').length,
                        operators: document.querySelectorAll('.operator').length,
                        explanationCount: document.querySelectorAll('.kicker, .player, .group-info, footer').length,
                        stars: [...document.querySelectorAll('.stars')].map(el => el.innerText.length),
                        positions: [...document.querySelectorAll('.group')].map(el => ({x: el.getBoundingClientRect().x, y: el.getBoundingClientRect().y})),
                        labels: [...document.querySelectorAll('.potential')].map(el => el.innerText)
                    })"""))
                await original_close()
            monkeypatch.setattr(context, "close", checked_close)
            return context
        monkeypatch.setattr(renderer._browser, "new_context", context_with_checks)
        images = await cards.render_recruitment(view)
        assert len(images) == 1
        for index, content in enumerate(images):
            (tmp_path / f"recruitment-{index + 1}.jpg").write_bytes(content)
            with Image.open(BytesIO(content)) as image:
                assert image.width == 1059 and image.height > 3600
            compressed = image_output.prepare("qq_official", content, "recruitment")
            assert len(compressed) <= 4194304
            with Image.open(BytesIO(compressed)) as image:
                assert max(image.size) <= 4096
        assert len(diagnostics) == 1
        assert diagnostics[0]["width"] == 706 and diagnostics[0]["height"] > 2400
        assert diagnostics[0]["groups"] == len(groups)
        assert diagnostics[0]["operators"] == sum(len(group.operators) for group in groups)
        assert all(item["correctColumns"] and not item["failedImages"] and item["maxGroupOverflow"] == 0 for item in diagnostics)
        assert all(not item["badNames"] for item in diagnostics), [item["badNames"] for item in diagnostics]
        assert all("识别结果：" in item["text"] and "识别不完整" not in item["text"] for item in diagnostics)
        assert any("<特种>超长名称测试干员" in item["text"] for item in diagnostics)
        assert all(item["explanationCount"] == 0 for item in diagnostics)
        assert all(not any(text in item["text"] for text in ["位候选", "最低", "组内按潜能升序", "索引更新于", "使用上次成功获取的缓存", "测试<博士>"]) for item in diagnostics)
        labels = [label for item in diagnostics for label in item["labels"]]
        assert {"未持有", "1 潜", "满潜"} <= set(labels)
        diagnostics.clear()
        await cards.render_recruitment(replace(view, groups=(), tags=("群攻",), box_available=False, include_all=False))
        assert "--all" in diagnostics[0]["text"] and "没有四星" in diagnostics[0]["text"]
        assert not diagnostics[0]["labels"]
        diagnostics.clear()
        generic = RecruitmentView(("位移",), calculate_recruitment(pool, ["位移"]), 1000)
        await cards.render_recruitment(generic)
        assert not diagnostics[0]["labels"]
        assert "组内按潜能升序" not in diagnostics[0]["text"]
        diagnostics.clear()
        compact = replace(view, groups=calculate_recruitment(pool, tags), box_available=False)
        images = await cards.render_recruitment(compact)
        assert len(images) == 1
        positions = diagnostics[0]["positions"]
        assert positions[0]["y"] == positions[1]["y"] and positions[0]["x"] < positions[1]["x"]
        assert diagnostics[0]["explanationCount"] == 0
        for tag, stars in [("高级资深干员", {6}), ("资深干员", {5}), ("支援机械", {1}), ("新手", {2}), ("群攻", {3, 4, 5})]:
            diagnostics.clear()
            single = RecruitmentView((tag,), calculate_recruitment(pool, [tag], include_all=True), 1000, include_all=True)
            images = await cards.render_recruitment(single)
            assert len(images) == 1
            assert {rarity for item in diagnostics for rarity in item["stars"]} == stars
            assert all(not item["badNames"] and item["explanationCount"] == 0 for item in diagnostics)
    finally:
        await renderer.close()
