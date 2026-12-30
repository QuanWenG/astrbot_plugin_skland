from datetime import datetime
from math import ceil, floor, log10

from pydantic import AnyUrl as Url

from .config import RES_DIR, TEMPLATES_DIR, config
from .filters import (
    war_echoes_asset, war_echoes_rating_asset, war_echoes_stage_asset,
    war_echoes_potential_asset, format_war_echoes_date, format_war_echoes_duration,
    ark_profession_icon_url,
    ark_rarity_icon_url,
    ark_roster_lh_url,
    ark_roster_light_url,
    ark_skin_portrait_url,
    ark_uniequip_icon_url,
    charId_to_avatarUrl,
    garrison_avatar_url,
    garrison_asset_url,
    ark_skill_icon_url,
    garrison_portrait_url,
    garrison_equipment_icon,
    garrison_band_icon,
    garrison_bond_icon,
    garrison_trophy_icon,
    garrison_decoration,
    charId_to_portraitUrl,
    format_date_ymd,
    format_money_wan,
    format_stamina_time,
    format_timestamp,
    format_timestamp_md,
    format_timestamp_str,
    get_domain_info,
    get_equip_rarity_color,
    get_profession_icon,
    get_property_icon,
    get_rarity_color,
    loads_json,
    time_to_next_4am,
    time_to_next_monday_4am,
)
from .models import Character
from .garrison import (
    BOND_COLUMNS, GRID_COLUMNS, IMAGE_WIDTH, MAX_IMAGE_HEIGHT, build_garrison_pages, format_garrison_win_rate,
)
from .garrison_assets import read_band_resources, resolve_band_resources, resolve_bond_resources, resolve_equipment_resources
from .garrison_dps import DpsReport
from .garrison_dps_engine import DPS_SAMPLE_SECONDS
from .garrison_layers import layer_bonds, layer_thresholds
from .garrison_ranking import GarrisonRanking, GarrisonRankMetric
from .schemas.arknights.garrison import GarrisonHistory
from .schemas.help import help_view, help_layout
from .renderer import template_to_pic
from .recruitment import recruitment_sections
from .schemas.arknights.recruitment import RecruitmentView
from .schemas import (
    EfGachaView, BoundRolesCard, WarEchoesView,
    ArkCard,
    Clue,
    EfGroupedGachaRecord,
    EndfieldCard,
    GroupedGachaRecord,
    PlayerBase,
    OperatorRoster,
    RogueData,
)


async def render_help(query: str, version: str, admin: bool) -> bytes:
    view = help_view(query, version, admin)
    template = "help_overview" if view.function is None else "help_detail"
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR), template_name=template + ".html.jinja2",
        templates={"props": view, "layout": help_layout}, pages={"viewport": {"width": 706, "height": 1}},
        device_scale_factor=1.5, readiness="resources", type="png",
    )


async def render_recruitment(view: RecruitmentView) -> list[bytes]:
    image = await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="recruitment.html.jinja2",
        templates={
            "view": view, "sections": recruitment_sections(view),
            "placeholder": (RES_DIR / "images/garrison/operator_empty.svg").as_uri(),
            "rarity_colors": {1: "#aeb9bd", 2: "#a9d169", 3: "#75c5ec", 4: "#c1a5f1", 5: "#efd083", 6: "#ffa264"},
        },
        filters={"recruitment_avatar": garrison_avatar_url},
        pages={"viewport": {"width": 706, "height": 1}},
        device_scale_factor=1.5, readiness="resources",
        type="jpeg", quality=config.roster_jpeg_quality,
        screenshot_timeout=config.render_timeout,
    )
    return [image]


async def render_operator_roster(
    *, props: OperatorRoster, background_image: str | Url | None
) -> bytes:
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="operator_roster.html.jinja2",
        templates={"props": props, "background_image": background_image},
        filters={
            "ark_profession_icon_url": ark_profession_icon_url,
            "ark_rarity_icon_url": ark_rarity_icon_url,
            "ark_roster_lh_url": ark_roster_lh_url,
            "ark_roster_light_url": ark_roster_light_url,
            "ark_skin_portrait_url": ark_skin_portrait_url,
            "ark_uniequip_icon_url": ark_uniequip_icon_url,
        },
        pages={
            "viewport": {"width": 706, "height": 1},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout,
        readiness="resources",
        type=config.roster_render_format,
        quality=(
            config.roster_jpeg_quality
            if config.roster_render_format == "jpeg"
            else None
        ),
    )


async def render_ark_card(props: ArkCard, bg: str | Url) -> bytes:
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="ark_card.html.jinja2",
        templates={
            "now_ts": datetime.now().timestamp(),
            "background_image": bg,
            "status": props.status,
            "employed_chars": len(props.chars),
            "skins": len(props.skins),
            "building": props.building,
            "medals": props.medal.total,
            "assist_chars": props.assistChars,
            "recruit_finished": props.recruit_finished,
            "recruit_max": len(props.recruit),
            "recruit_complete_time": props.recruit_complete_time,
            "campaign": props.campaign,
            "routine": props.routine,
            "tower": props.tower,
            "training_char": props.trainee_char,
        },
        filters={
            "format_timestamp": format_timestamp,
            "time_to_next_4am": time_to_next_4am,
            "time_to_next_monday_4am": time_to_next_monday_4am,
        },
        pages={
            "viewport": {"width": 706, "height": 1160},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        screenshot_timeout=config.render_timeout,
    )


async def render_rogue_card(props: RogueData, bg: str | Url, *, server_name: str | None = None) -> bytes:
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="rogue.html.jinja2",
        templates={
            "background_image": bg,
            "topic_img": props.topic_img,
            "topic": props.topic,
            "now_ts": datetime.now().timestamp(),
            "career": props.career,
            "game_user_info": props.gameUserInfo,
            "server_name": server_name,
            "history": props.history,
        },
        filters={
            "format_timestamp_str": format_timestamp_str,
            "charId_to_avatarUrl": charId_to_avatarUrl,
            "charId_to_portraitUrl": charId_to_portraitUrl,
        },
        pages={
            "viewport": {"width": 2200, "height": 1},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout,
    )


async def render_garrison_history(
    history: GarrisonHistory, nickname: str, *, max_height: int = MAX_IMAGE_HEIGHT,
    favored: bool = False, show_all: bool = False,
) -> list[bytes]:
    """Render the selected matches in the local four-column layout."""
    images = []
    placeholder = (RES_DIR / "images/garrison/operator_empty.svg").as_uri()
    pages = build_garrison_pages(history, nickname, max_height=max_height, favored=favored, show_all=show_all)
    overview = pages[0].overview
    band_ids = {record["band_id"] for page in pages for record in page.records}
    band_ids.update(item["id"] for item in overview["strategies"])
    bond_ids = {bond["id"] for page in pages for record in page.records for bond in record["bonds"]}
    bond_ids.update(item["id"] for item in overview["bonds"])
    bands = await resolve_band_resources(band_ids)
    bonds = await resolve_bond_resources(bond_ids)
    item_ids = {equip["id"] for page in pages for record in page.records for unit in record["squad"] for equip in (unit["equips"] or [])}
    equipment = await resolve_equipment_resources(item_ids)
    for page in pages:
        images.append(await template_to_pic(
            template_path=str(TEMPLATES_DIR),
            template_name="garrison.html.jinja2",
            templates={"page": page, "placeholder": placeholder,
                       "image_width": IMAGE_WIDTH, "grid_columns": GRID_COLUMNS,
                       "bond_columns": BOND_COLUMNS, "bond_resources": bonds, "band_resources": bands,
                       "equipment_resources": equipment},
            filters={"garrison_avatar_url": garrison_avatar_url,
                     "garrison_portrait_url": garrison_portrait_url,
                     "garrison_equipment_icon": lambda item_id: garrison_equipment_icon(item_id, equipment.get(item_id, {}).get("iconUrl", "")),
                     "garrison_trophy_icon": garrison_trophy_icon,
                     "garrison_decoration": garrison_decoration,
                     "garrison_bond_icon": lambda bond_id: garrison_bond_icon(bond_id, bonds.get(bond_id, {}).get("iconUrl", "")),
                     "garrison_band_icon": lambda band_id: garrison_band_icon(band_id, bands.get(band_id, {}).get("iconUrl", ""))},
            pages={"viewport": {"width": IMAGE_WIDTH, "height": 1}, "base_url": f"file://{TEMPLATES_DIR}"},
            screenshot_timeout=config.render_timeout,
            readiness="resources",
        ))
    return images


async def render_garrison_detail(view) -> bytes:
    width = 1080 if view.is_detail else 706
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR), template_name="garrison_detail.html.jinja2",
        templates={"view": view, "records": view.records, "show_summary": not view.is_detail,
                   "page_width": width},
        filters={"garrison_asset_url": garrison_asset_url, "ark_skill_icon_url": ark_skill_icon_url,
                 "format_timestamp_str": format_timestamp_str},
        pages={"viewport": {"width": width, "height": 1}},
        device_scale_factor=1.5, type="png", readiness="resources",
    )


def _garrison_dps_chart(report: DpsReport) -> dict | None:
    colors = ("#ffcf74", "#48e4bf", "#75b7ff", "#c1a1ff", "#ff8e92", "#d4e881",
              "#53d4ee", "#f4a4d6", "#f19a62", "#96e399", "#b5c7db", "#8c94ff")
    dash_patterns = ("none", "8 4", "2 4", "8 4 2 4")
    ranked = [(rank, row) for rank, row in enumerate(report.rows, 1) if row.dps_series]
    if not ranked:
        return None

    elapsed = report.elapsed
    peak = max(max(row.dps_series) for _, row in ranked)
    min_step = max(0.1, peak / 4)
    magnitude = 10 ** floor(log10(min_step))
    step = next(value * magnitude for value in (1, 2, 2.5, 5, 10) if value * magnitude >= min_step)
    intervals = max(2, ceil(peak / step))
    ceiling = intervals * step
    y_labels = [f"{i * step:,.2f}".rstrip("0").rstrip(".") for i in range(intervals + 1)]
    # Allow for thousands separators on large bursts and fractional times at the right edge.
    left = max(62, 12 + 9 * max(map(len, y_labels)))
    right, top, bottom = 804, 13, 224

    def x_position(seconds: float) -> float:
        return left + seconds / elapsed * (right - left)

    def y_position(dps: float) -> float:
        return bottom - dps / ceiling * (bottom - top)

    time_step = next(value for value in (0.25, 0.5, 1, 2, 5, 10, 15, 20, 30, 60) if value >= elapsed / 6)
    tick_times = [i * time_step for i in range(ceil(elapsed / time_step)) if i * time_step < elapsed * 0.92]
    tick_times.append(elapsed)
    lines = []
    coincident_lines = {}
    for index, (rank, row) in enumerate(ranked):
        pattern, color = divmod(index, len(colors))
        dash = dash_patterns[pattern % len(dash_patterns)]
        samples = row.dps_series
        sample_times = [(start + min(start + DPS_SAMPLE_SECONDS, elapsed)) / 2
                        for start in range(0, len(samples) * DPS_SAMPLE_SECONDS, DPS_SAMPLE_SECONDS)]
        times = [0, *sample_times, elapsed]
        values = [samples[0], *samples, samples[-1]]
        points = " ".join(f"{x_position(t):.2f},{y_position(dps):.2f}" for t, dps in zip(times, values, strict=True))
        line = {"rank": rank, "slot": row.slot, "name": row.name, "color": colors[color], "points": points,
                "dash": dash, "legend_dash": dash, "offset": 0}
        lines.append(line)
        coincident_lines.setdefault(points, []).append(line)
    for group in coincident_lines.values():
        if len(group) > 1:
            # Draw coincident curves in alternating colors at their original coordinates.
            for index, line in enumerate(group):
                line.update(dash=f"7 {7 * (len(group) - 1)}", offset=-7 * index)
    return {
        "left": left, "right": right, "top": top, "bottom": bottom,
        "sample_seconds": DPS_SAMPLE_SECONDS,
        "x_ticks": [(x_position(seconds), f"{seconds:.2f}".rstrip("0").rstrip(".") + " s") for seconds in tick_times],
        "y_ticks": [(y_position(i * step), label) for i, label in enumerate(y_labels)],
        "lines": lines,
        "colors": {line["slot"]: line["color"] for line in lines},
        "missing": [row.name for row in report.rows if not row.dps_series],
    }


async def render_garrison_dps(report: DpsReport, nickname: str, index: int) -> bytes:
    width = 940
    peak = max((row.dps or 0 for row in report.rows), default=0)
    boss_avatar = ""
    portrait_id = report.target.portrait_id
    if portrait_id:
        for key in (portrait_id, portrait_id.removesuffix("_2")):
            portrait = RES_DIR / "garrison_dps" / "boss" / f"{key}.png"
            if portrait.is_file():
                boss_avatar = portrait.as_uri()
                break
    equipment = await resolve_equipment_resources({item.id for row in report.rows for item in row.equipment})
    bonds = await resolve_bond_resources({key for key, _, _ in report.bonds})
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR), template_name="garrison_dps.html.jinja2",
        templates={"report": report, "game_name": nickname, "index": index, "peak": peak,
                   "chart": _garrison_dps_chart(report),
                   "image_width": width, "equipment": equipment, "bond_resources": bonds, "boss_avatar": boss_avatar,
                   "placeholder": (RES_DIR / "images/garrison/operator_empty.svg").as_uri()},
        filters={"garrison_avatar_url": garrison_avatar_url, "garrison_decoration": garrison_decoration,
                 "garrison_equipment_icon": lambda item: garrison_equipment_icon(item, equipment.get(item, {}).get("iconUrl", "")),
                 "garrison_bond_icon": lambda key: garrison_bond_icon(key, bonds.get(key, {}).get("iconUrl", ""))},
        pages={"viewport": {"width": width, "height": 1}}, device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout,
        readiness="resources",
    )


async def render_garrison_ranking(board: GarrisonRanking) -> bytes:
    width = 920 if board.strategy_id else 1040
    by_layers = board.metric == GarrisonRankMetric.LAYERS
    if board.personal:
        width = 680
    rows = [board.pinned_row, *board.rows] if board.pinned_row else board.rows
    strategy_ids = {stat.strategy_id for row in rows for stat in row.favorite_strategies}
    if board.strategy_id:
        strategy_ids.add(board.strategy_id)
    avatar_placeholder = (RES_DIR / "images/garrison/operator_empty.svg").as_uri()
    strategy_avatars = {
        strategy_id: garrison_band_icon(strategy_id, local_only=True) or avatar_placeholder
        for strategy_id in strategy_ids
    }
    strategy_names = {
        strategy_id: name.strip()
        for strategy_id, resource in read_band_resources().items()
        if isinstance(name := resource.get("name"), str) and name.strip()
    } if strategy_ids else {}
    bonds = layer_bonds() if by_layers else {}
    title = board.title
    layer_rule = "所有达标盟约求和"
    if board.bond_id:
        target = bonds[board.bond_id]
        title += f" · {target['name']}"
        threshold = layer_thresholds()[board.bond_id]
        layer_rule = f"{target['name']}超过 {threshold} 层，" + ("加同局达标小盟约" if target["core"] else "只计自身")
    if board.strategy_id is not None:
        if board.overall:
            title = "策略胜率总榜"
        elif board.personal:
            title = "我的群策略胜率排名"
        else:
            title = "本群策略胜率排行"
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR), template_name="garrison_ranking.html.jinja2",
        templates={"board": board, "width": width, "title": title, "strategy_names": strategy_names,
                   "strategy_avatars": strategy_avatars, "avatar_placeholder": avatar_placeholder,
                   "bonds": bonds, "layer_rule": layer_rule},
        filters={"garrison_decoration": garrison_decoration, "garrison_trophy_icon": garrison_trophy_icon,
                 "garrison_win_rate": format_garrison_win_rate, "garrison_bond_icon": garrison_bond_icon},
        pages={"viewport": {"width": width, "height": 1}}, device_scale_factor=1.5,
        readiness="resources", screenshot_timeout=config.render_timeout,
    )


async def render_rogue_info(
    props: RogueData, bg: str | Url, id: int, is_favored: bool
) -> bytes:
    record = props.history.select_record(id, favored=is_favored)
    if record is None:
        records = props.history.favourRecords if is_favored else props.history.records
        label = "收藏战绩" if is_favored else "战绩"
        raise ValueError(f"{label}序号无效，当前共 {len(records or [])} 局")
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="rogue_info.html.jinja2",
        templates={
            "id": id,
            "record": record,
            "is_favored": is_favored,
            "background_image": bg,
            "topic_img": props.topic_img,
            "topic": props.topic,
            "now_ts": datetime.now().timestamp(),
            "career": props.career,
            "game_user_info": props.gameUserInfo,
            "history": props.history,
        },
        filters={
            "format_timestamp_str": format_timestamp_str,
            "charId_to_avatarUrl": charId_to_avatarUrl,
            "charId_to_portraitUrl": charId_to_portraitUrl,
            "loads_json": loads_json,
        },
        pages={
            "viewport": {"width": 1100, "height": 1},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout,
    )


async def render_clue_board(props: Clue):
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="clue.html.jinja2",
        templates={
            "clue": props,
        },
        pages={
            "viewport": {"width": 1100, "height": 1},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout,
    )


async def render_gacha_history(
    props: GroupedGachaRecord,
    char: Character,
    avatar_url: str,
    begin: int | None = None,
    limit: int | None = None,
) -> bytes:
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="gacha.html.jinja2",
        templates={
            "record": props,
            "nickname": char.nickname,
            "channel_master_id": char.channel_master_id,
            "avatar_url": avatar_url,
            "level": char.level,
            "start_index": begin,
            "end_index": limit,
        },
        filters={
            "charId_to_avatarUrl": charId_to_avatarUrl,
            "format_timestamp_md": format_timestamp_md,
        },
        pages={
            "viewport": {"width": 720, "height": 1},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout,
    )


async def render_ef_gacha_history(props: EfGachaView) -> list[bytes]:
    from .resourcesync import ef_item_icon_data

    return await template_to_pic(
        template_path=str(TEMPLATES_DIR), template_name="ef_gacha.html.jinja2",
        templates={"props": props},
        filters={"format_timestamp_md": format_timestamp_md, "ef_item_icon_url": ef_item_icon_data.get_icon},
        pages={"viewport": {"width": 800, "height": 1600}}, device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout, readiness="resources",
        pagination={"maxHeight": 1600, "maxPools": config.ef_gacha_render_max},
    )


async def render_ef_card(
    props: EndfieldCard, bg: str | Url, show_all: bool = False, is_simple: bool = False
) -> bytes:
    # 预处理角色列表：根据 show_all 决定是否过滤
    if show_all:
        filtered_chars = props.chars
    else:
        # 按 config.charIds 过滤并保持顺序
        char_map = {char.charData.id: char for char in props.chars}
        filtered_chars = [
            char_map[cid] for cid in props.config.charIds if cid in char_map
        ]

    # 提取总控中枢等级
    control_center_level = 0
    for room in props.spaceShip.rooms:
        if room.type == 0:
            control_center_level = room.level
            break

    # 汇总所有据点的 trchestCount（储藏箱总数）
    total_trchest_count = sum(
        collection.trchestCount
        for domain in props.domain
        for collection in domain.collections
    )
    # 汇总所有据点的 puzzleCount（醚质总数）
    total_puzzle_count = sum(
        collection.puzzleCount
        for domain in props.domain
        for collection in domain.collections
    )
    # 计算理智恢复剩余时间
    current_ts = (
        float(props.currentTs) if props.currentTs else datetime.now().timestamp()
    )
    max_ts = float(props.dungeon.maxTs) if props.dungeon.maxTs else current_ts
    stamina_remaining_seconds = max(0, max_ts - current_ts)

    # 计算理智进度百分比
    cur_stamina = int(props.dungeon.curStamina) if props.dungeon.curStamina else 0
    max_stamina = int(props.dungeon.maxStamina) if props.dungeon.maxStamina else 1
    stamina_percent = (
        min(100, (cur_stamina / max_stamina) * 100) if max_stamina > 0 else 0
    )

    # Simple 背景模式：命令行参数优先于配置
    simple_bg_enabled = is_simple or config.endfield_background_simple
    simple_bg = (
        RES_DIR / "images" / "background" / "endfield" / "simple" / "simple_bg.png"
    ).as_posix()
    simple_bg_top = (
        RES_DIR / "images" / "background" / "endfield" / "simple" / "simple_bg_top.png"
    ).as_posix()

    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="endfield_card.html.jinja2",
        templates={
            "now_ts": datetime.now().timestamp(),
            "background_image": bg,
            "simple_bg_enabled": simple_bg_enabled,
            "simple_bg": simple_bg,
            "simple_bg_top": simple_bg_top,
            "chars": filtered_chars,
            "base": props.base,
            "dungeon": props.dungeon,
            "bpSystem": props.bpSystem,
            "dailyMission": props.dailyMission,
            "weeklyMission": props.weeklyMission,
            "achieve": props.achieve,
            "domain": props.domain,
            "control_center_level": control_center_level,
            "total_trchest_count": total_trchest_count,
            "total_puzzle_count": total_puzzle_count,
            "stamina_remaining_seconds": stamina_remaining_seconds,
            "stamina_percent": stamina_percent,
        },
        filters={
            "format_timestamp": format_timestamp,
            "format_stamina_time": format_stamina_time,
            "format_date_ymd": format_date_ymd,
            "get_domain_info": get_domain_info,
            "get_rarity_color": get_rarity_color,
            "get_equip_rarity_color": get_equip_rarity_color,
            "get_profession_icon": get_profession_icon,
            "format_money_wan": format_money_wan,
            "get_property_icon": get_property_icon,
        },
        pages={
            "viewport": {"width": 706, "height": 1},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        screenshot_timeout=config.render_timeout,
    )


async def render_bound_roles_card(props: BoundRolesCard) -> bytes:
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="bound_roles.html.jinja2",
        templates={"props": props},
        pages={
            "viewport": {"width": 706, "height": 1},
            "base_url": f"file://{TEMPLATES_DIR}",
        },
        device_scale_factor=1.5,
        screenshot_timeout=config.render_timeout,
        type="png",
    )


async def render_ef_war_echoes(props: WarEchoesView) -> bytes:
    return await template_to_pic(
        template_path=str(TEMPLATES_DIR),
        template_name="ef_war_echoes.html.jinja2",
        templates={"view": props},
        filters={
            "war_echoes_asset": war_echoes_asset,
            "war_echoes_rating_asset": war_echoes_rating_asset,
            "war_echoes_stage_asset": war_echoes_stage_asset,
            "war_echoes_potential_asset": war_echoes_potential_asset,
            "get_property_icon": get_property_icon,
            "get_rarity_color": get_rarity_color,
            "format_war_echoes_date": format_war_echoes_date,
            "format_war_echoes_duration": format_war_echoes_duration,
        },
        pages={
            "viewport": {"width": 422, "height": 1},
            "base_url": TEMPLATES_DIR.as_uri(),
        },
        device_scale_factor=2,
        screenshot_timeout=config.render_timeout,
        readiness="resources",
    )
