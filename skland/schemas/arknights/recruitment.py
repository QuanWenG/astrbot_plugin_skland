"""Public recruitment catalog and credential-free result models."""

from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class RecruitmentTag(BaseModel):
    tagId: int = Field(strict=True, ge=0)
    tagName: str = Field(min_length=1)


class RecruitmentOperator(BaseModel):
    charId: str = Field(pattern=r"^char_[A-Za-z0-9_@#]+$")
    tagIds: list[int] = Field(min_length=1)
    name: str = Field(min_length=1)
    # Display stars, unlike the public endpoint's zero-based rarity.
    rarity: int = Field(strict=True, ge=1, le=6)
    profession: str


class RecruitmentPool(BaseModel):
    tags: list[RecruitmentTag] = Field(min_length=1)
    characters: list[RecruitmentOperator] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_catalog(self):
        tag_ids = {tag.tagId for tag in self.tags}
        if len(tag_ids) != len(self.tags) or len({tag.tagName for tag in self.tags}) != len(self.tags):
            raise ValueError("公招 TAG 索引重复")
        if len({op.charId for op in self.characters}) != len(self.characters):
            raise ValueError("公招干员索引重复")
        if any(not set(op.tagIds) <= tag_ids for op in self.characters):
            raise ValueError("公招干员包含未知 TAG")
        return self

    @classmethod
    def from_api(cls, data: dict) -> "RecruitmentPool":
        if not isinstance(data, dict) or not isinstance(data.get("characters"), list):
            raise ValueError("公招索引数据格式无效")
        characters = []
        for item in data["characters"]:
            if not isinstance(item, dict) or type(item.get("rarity")) is not int or not 0 <= item["rarity"] <= 5:
                raise ValueError("公招干员星级格式无效")
            characters.append({**item, "rarity": item["rarity"] + 1})
        return cls.model_validate({**data, "characters": characters})


@dataclass(frozen=True)
class RecruitmentSnapshot:
    pool: RecruitmentPool
    fetched_at: float
    stale: bool = False


@dataclass(frozen=True)
class RecruitmentCandidate:
    char_id: str
    name: str
    rarity: int
    profession: str
    # None means the BOX is unavailable; False means a complete BOX lacks this ID.
    owned: bool | None = None
    potential: int | None = None


@dataclass(frozen=True)
class RecruitmentGroup:
    tags: tuple[str, ...]
    tag_ids: tuple[int, ...]
    operators: tuple[RecruitmentCandidate, ...]

    @property
    def min_rarity(self) -> int:
        return min(op.rarity for op in self.operators)

    @property
    def has_robot(self) -> bool:
        return any(op.rarity == 1 for op in self.operators)


@dataclass(frozen=True)
class RecruitmentView:
    tags: tuple[str, ...]
    groups: tuple[RecruitmentGroup, ...]
    fetched_at: float
    stale: bool = False
    nickname: str = ""
    server_name: str = ""
    box_available: bool = False
    include_all: bool = False

    @property
    def cache_time(self) -> str:
        return datetime.fromtimestamp(self.fetched_at).strftime("%Y-%m-%d %H:%M")
