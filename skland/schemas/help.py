"""Local command catalog for the AstrBot help cards."""
from dataclasses import dataclass, replace

from markupsafe import Markup, escape


@dataclass(frozen=True)
class HelpItem:
    key: str
    func: str
    trigger_condition: str
    brief_des: str
    detail_des: str
    trigger_method: str = "绑定对应游戏角色"
    category: str = ""
    category_title: str = ""
    index: int = 0


@dataclass(frozen=True)
class HelpSection:
    category: str
    title: str
    subtitle: str
    items: tuple[HelpItem, ...]


@dataclass(frozen=True)
class HelpView:
    version: str
    sections: tuple[HelpSection, ...]
    function: HelpItem | None
    showing_hidden: bool
    variant: str
    name: str = "森空岛助手"
    markdown: bool = False

    @property
    def help_command(self):
        return "/sk help menu" if self.function else "/sk help"

    @property
    def function_count(self):
        return sum(len(section.items) for section in self.sections)


def help_layout(text, markdown=False):
    return Markup("<br>").join(escape(line) for line in text.splitlines())


CATALOG = (
    HelpSection("account", "账号与角色", "开始使用", (
        HelpItem("bind", "账号绑定", "/扫码绑定", "添加账号或更新凭证",
                 "/扫码绑定\n/森空岛解绑\n扫码后按提示确认。请勿在群里发送 token 或 cred。", "无需预先绑定"),
        HelpItem("char", "角色切换", "/sk char", "查看或切换默认角色",
                 "/sk char set ark 2\n/sk char set ef 1\n/角色更新\n绑定后可分别设置两个游戏的默认角色。"),
        HelpItem("sign", "每日签到", "/明日方舟签到", "双游戏签到与结果查询",
                 "/明日方舟签到\n/签到详情\n/终末地签到\n/终末地签到详情"),
    )),
    HelpSection("arknights", "明日方舟", "ARKNIGHTS", (
        HelpItem("card", "角色卡", "/sk card", "查看理智、基建和助战",
                 "/sk card -r 2\n/sk clue\n回复角色卡发送 /background 可查看原背景。"),
        HelpItem("box", "方舟干员", "/方舟干员 六星", "按星级、职业、潜能和练度筛选",
                 "/方舟干员 未拥有 六星\n/方舟干员 近卫 满潜 练度\n/方舟干员 --rarity 五 页 2\n"
                 "星级支持一至六或数字。不同条件同时生效，每次仅发送指定页，默认第一页。"),
        HelpItem("recruit", "公招识别", "/公招识别", "识别截图或直接输入 TAG",
                 "/公招识别 近战位 输出\n/公招识别 --all\n可附带截图或回复图片。", "未绑定也可查询组合"),
        HelpItem("rogue", "集成战略", "/树海肉鸽", "主题战绩与收藏单局",
                 "/树海肉鸽\n/战绩详情 1\n/收藏战绩详情 2\n详情序号从 1 开始，收藏独立编号。"),
        HelpItem("garrison", "卫戍协议", "/卫戍协议", "查看最近战绩、同局队友与生涯",
                 "/卫戍协议 -a 查看全部归档\n/卫戍协议 -i 1 查看第一局\n/卫戍协议 -f -i 2 查看收藏第二局\n"
                 "/卫戍协议 -c 查看生涯\n@ 他人仅查询其默认角色，不会加入本群排行。"),
        HelpItem("rank", "卫戍排行与 DPS", "/卫戍协议 DPS 1", "模拟单局输出，查询群榜与总榜",
                 "/卫戍协议 DPS 1\n/卫戍协议排行 胜率\n/卫戍协议总榜\n/卫戍协议层数排行 炎 我\n/卫戍协议层数总榜 精准\n"
                 "层数榜可省略盟约名，只统计多人终极模拟。\nDPS 始终对应默认列表的最近 20 局，结果为模拟值。"),
        HelpItem("gacha", "方舟抽卡", "/方舟抽卡记录", "寻访记录与六星统计",
                 "/方舟抽卡记录 -b -3\n/导入抽卡记录 <小黑盒导出链接>\n查不到干员时先更新资源再导入。"),
        HelpItem("channel", "动态频道", "/动态频道", "查看自己的罗德岛动态与点赞",
                 "/动态频道 -p 2 查看第二页\n/动态频道 -a 查看全部\n/动态频道 -f -i 2 查看我的赞第二条\n"
                 "回复详情用 /img 取图，音乐帖用 /audio 查看官方入口。", "仅本人扫码或 token 绑定的方舟角色"),
    )),
    HelpSection("endfield", "明日方舟：终末地", "ENDFIELD", (
        HelpItem("zmd2026", "终末地年报", "/zmd2026", "2026 年干员、养成、抽卡与高难回顾",
                 "/zmd2026 -r 2\n/zmd2026 @群友\n别名 /ef2026、/终末地2026。私聊 /导入小黑盒 小黑盒ID 补充历史。"),
        HelpItem("efcard", "终末地角色", "/sk efcard", "角色、养成与体力信息",
                 "/sk efcard -r 2\n/sk efcard -a"),
        HelpItem("efgacha", "终末地抽卡", "/终末地抽卡记录", "重构寻访与武器申领分期统计",
                 "/终末地抽卡记录 -b -3\n/终末地抽卡更新\n查询自动同步，失败时显示已有缓存。"),
        HelpItem("efwar", "战争回响", "/战争回响", "按赛季或轮换查看",
                 "/sk efwar -s -1\n/sk efwar -w -1"),
    )),
    HelpSection("interaction", "提醒与推送", "订阅管理", (
        HelpItem("subscribe", "动态频道订阅", "/订阅动态频道", "每个群单独授权和订阅",
                 "/订阅动态频道 -r 2\n/动态频道订阅状态\n/取消订阅动态频道\n/取消动态频道授权\n"
                 "首次授权请本人在群内 60 秒内确认。退订保留授权，恢复后只推新帖。仅授权人或机器人管理员可撤销。",
                 "群主、群管理员或 AstrBot 管理员管理订阅，群成员可查状态"),
        HelpItem("sanity", "理智提醒", "/理智订阅", "方舟和终末地理智私信",
                 "/理智订阅 方舟 10\n/理智订阅状态\n/理智取消 方舟\n请先在私聊发送 /理智提醒测试。"),
        HelpItem("mastery", "专精提醒", "/专精订阅", "技能专精完成私信",
                 "/专精订阅 -r 1\n/专精订阅状态\n/专精取消\n/专精提醒测试"),
        HelpItem("media", "引用图片", "/img", "回复推送或个人详情取图",
                 "回复动态频道图片发送 /img。个人详情只供原查询者在原会话使用。群推送需匹配该群的消息回执。",
                 "动态取图默认保留 7 天，可独立配置"),
    )),
    HelpSection("admin", "管理工具", "ASTRBOT", (
        HelpItem("admin", "插件维护", "/资源更新", "更新缓存与检查部署",
                 "/资源更新\n/全体角色更新\n/卫戍协议强制刷新\n/sk version", "AstrBot 管理员"),
    )),
)


def help_view(query: str, version: str, admin: bool) -> HelpView:
    sections = []
    entries = []
    for section in CATALOG:
        if section.category == "admin" and not admin:
            continue
        items = tuple(replace(item, index=i, category=section.category, category_title=section.title)
                      for i, item in enumerate(section.items, len(entries) + 1))
        sections.append(replace(section, items=items))
        entries.extend(items)
    key = query.strip().casefold()
    selected = None
    if key not in {"menu", "菜单", "总览"}:
        selected = next((item for item in entries if key in {item.func.casefold(), item.key, str(item.index),
                                                             f"{item.index:02d}"}), None)
        if selected is None:
            raise ValueError("未找到该帮助项，发送 /sk help menu 查看可用编号")
    variant = "overview" if not selected else "roster" if selected.key == "box" else "detail"
    return HelpView(version, tuple(sections), selected, admin, variant)
