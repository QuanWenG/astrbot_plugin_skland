from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image

from skland.cards import render_garrison_ranking
from skland.config import config
from skland.garrison_layers import GarrisonLayerStats
from skland.garrison_ranking import GarrisonRanking, GarrisonRankMetric, GarrisonRankRow, GarrisonStrategyStats
from skland.image_output import image_output
from skland.renderer import renderer


@pytest.mark.asyncio
async def test_group_and_personal_cards_render_one_complete_image(tmp_path, monkeypatch):
    members = ["苍松", "海盐汽水", "晚星", "白桦", "林中来信", "小满", "候鸟", "蓝钟", "方糖", "回声"]
    rows = [GarrisonRankRow(index + 1, members[index % 10], f"测试博士{index + 1:02d}",
                320 - 10 * index, f"{82 - index}%", f"{102 - index}小时08分", 148 - index, 78 - index)
            for index in range(30)]
    rows[4] = GarrisonRankRow(5, "这是一个非常长的群名片<仍是纯文本>没有换行",
                              "博士名字同样很长需要省略而不能挤占杯数列", 280, "67%", "—", 52, 18)
    rows[5] = GarrisonRankRow(6, "", "只有游戏名", 270, "77%", "97小时08分", 143, 73)
    rows[6] = GarrisonRankRow(7, "只有QQ名", "", 260, "76%", "96小时08分", 142, 72)
    personal = GarrisonRankRow(42, "航路观察员", "测试博士", 0, "33%", "1小时09分", 4, 2)
    favorites = (
        GarrisonStrategyStats("band_amiya", 11, 8),
        GarrisonStrategyStats("band_dance", 10, 9),
        GarrisonStrategyStats("band_old_archive", 8, 5),
    )
    favorite_display = [
        ["band_amiya.png", "73%"], ["band_dance.png", "90%"], ["operator_empty.svg", "63%"],
    ]
    rows = [replace(row, favorite_strategies=favorites if index != 5 else ()) for index, row in enumerate(rows)]
    personal = replace(personal, favorite_strategies=favorites[:1])
    target_rows = [replace(row, strategy_stats=favorites[0]) for row in rows]
    target_personal = replace(personal, trophies=100, strategy_stats=favorites[0])
    streak_rows = [replace(row, longest_win_streak=40 - row.rank, current_win_streak=row.rank % 5) for row in rows]
    streak_personal = replace(personal, win_rate="0%", longest_win_streak=0, current_win_streak=0)
    renderer.configure(tmp_path)
    try:
        await renderer.start()
        create_context = renderer._browser.new_context
        layouts = []

        async def checked_context(**options):
            context = await create_context(**options)
            await context.route("https://**/*", lambda route: route.abort())
            close = context.close

            async def inspect():
                page, = context.pages
                layouts.append(await page.evaluate(r"""() => {
                    const all = selector => Array.from(document.querySelectorAll(selector));
                    const box = element => element.getBoundingClientRect();
                    const entries = all('.entry, .personal');
                    const pinned = document.querySelector('.pinned');
                    const avatarFile = image => image?.getAttribute('src').split('/').at(-1) ?? null;
                    const favoriteRows = all('.favorites');
                    const longestStreakCells = all('.metric-streak');
                    const currentStreakCells = all('.metric-current-streak');
                    return {
                        width: document.body.scrollWidth, height: document.body.scrollHeight,
                        entries: entries.length, text: document.body.innerText,
                        headline: document.querySelector('h1').innerText,
                        headlineAvatar: avatarFile(document.querySelector('h1 .strategy-avatar')),
                        lastBottom: box(entries.at(-1)).bottom,
                        pinnedCount: all('.pinned').length, pinnedRank: pinned?.dataset.rank,
                        pinnedText: pinned?.innerText, pinnedFirst: pinned?.nextElementSibling === entries[0],
                        pinnedDistinct: pinned && getComputedStyle(pinned).borderLeftColor !== getComputedStyle(entries[0]).borderLeftColor,
                        extraLabels: all('.scope, .count, .note, footer, .stamp').length,
                        identities: all('.identity').map(node => [
                            node.querySelector('strong').innerText, node.querySelector('small')?.innerText ?? null
                        ]),
                        namesStyled: all('.identity').every(node => {
                            const name = node.querySelector('strong'), game = node.querySelector('small');
                            return getComputedStyle(name).color === 'rgb(255, 255, 255)'
                                && (!game || (parseFloat(getComputedStyle(name).fontSize) > parseFloat(getComputedStyle(game).fontSize)
                                    && box(name).bottom <= box(game).top));
                        }),
                        assetsReady: all('img').every(image => image.naturalWidth > 0),
                        textOnly: !document.querySelector('.identity strong > *'),
                        clippedNames: all('.identity strong').some(name => name.scrollWidth > name.clientWidth),
                        measurementsFit: all(':is(.entry,.pinned) :is(.cups,.number,.duration)')
                          .every(cell => cell.scrollWidth <= cell.clientWidth + 1),
                        favoriteRows: favoriteRows.map(row => (
                            Array.from(row.querySelectorAll('.favorite')).map(item => (
                                [avatarFile(item.querySelector('img')), item.innerText]
                            ))
                        )),
                        emptyFavorites: all('.favorite-empty').length,
                        favoriteFont: parseFloat(getComputedStyle(document.querySelector('.favorite b')).fontSize),
                        favoritesFit: all('.favorite b').every(rate => box(rate).width <= box(rate.parentElement).width + 1),
                        labelsFit: all('.labels > span').every(label => label.scrollWidth <= label.clientWidth + 1),
                        favoritesInline: favoriteRows.every(favorites => {
                            const row = favorites.closest('.entry, .pinned, .profile');
                            return box(favorites).left >= box(row.querySelector('.identity')).right
                                && box(favorites).top >= box(row).top
                                && box(favorites).bottom <= box(row).bottom;
                        }),
                        rowHeights: all('.entry').map(row => box(row).height),
                        pinnedHeight: pinned ? box(pinned).height : null,
                        killCells: all('.metric-boss, .metric-hidden').length,
                        streakValues: all('.number.metric-streak').map(cell => cell.innerText),
                        currentStreakValues: all('.number.metric-current-streak').map(cell => cell.innerText),
                        streakColumnsAligned: longestStreakCells.length === currentStreakCells.length &&
                            longestStreakCells.every((cell, index) => {
                                const current = box(currentStreakCells[index]);
                                return current.left >= box(cell).right && current.top === box(cell).top;
                            }),
                        strategyRates: all('.strategy-rate').map(cell => cell.innerText.replace(/\s+/g, ' '))
                    }
                }"""))
                await close()

            monkeypatch.setattr(context, "close", inspect)
            return context

        monkeypatch.setattr(renderer._browser, "new_context", checked_context)
        for key, board in [
            ("top10", GarrisonRanking(rows[:10], 68, False, False, rows[2])),
            ("top30", GarrisonRanking(rows, 68, True, False, personal)),
            ("unranked", GarrisonRanking(rows[:10], 68, True, False)),
            ("personal", GarrisonRanking([personal], 68, True, True)),
            ("overall", GarrisonRanking([replace(rows[0], win_rate="99.99%"), *rows[1:10]], 68, False, False,
                                       replace(personal, trophies=100, win_rate="66.67%"),
                                       metric=GarrisonRankMetric.WIN_RATE, overall=True)),
            ("strategy-top30", GarrisonRanking(target_rows, 68, False, False, target_personal,
                                              metric=GarrisonRankMetric.WIN_RATE, strategy_id="band_amiya")),
            ("strategy-personal", GarrisonRanking([target_personal], 68, False, True,
                                                 metric=GarrisonRankMetric.WIN_RATE, strategy_id="band_amiya")),
            ("strategy-overall", GarrisonRanking([replace(target_rows[0], win_rate="99.99%"), *target_rows[1:10]],
                                                68, False, False, target_personal, metric=GarrisonRankMetric.WIN_RATE,
                                                overall=True, strategy_id="band_amiya", strategy_min_matches=17)),
            ("streak-top30", GarrisonRanking(streak_rows, 68, False, False, streak_personal,
                                             metric=GarrisonRankMetric.WIN_STREAK)),
            ("streak-personal", GarrisonRanking([streak_personal], 68, False, True,
                                                metric=GarrisonRankMetric.WIN_STREAK)),
            ("streak-overall", GarrisonRanking([replace(streak_rows[0], win_rate="99.99%"), *streak_rows[1:10]],
                                               68, False, False, streak_personal, metric=GarrisonRankMetric.WIN_STREAK,
                                               overall=True)),
        ]:
            content = await render_garrison_ranking(board)
            assert isinstance(content, bytes)
            (tmp_path / f"{key}.png").write_bytes(content)
            layout = layouts[-1]
            assert layout["width"] == (680 if board.personal else (920 if board.strategy_id else 1040))
            assert layout["entries"] == len(board.rows) and 0 < layout["height"] - layout["lastBottom"] <= 26
            assert layout["assetsReady"] and layout["measurementsFit"] and layout["textOnly"]
            assert layout["extraLabels"] == 0
            if board.strategy_min_matches is not None:
                assert f"上榜至少 {board.strategy_min_matches} 场" in layout["text"]
            assert not any(label in layout["text"] for label in (
                "统计范围", "仅本群", "本群成员中已有", "展示前", "入榜", "RANKED", "LOCAL ARCHIVE", "本季已采集战绩"))
            assert layout["namesStyled"]
            visible = ([board.pinned_row] if board.pinned_row else []) + board.rows
            expected_names = ([[row.doctor_name or "—", None] for row in visible] if board.overall else
                              [[row.member_name or "—", row.doctor_name or "—"] for row in visible])
            assert layout["identities"] == expected_names
            assert layout["favoritesFit"] and layout["favoritesInline"] and layout["labelsFit"]
            assert all(height <= 71 for height in layout["rowHeights"])
            if layout["pinnedHeight"] is not None:
                assert layout["pinnedHeight"] <= 78
            assert layout["emptyFavorites"] == sum(not row.favorite_strategies for row in visible)
            assert layout["favoriteRows"] == [
                favorite_display[:len(row.favorite_strategies)] for row in visible
            ]
            if board.metric == GarrisonRankMetric.WIN_STREAK:
                assert "最长连胜" in layout["text"] and "当前连胜" in layout["text"]
                assert layout["streakValues"] == [str(row.longest_win_streak) for row in visible]
                assert layout["currentStreakValues"] == [str(row.current_win_streak) for row in visible]
                assert layout["streakColumnsAligned"] and layout["killCells"] == 0
                assert all(label not in layout["text"] for label in ("BOSS 击杀", "隐秘击杀"))
            else:
                assert not layout["streakValues"] and not layout["currentStreakValues"]
            assert all(name not in layout["text"] for name in ("众志合一", "溃心领域", "band_old_archive"))
            if board.strategy_id:
                assert "策略胜率" in layout["headline"] and layout["headlineAvatar"] == "band_amiya.png"
                assert layout["strategyRates"] == ["72.73% 11 场"] * len(visible)
                assert layout["killCells"] == 0
            else:
                assert layout["headlineAvatar"] is None and not layout["strategyRates"]
                if board.metric != GarrisonRankMetric.WIN_STREAK:
                    assert all(label in layout["text"] for label in ("BOSS 击杀", "隐秘击杀"))
            assert all(label in layout["text"] for label in ("综合胜率", "游戏时长", "奖杯"))
            if board.personal:
                assert "本群第 42 名" in layout["text"] and "68" not in layout["text"]
                assert "航路观察员" in layout["text"] and "1小时09分" in layout["text"]
                assert layout["pinnedCount"] == 0
            else:
                assert layout["pinnedCount"] == 1 and layout["pinnedFirst"] and layout["pinnedDistinct"]
                if board.pinned_row:
                    assert layout["pinnedRank"] == str(board.pinned_row.rank)
                    assert all(value in layout["pinnedText"] for value in ("我的排名",
                        board.pinned_row.doctor_name, board.pinned_row.win_rate, board.pinned_row.duration))
                    if not board.overall:
                        assert board.pinned_row.member_name in layout["pinnedText"]
                else:
                    assert layout["pinnedText"] == "我的排名 · 暂无排名" and not layout.get("pinnedRank")
                assert layout["clippedNames"] and "—" in layout["text"]
                if board.overall:
                    assert f"{board.metric.label}总榜" in layout["text"] and "99.99%" in layout["text"]
                    assert all(name not in layout["text"] for name in ("QQ 昵称", "航路观察员", "苍松"))
                else:
                    assert "<仍是纯文本>" in layout["text"]
                assert f"测试博士{len(board.rows):02d}" in layout["text"]
            with Image.open(BytesIO(content)) as picture:
                original = picture.size
                assert picture.height == pytest.approx(layout["height"] * 1.5, abs=1)
            for platform in ("qq_official", "qq_official_webhook"):
                with monkeypatch.context() as delivery:
                    if platform.endswith("webhook"):
                        delivery.setattr(config, "qq_image_max_side", 1600)
                    compressed = image_output.prepare(platform, content, "card")
                    with Image.open(BytesIO(compressed)) as picture:
                        assert picture.format == "JPEG" and len(compressed) <= config.qq_image_max_bytes
                        assert max(picture.size) <= config.qq_image_max_side
                        assert picture.width / picture.height == pytest.approx(original[0] / original[1], abs=.003)
                        if platform == "qq_official":
                            font_pixels = layout["favoriteFont"] * 1.5 * (picture.height / original[1])
                            assert font_pixels >= 15
                            (tmp_path / f"{key}-qq.jpg").write_bytes(compressed)
        assert len(layouts) == 11
    finally:
        await renderer.close()


@pytest.mark.asyncio
async def test_layer_boards_render_averages_core_icons_and_cutoff(tmp_path, monkeypatch):
    cores = (
        GarrisonLayerStats("yanShip", 34, 15300),
        GarrisonLayerStats("sargonShip", 20, 7600),
        GarrisonLayerStats("kjeragShip", 14, 4900),
    )
    first = GarrisonRankRow(1, "苍松", "航路观察员", 212, "76%", "25小时", 35, 2,
                            layer_stats=GarrisonLayerStats(None, 68, 28941), favorite_cores=cores)
    second = replace(first, rank=2, member_name="海盐汽水", doctor_name="明日方舟博士",
                     layer_stats=GarrisonLayerStats(None, 52, 20706),
                     favorite_cores=(GarrisonLayerStats("ursusShip", 26, 10660),
                                     GarrisonLayerStats("yanShip", 16, 6240),
                                     GarrisonLayerStats("egirShip", 10, 3600)))
    third = replace(first, rank=3, member_name="林中来信", doctor_name="长夜临光",
                    layer_stats=GarrisonLayerStats(None, 32, 10650), favorite_cores=cores[:1])
    fourth = replace(first, rank=4, member_name="超长群名片需要省略且不能遮挡层数", doctor_name="晚星",
                     layer_stats=GarrisonLayerStats(None, 26, 3180), favorite_cores=())
    large = tuple(GarrisonLayerStats(key, 12, 14815) for key in ("victoriaShip", "lethaniaShip", "kazimierzShip"))
    own = replace(first, rank=12, favorite_cores=large, layer_stats=GarrisonLayerStats("victoriaShip", 12, 14815))
    group = GarrisonRanking([first, second, third, fourth], 4, False, False, second,
                            metric=GarrisonRankMetric.LAYERS, layer_min_matches=21)
    personal = replace(group, rows=[own], pinned_row=None, personal=True, bond_id="victoriaShip")
    overall = replace(group, overall=True, pinned_row=None, bond_id="preciShip", layer_min_matches=10)
    renderer.configure(tmp_path)
    try:
        await renderer.start()
        new_context = renderer._browser.new_context
        layouts = []

        async def inspect_context(**options):
            context = await new_context(**options)
            await context.route("https://**/*", lambda route: route.abort())
            close = context.close

            async def inspect():
                page, = context.pages
                layouts.append(await page.evaluate("""() => {
                    const all = s => Array.from(document.querySelectorAll(s));
                    const rect = e => e.getBoundingClientRect();
                    const title = document.querySelector('h1');
                    const cutoff = document.querySelector('.layer-threshold');
                    const text = document.createRange();
                    text.selectNodeContents(title);
                    return {
                        text: document.body.innerText,
                        headline: title.innerText,
                        assets: all('img').every(i => i.naturalWidth > 0),
                        cores: all('.cores').map(el => Array.from(el.querySelectorAll('.core')).map(c =>
                            [c.querySelector('small').innerText, c.querySelector('b').innerText])),
                        averages: all('.metric-layers').map(n => n.innerText),
                        counts: all('.layer-count').map(n => n.innerText),
                        fit: text.getBoundingClientRect().right <= rect(cutoff).left
                             && all('.grid,.core,.number,.labels > span,h1').every(el => el.scrollWidth <= el.clientWidth + 1),
                        noOverlap: all('.core').every(el => rect(el).left >= rect(el.closest('.cores')).left
                            && rect(el).right <= rect(el.closest('.cores')).right + 1),
                        width: document.body.scrollWidth
                    };
                }"""))
                await close()

            monkeypatch.setattr(context, "close", inspect)
            return context

        monkeypatch.setattr(renderer._browser, "new_context", inspect_context)
        for name, board in [("group", group), ("personal", personal), ("overall", overall)]:
            content = await render_garrison_ranking(board)
            (tmp_path / f"layers-{name}.png").write_bytes(content)
            layout = layouts[-1]
            assert layout["fit"] and layout["noOverlap"] and layout["assets"]
            assert layout["width"] == (680 if board.personal else 1040)
            assert not any(label in layout["text"] for label in (
                "多人终极模拟", "所有达标盟约求和", "加同局达标小盟约", "只计自身"))
            assert f"上榜至少 {board.layer_min_matches} 局" in layout["text"]
            assert "常用策略" not in layout["text"] and "有效局数" in layout["text"]
            visible = ([board.pinned_row] if board.pinned_row else []) + board.rows
            assert layout["averages"] == [row.layer_stats.formatted for row in visible]
            assert layout["counts"] == [str(row.layer_stats.matches) for row in visible]
        assert layouts[0]["cores"][1] == [["炎", "450"], ["萨尔贡", "380"], ["谢拉格", "350"]]
        assert layouts[0]["cores"][-1] == [] and "我的排名" in layouts[0]["text"]
        assert layouts[0]["headline"] == "本群层数排行"
        assert layouts[1]["headline"] == "我的群层数排名 · 维多利亚" and "接续名次" in layouts[1]["text"]
        assert layouts[2]["headline"] == "层数总榜 · 精准" and "苍松" not in layouts[2]["text"]
    finally:
        await renderer.close()
