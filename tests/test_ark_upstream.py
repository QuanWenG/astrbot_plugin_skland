from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from skland.cards import render_rogue_info
from skland.schemas.arknights.models.status import AP
from skland.schemas.arknights.rogue.history import RogueHistory
from skland.service import SklandService, game_data
from skland.models import Account, Character


def test_ap_preserves_overflow():
    assert AP(current=190, max=135, completeRecoveryTime=0, lastApAddTime=0).ap_now == 190


@pytest.mark.asyncio
@pytest.mark.parametrize("idx, favored", [(0, False), (-1, True), (1, True), (2, False)])
async def test_rogue_bounds_do_not_leak_normal_records(idx, favored):
    data = SimpleNamespace(history=RogueHistory.model_construct(records=[1], favourRecords=[]))
    with pytest.raises(ValueError, match="序号"):
        await render_rogue_info(data, "", idx, favored)


@pytest.mark.asyncio
async def test_reject_unknown_import_without_partial_save(monkeypatch):
    from skland import service

    monkeypatch.setattr(game_data, "gacha_table", [1])
    monkeypatch.setattr(game_data, "pool_id", lambda *_: "pool")
    monkeypatch.setattr(game_data, "character_table", [SimpleNamespace(name="麒麟R夜刀", char_id="yato")])
    role = Character("bot:1", "123", "", "arknights", "1", "Dr")
    data = {"info": {"uid": "123"}, "data": {"1": {"c": [["麒麟X夜刀", 6, True], ["未知", 5, False]]}}}
    response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    monkeypatch.setattr(service.httpx.AsyncClient, "get", AsyncMock(return_value=response))
    obj = SklandService(AsyncMock())
    obj.require_character = AsyncMock(return_value=role)
    with pytest.raises(ValueError, match="未识别干员"):
        await obj.import_heybox("bot:1", "test")
    obj.store.save_gacha_records.assert_not_called()


@pytest.mark.asyncio
async def test_avatar_failure_does_not_require_full_card(monkeypatch):
    from skland.api import SklandAPI
    from skland.exception import RequestException

    role = Character("bot:user", "123", "", "arknights", "1", "Dr", account_id=9)
    account = Account(role.owner_id, "access", "cred", "token", "remote", id=9)
    obj = SklandService(AsyncMock())
    obj.require_account = AsyncMock(return_value=account)
    avatar = AsyncMock(side_effect=RequestException("offline"))
    monkeypatch.setattr(SklandAPI, "ark_avatar", avatar)
    monkeypatch.setattr(SklandAPI, "ark_card", AsyncMock())
    assert await obj.ark_avatar(role) == ""
    avatar.assert_awaited_once()
    SklandAPI.ark_card.assert_not_called()
