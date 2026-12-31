"""Argument handling shared by command aliases and the AstrBot entry point."""
from dataclasses import dataclass
from functools import lru_cache

try:
    from pypinyin import Style, pinyin
except ModuleNotFoundError:
    pinyin = None  # Manual overlays can still load before installing the new dependency.

from .garrison import HISTORY_LIMIT
from .garrison_layers import resolve_garrison_bond
from .garrison_ranking import GarrisonRankMetric


ROLE_FLAGS = {"-r", "--role"}
BOX_OPTIONS = {"-o", "--ownership", "ownership", "--rarity", "rarity", "-p", "--profession", "profession",
    "-b", "--branch", "branch", "--position", "position", "--gender", "gender", "-f", "--faction", "faction",
    "--race", "race", "--potential", "potential", "-s", "--sort", "sort", "-n", "--name", "name"}


def take_option(args: list[str], names: set[str], *, integer=False):
    result, remaining = None, []
    i = 0
    while i < len(args):
        name, sep, inline = args[i].partition("=")
        if name not in names:
            remaining.append(args[i])
            i += 1
            continue
        if result is not None:
            raise ValueError(f"参数 {name} 重复")
        if sep:
            value = inline
            i += 1
        else:
            if i + 1 >= len(args):
                raise ValueError(f"参数 {name} 缺少值")
            value = args[i + 1]
            i += 2
        try:
            result = int(value) if integer else value
        except ValueError as exc:
            raise ValueError(f"参数 {name} 需要整数") from exc
    return result, remaining


def take_role(args):
    value, remaining = take_option(args, ROLE_FLAGS, integer=True)
    if value is not None and value < 1:
        raise ValueError("角色序号必须从 1 开始")
    return value, remaining


def parse_garrison_dps(args: list[str]) -> int:
    if not args:
        return 1
    usage = f"用法：卫戍协议 DPS [局序号 1–{HISTORY_LIMIT}] [-r 角色序号]"
    if len(args) != 1:
        raise ValueError(usage)
    try:
        index = int(args[0])
    except ValueError as exc:
        raise ValueError(usage) from exc
    if not 1 <= index <= HISTORY_LIMIT:
        raise ValueError(usage)
    return index


@dataclass(frozen=True)
class GarrisonRankQuery:
    limit: int
    personal: bool
    overall: bool
    force: bool
    metric: GarrisonRankMetric
    strategy: str | None = None
    bond_id: str | None = None


_GARRISON_METRICS = {
    **{metric.value: metric for metric in GarrisonRankMetric},
    "奖杯": GarrisonRankMetric.TROPHIES,
    "杯数": GarrisonRankMetric.TROPHIES,
    "胜率": GarrisonRankMetric.WIN_RATE,
    "综合胜率": GarrisonRankMetric.WIN_RATE,
    "归档胜率": GarrisonRankMetric.WIN_RATE,
    "win-rate": GarrisonRankMetric.WIN_RATE,
    "连胜": GarrisonRankMetric.WIN_STREAK,
    "最长连胜": GarrisonRankMetric.WIN_STREAK,
    "层数": GarrisonRankMetric.LAYERS,
    "叠层": GarrisonRankMetric.LAYERS,
    "时长": GarrisonRankMetric.DURATION,
    "游戏时长": GarrisonRankMetric.DURATION,
    "归档时长": GarrisonRankMetric.DURATION,
    "boss击杀": GarrisonRankMetric.BOSS_KILLS,
    "boss击杀数": GarrisonRankMetric.BOSS_KILLS,
    "隐秘击杀": GarrisonRankMetric.HIDDEN_BOSS_KILLS,
    "隐秘boss击杀": GarrisonRankMetric.HIDDEN_BOSS_KILLS,
    "隐秘boss击杀数": GarrisonRankMetric.HIDDEN_BOSS_KILLS,
}


def _garrison_metric(value: str) -> GarrisonRankMetric | None:
    key = "".join(value.casefold().split()).removeprefix("按").removesuffix("排行")
    return _GARRISON_METRICS.get(key)


def parse_garrison_rank(args: list[str]) -> GarrisonRankQuery:
    usage = ("用法：卫戍协议排行 [1–30 或 我] [奖杯｜胜率｜连胜｜层数 [盟约名]｜游戏时长｜BOSS击杀｜隐秘BOSS击杀｜策略 <名称或 ID>]。"
             "总榜用 卫戍协议总榜 [指标]。层数榜例如「卫戍协议层数排行 炎」")
    by, options = take_option(args, {"--by", "--sort"})
    strategy, options = take_option(options, {"策略", "--strategy"})
    bond, options = take_option(options, {"盟约", "--bond"})
    if strategy is not None:
        strategy = strategy.strip()
        if not strategy:
            raise ValueError("请指定策略名、发起干员名或策略 ID")
    metric = _garrison_metric(by) if by is not None else None
    if by is not None and metric is None:
        raise ValueError(usage)

    limit = None
    personal = overall = force = False
    for option in options:
        if option in {"总榜", "--global"} and not overall:
            overall = True
        elif option in {"我", "--me"} and not personal:
            personal = True
        elif option in {"--force", "-f", "强制刷新"} and not force:
            force = True
        elif limit is None and option.isdecimal() and len(option) <= 2 and 1 <= int(option) <= 30:
            limit = int(option)
        elif metric is None and (sort := _garrison_metric(option)) is not None:
            metric = sort
        elif (metric == GarrisonRankMetric.LAYERS and bond is None and not option.startswith("-")
              and not option.isdecimal() and option not in {"我", "总榜", "强制刷新"}):
            bond = option
        else:
            raise ValueError(usage)
    if overall and (limit is not None or personal or force):
        raise ValueError("卫戍协议总榜固定显示前 10 名和自己的名次，可指定排行指标或策略")
    if personal and limit is not None:
        raise ValueError(usage)
    if bond is not None:
        if metric not in (None, GarrisonRankMetric.LAYERS) or strategy is not None:
            raise ValueError("指定盟约时请按层数排行")
        metric = GarrisonRankMetric.LAYERS
    if strategy is not None:
        if metric not in (None, GarrisonRankMetric.WIN_RATE):
            raise ValueError("指定策略时请按胜率排行")
        metric = GarrisonRankMetric.WIN_RATE
    return GarrisonRankQuery(limit or 10, personal, overall, force, metric or GarrisonRankMetric.TROPHIES,
                             strategy, resolve_garrison_bond(bond) if bond is not None else None)


GARRISON_WIN_STREAK_COMMAND = ("garrison", "rank", "--by", GarrisonRankMetric.WIN_STREAK.value)
GARRISON_WIN_STREAK_TOTAL_COMMAND = (*GARRISON_WIN_STREAK_COMMAND, "--global")
GARRISON_LAYER_COMMAND = ("garrison", "rank", "--by", GarrisonRankMetric.LAYERS.value)
GARRISON_LAYER_TOTAL_COMMAND = (*GARRISON_LAYER_COMMAND, "--global")
GARRISON_STRATEGY_COMMAND = ("garrison", "rank", "策略")
GARRISON_STRATEGY_TOTAL_COMMAND = ("garrison", "rank", "--global", "策略")
_GARRISON_PINYIN = ("wei", "shu", "xie", "yi")
_GARRISON_STRATEGY_PINYIN = _GARRISON_PINYIN + ("ce", "lve")
_GARRISON_PRONUNCIATIONS = (
    ("卫戍协议层数排行", _GARRISON_PINYIN + ("ceng", "shu", "pai", "hang"), GARRISON_LAYER_COMMAND),
    ("卫戍协议层数排行", _GARRISON_PINYIN + ("ceng", "shu", "pai", "xing"), GARRISON_LAYER_COMMAND),
    ("卫戍协议层数总榜", _GARRISON_PINYIN + ("ceng", "shu", "zong", "bang"), GARRISON_LAYER_TOTAL_COMMAND),
    ("卫戍协议连胜排行", _GARRISON_PINYIN + ("lian", "sheng", "pai", "hang"), GARRISON_WIN_STREAK_COMMAND),
    ("卫戍协议连胜排行", _GARRISON_PINYIN + ("lian", "sheng", "pai", "xing"), GARRISON_WIN_STREAK_COMMAND),
    ("卫戍协议连胜总榜", _GARRISON_PINYIN + ("lian", "sheng", "zong", "bang"), GARRISON_WIN_STREAK_TOTAL_COMMAND),
    ("卫戍连胜排行", ("wei", "shu", "lian", "sheng", "pai", "hang"), GARRISON_WIN_STREAK_COMMAND),
    ("卫戍连胜排行", ("wei", "shu", "lian", "sheng", "pai", "xing"), GARRISON_WIN_STREAK_COMMAND),
    ("卫戍协议策略排行", _GARRISON_STRATEGY_PINYIN + ("pai", "hang"), GARRISON_STRATEGY_COMMAND),
    ("卫戍协议策略排行", _GARRISON_STRATEGY_PINYIN + ("pai", "xing"), GARRISON_STRATEGY_COMMAND),
    ("卫戍协议策略总榜", _GARRISON_STRATEGY_PINYIN + ("zong", "bang"), GARRISON_STRATEGY_TOTAL_COMMAND),
    ("卫戍协议排行", _GARRISON_PINYIN + ("pai", "hang"), ("garrison", "rank")),
    ("卫戍协议排行", _GARRISON_PINYIN + ("pai", "xing"), ("garrison", "rank")),
    ("卫戍协议排名", _GARRISON_PINYIN + ("pai", "ming"), ("garrison", "rank")),
    ("卫戍协议总榜", _GARRISON_PINYIN + ("zong", "bang"), ("garrison", "rank", "--global")),
    ("卫戍协议", _GARRISON_PINYIN, ("garrison",)),
)
GARRISON_EXACT_COMMANDS = {word for word, _, _ in _GARRISON_PRONUNCIATIONS} | {"卫戍协议强制刷新", "卫戍战绩", "卫"}


@lru_cache(maxsize=256)
def _pinyin_readings(character: str) -> tuple[str, ...]:
    if pinyin is None:
        return ()
    return tuple(pinyin(character, style=Style.NORMAL, heteronym=True)[0])


def match_garrison_command(message: str) -> tuple[tuple[str, ...], str] | None:
    """Resolve a full command head, leaving its original argument text intact."""
    text = message.lstrip().removeprefix("/").lstrip()
    for command, syllables, argv in _GARRISON_PRONUNCIATIONS:
        remaining = text
        for character, syllable in zip(command, syllables, strict=True):
            remaining = remaining.lstrip()
            if not remaining:
                break
            first = remaining[0]
            if first == character or (not first.isascii() and syllable in _pinyin_readings(first)):
                remaining = remaining[1:]
            elif remaining[:len(syllable)].casefold() == syllable:
                remaining = remaining[len(syllable):]
            else:
                break
        else:
            if not remaining or remaining[0].isspace():
                return argv, remaining.lstrip()
    return None


def validate_shortcut(name: str, argv: list[str], reserved: set[str], existing: dict):
    if not name or any(c.isspace() for c in name) or name.startswith(("/", "-")):
        raise ValueError("快捷指令名称须为一个不带前缀的词")
    if name in reserved or match_garrison_command(name) is not None:
        raise ValueError("不能覆盖内置快捷指令")
    if not argv or argv[0] in {"shortcut", "--shortcut", "sk", "skland", name} or argv[0] in existing:
        raise ValueError("快捷指令必须直接指向森空岛子命令，不能递归展开")
    if argv[0] not in {"bind", "qrcode", "unbind", "char", "card", "efcard", "box", "recruit", "clue", "rogue", "rginfo", "garrison", "gacha", "efgacha", "efwar", "zmd2026", "efyearimport", "import", "arksign", "efsign", "sync", "background", "help", "sanity", "mastery", "channel", "img", "audio", "version", "版本"}:
        raise ValueError("未知森空岛子命令")
