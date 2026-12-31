"""Models for the Skland Stronghold Protocol history endpoint."""

from pydantic import BaseModel, Field

GARRISON_SEASON = "act3autochess"


class GarrisonChessInfo(BaseModel):
    id: str | None = None
    goldenChessId: str | None = None
    charId: str = ""
    charName: str = ""
    chessLevel: int = 0
    charLevel: int | None = None
    evolvePhase: int | None = None
    skillLevel: int | None = None
    equipLevel: int | None = None
    bondIds: list[str] | None = None
    garrisonIds: list[str] | None = None


class GarrisonEquipment(BaseModel):
    equipId: str = ""


class GarrisonChess(BaseModel):
    charId: str = ""
    chessId: str = ""
    mergeLevel: int | None = None
    skillId: str | None = None
    moduleId: str | None = None
    equips: list[GarrisonEquipment] | None = None
    chessInfo: GarrisonChessInfo = Field(default_factory=GarrisonChessInfo)

    @property
    def character_id(self) -> str:
        return self.charId or self.chessInfo.charId

    @property
    def is_promoted(self) -> bool:
        chess_id = self.chessInfo.id or self.chessId
        golden_id = self.chessInfo.goldenChessId
        if chess_id and golden_id:
            return chess_id == golden_id
        return self.mergeLevel is not None and self.mergeLevel >= 1


class GarrisonBond(BaseModel):
    bondId: str = ""
    layer: int = 0
    activate: int = 0


class GarrisonBoss(BaseModel):
    bossId: str = ""
    isHidden: bool = False
    isKilled: bool = False


class GarrisonRecord(BaseModel):
    id: str = ""
    sceneId: str | None = None
    activityId: str | None = None
    coinCost: int | None = None
    killCnt: int | None = None
    teamComplete: int | None = None
    syncCnt: int | None = None
    title: str | None = None
    events: list[str] | None = None
    versionId: str | None = None
    mode: str | int | None = None
    modeId: str | None = None
    completeState: int
    passRound: int = 0
    gameEndTs: int = 0
    gameStartTs: int = 0
    trophyBefore: int | None = None
    trophyAfter: int | None = None
    acBossInfo: list[GarrisonBoss] = Field(default_factory=list)
    modeType: str = ""
    modeDifficulty: str = ""
    bandId: str = ""
    chessSquad: list[GarrisonChess] = Field(default_factory=list)
    bondInfo: list[GarrisonBond] = Field(default_factory=list)

    @property
    def joint_scene_id(self) -> str | None:
        return self.sceneId if self.modeType == "MULTI" and self.sceneId and self.sceneId.strip() else None


class GarrisonHistory(BaseModel):
    # A fresh favorite list has its own server order. Legacy archives have no such metadata.
    favourRecords: list[GarrisonRecord] = Field(default_factory=list)
    career: dict = Field(default_factory=dict)
    player: dict = Field(default_factory=dict)
    records: list[GarrisonRecord] = Field(default_factory=list)
    total_trophies: int | None = Field(default=None, ge=0)
    fetched_at: int | None = None
    pending_trophies: int = Field(default=0, ge=0)
    is_archived: bool = False
    new_count: int = 0
