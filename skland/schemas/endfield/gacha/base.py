"""终末地抽卡记录基础模型"""

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class EndfieldPoolType(Enum):
    """终末地卡池类型"""

    STANDARD = "E_CharacterGachaPoolType_Standard"
    SPECIAL = "E_CharacterGachaPoolType_Special"
    BEGINNER = "E_CharacterGachaPoolType_Beginner"
    JOINT = "E_CharacterGachaPoolType_Joint"
    RERUN = "E_CharacterGachaPoolType_Rerun"
    WEAPON = ""


EndfieldCharPoolType = Literal[
    EndfieldPoolType.STANDARD,
    EndfieldPoolType.SPECIAL,
    EndfieldPoolType.BEGINNER,
    EndfieldPoolType.JOINT,
    EndfieldPoolType.RERUN,
]
EndfieldWeaponPoolType = Literal[EndfieldPoolType.WEAPON]


class EfCharGachaInfo(BaseModel):
    """终末地角色池 - 单条抽卡记录（API 原始响应）"""

    kind: str = ""
    """类型"""
    nameText: str = ""
    """名称"""
    poolId: str
    """卡池ID"""
    poolName: str
    """卡池名称"""
    poolVersion: int | None = None
    """接口提供的卡池期次，历史记录可能缺失。"""
    charId: str
    """角色ID"""
    charName: str
    """角色名称"""
    rarity: int
    """稀有度"""
    isFree: bool
    """是否免费"""
    isNew: bool
    """是否为新角色"""
    gachaTs: str
    """抽卡时间（毫秒级时间戳字符串）"""
    seqId: str
    """序列ID"""

    @property
    def item_id(self) -> str:
        return self.charId

    @property
    def item_name(self) -> str:
        return self.charName

    @property
    def item_type(self) -> str:
        return "char"

    @property
    def is_free_pull(self) -> bool:
        return self.isFree

    @property
    def gacha_ts_sec(self) -> int:
        """将毫秒级时间戳转换为秒级时间戳"""
        return int(self.gachaTs) // 1000

    @property
    def seq_id_int(self) -> int:
        """将 seqId 转换为整数，用于数据库存储"""
        return int(self.seqId)


class EfWeaponGachaInfo(BaseModel):
    """终末地武器池 - 单条抽卡记录（API 原始响应）"""

    kind: Literal["draw", ""] = ""
    """类型"""
    nameText: str = ""
    """名称"""
    poolId: str
    """卡池ID"""
    poolName: str
    """卡池名称"""
    poolVersion: int | None = None
    """接口提供的卡池期次，历史记录可能缺失。"""
    weaponId: str
    """武器ID"""
    weaponName: str
    """武器名称"""
    weaponType: str = ""
    """武器类型"""
    rarity: int
    """稀有度"""
    isNew: bool
    """是否为新武器"""
    gachaTs: str
    """抽卡时间（毫秒级时间戳字符串）"""
    seqId: str
    """序列ID"""

    @property
    def item_id(self) -> str:
        return self.weaponId

    @property
    def item_name(self) -> str:
        return self.weaponName

    @property
    def item_type(self) -> str:
        return "weapon"

    @property
    def is_free_pull(self) -> bool:
        return False

    @property
    def gacha_ts_sec(self) -> int:
        """将毫秒级时间戳转换为秒级时间戳"""
        return int(self.gachaTs) // 1000

    @property
    def seq_id_int(self) -> int:
        """将 seqId 转换为整数，用于数据库存储"""
        return int(self.seqId)


EfGachaInfo = EfCharGachaInfo | EfWeaponGachaInfo


def _with_raw_page_cursor(values: Any) -> Any:
    """Keep the API page boundary before removing non-pull entries."""
    if not isinstance(values, dict):
        return values
    values = dict(values)
    rows = values.get("list")
    if isinstance(rows, list):
        last = rows[-1] if rows else {}
        for field, key in (("raw_next_seq", "seqId"), ("raw_next_ts", "gachaTs")):
            value = last.get(key) if isinstance(last, dict) else getattr(last, key, None)
            values[field] = str(value) if value is not None else ""
    return values


class EfCharGachaResponse(BaseModel):
    """终末地角色池抽卡响应"""

    gacha_list: list[EfCharGachaInfo] = Field(alias="list")
    hasMore: bool
    raw_next_seq: str | None = Field(default=None, exclude=True)
    raw_next_ts: str | None = Field(default=None, exclude=True)

    @property
    def next_ts(self) -> str:
        if self.raw_next_ts is not None:
            return self.raw_next_ts
        return self.gacha_list[-1].gachaTs if self.gacha_list else ""

    @property
    def next_seq(self) -> str:
        if self.raw_next_seq is not None:
            return self.raw_next_seq
        return self.gacha_list[-1].seqId if self.gacha_list else ""

    @model_validator(mode="before")
    @classmethod
    def draws_filter(cls, values) -> Any:
        values = _with_raw_page_cursor(values)
        if isinstance(values, dict) and isinstance(values.get("list"), list):
            values["list"] = [
                draw for draw in values["list"]
                if not isinstance(draw, dict) or draw.get("kind", "draw") in ("", "draw")
            ]
        return values


class EfWeaponGachaResponse(BaseModel):
    """终末地武器池抽卡响应"""

    gacha_list: list[EfWeaponGachaInfo] = Field(alias="list")
    hasMore: bool
    raw_next_seq: str | None = Field(default=None, exclude=True)
    raw_next_ts: str | None = Field(default=None, exclude=True)

    @property
    def next_ts(self) -> str:
        if self.raw_next_ts is not None:
            return self.raw_next_ts
        return self.gacha_list[-1].gachaTs if self.gacha_list else ""

    @property
    def next_seq(self) -> str:
        if self.raw_next_seq is not None:
            return self.raw_next_seq
        return self.gacha_list[-1].seqId if self.gacha_list else ""

    @model_validator(mode="before")
    @classmethod
    def draws_filter(cls, values) -> Any:
        values = _with_raw_page_cursor(values)
        if isinstance(values, dict) and isinstance(values.get("list"), list):
            # A gift has no weapon/rarity fields and is not a weapon pull.
            # Other entries still undergo strict validation; do not invent data.
            values["list"] = [
                draw for draw in values["list"]
                if not isinstance(draw, dict) or draw.get("kind") not in ("gift_weapon", "gift_weapon_box", "giftweaponbox", "information")
            ]
        return values


EfGachaResponse = EfCharGachaResponse | EfWeaponGachaResponse


class EfGachaPull(BaseModel):
    """终末地单次抽卡记录（内部表示）"""

    pool_name: str
    item_id: str
    """物品ID（角色ID或武器ID）"""
    item_name: str
    """物品名称（角色名或武器名）"""
    item_type: str
    """物品类型: 'char' 或 'weapon'"""
    rarity: int
    is_new: bool
    is_free: bool = False
    """是否为免费抽取（角色池专用）"""
    seq_id: int
    pool_version: int | None = None


class EfGachaGroup(BaseModel):
    """终末地同一时间戳下的一组抽卡记录（一次十连）"""

    gacha_ts: int
    pulls: list[EfGachaPull]

    @model_validator(mode="before")
    @classmethod
    def sort_pulls(cls, values) -> Any:
        if "pulls" in values:
            values["pulls"] = sorted(
                values["pulls"], key=lambda x: x.seq_id, reverse=True
            )
        return values


class EfGachaContentChar(BaseModel):
    """Content API 中的角色/武器信息"""

    id: str
    name: str
    rarity: int
    """稀有度（1-indexed: 6=6★, 5=5★, 4=4★）"""


class EfGachaContentRotateItem(BaseModel):
    """Content API 中的轮换UP信息"""

    name: str
    times: int


class EfGachaContentPool(BaseModel):
    """Content API 中的卡池信息"""

    pool_gacha_type: str = ""
    pool_name: str = ""
    pool_type: str = ""
    up6_name: str = ""
    up6_image: str = ""
    """UP六星角色横幅图片URL"""
    up5_name: str = ""
    up5_image: str = ""
    rotate_image: str = ""
    """轮换UP横幅图片URL"""
    all: list[EfGachaContentChar] = Field(default_factory=list)
    rotate_list: list[EfGachaContentRotateItem] = Field(default_factory=list)

    @property
    def up_six_char_ids(self) -> list[str]:
        """获取该卡池中UP六星角色的ID列表"""
        if self.pool_type == "extra":
            return [c.id for c in self.all if c.rarity == 6]
        if self.up6_name:
            return [c.id for c in self.all if c.rarity == 6 and c.name == self.up6_name]
        return []

    @property
    def up_six_display_name(self) -> str:
        """获取渲染用UP六星名称"""
        if self.pool_type == "extra":
            return " / ".join(c.name for c in self.all if c.rarity == 6)
        return self.up6_name


class EfGachaContentResponse(BaseModel):
    """Content API 响应（单个卡池的UP角色信息）"""

    pool: EfGachaContentPool
    timezone: int = 8
