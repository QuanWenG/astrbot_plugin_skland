"""Load the real skland entrypoint with no support plugin import available."""
from contextlib import closing
import asyncio
import importlib.abc
import importlib.util
import logging
from pathlib import Path
import sqlite3
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from plugin_harness import At, Event, Image, MessageChain, Plain, Reply, texts
from skland.store import SCHEMA_VERSION


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("startup_update", "existing_database"), [(False, False), (True, False), (False, True)],
    ids=("fresh", "resource-update", "existing-current"),
)
async def test_real_plugin_loads_and_initializes_without_arksupport(tmp_path, startup_update, existing_database):
    class Star:
        def __init__(self, context, config): self.context = context

    class RejectSupport(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in {"arksupport", "astrbot_plugin_arksupport"}:
                raise AssertionError(f"Unexpected mandatory dependency: {fullname}")

    def module(name, **attributes):
        item = ModuleType(name)
        item.__dict__.update(attributes)
        return item

    decorate = lambda *a, **k: lambda fn: fn
    modules = {
        "astrbot": module("astrbot"),
        "astrbot.api": module("astrbot.api", AstrBotConfig=dict, logger=logging.getLogger("test-plugin")),
        "astrbot.api.event": module("astrbot.api.event", AstrMessageEvent=Event, MessageChain=MessageChain,
                                    filter=SimpleNamespace(command=decorate, event_message_type=decorate, EventMessageType=SimpleNamespace(ALL=0))),
        "astrbot.api.message_components": module("astrbot.api.message_components", At=At, Image=Image, Plain=Plain, Reply=Reply),
        "astrbot.api.star": module("astrbot.api.star", Star=Star, Context=object, register=decorate,
                                   StarTools=SimpleNamespace(get_data_dir=lambda name: tmp_path)),
        "astrbot.core": module("astrbot.core"),
        "astrbot.core.star": module("astrbot.core.star"),
        "astrbot.core.star.filter": module("astrbot.core.star.filter"),
        "astrbot.core.star.filter.command": module("astrbot.core.star.filter.command", GreedyStr=str),
    }
    name = "standalone_skland"
    package = module(name)
    package.__path__ = [str(Path(__file__).parents[1])]
    modules[name] = package
    blocker = RejectSupport()
    sys.meta_path.insert(0, blocker)
    try:
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location(f"{name}.main", Path(package.__path__[0]) / "main.py")
            entry = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = entry
            spec.loader.exec_module(entry)
            context = SimpleNamespace(get_registered_star=Mock(return_value=None))
            config = {"auto_update_resources": False}
            if existing_database:
                config.update(context_ttl=120, channel_context_ttl=7200)
            if startup_update:
                config["startup_update_resources"] = True
            obj = entry.SklandPlugin(context, config)
            obj._startup_resources = AsyncMock()
            obj._sanity_monitor.check_once = AsyncMock()
            entry.game_data.load_cached = Mock()
            if existing_database:
                await obj.store.initialize()
                with closing(sqlite3.connect(obj.store.path)) as db, db:
                    db.execute("INSERT INTO accounts(owner_id,cred,cred_token) VALUES ('bot:u','cred','token')")
                    db.execute("INSERT INTO role_profile_refresh(account_id,next_check_at) SELECT id,100 FROM accounts")
                    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
                original_database = obj.store.path.read_bytes()
            await obj.initialize()
            try:
                await asyncio.sleep(0)
                assert obj._startup_resources.await_count == int(startup_update)
                entry.game_data.load_cached.assert_called_once()
                obj._sanity_monitor.check_once.assert_awaited_once()
                assert not obj._sanity_task.done()
                assert not obj._role_profile_task.done()
                assert not obj._channel_task.done()
                accounts = await obj.store.list_accounts("bot:u")
                assert [account.owner_id for account in accounts] == (["bot:u"] if existing_database else [])
                replies = [reply async for reply in obj.skland(Event(group="G"), "version")]
                assert f"森空岛助手运行版本：{entry.PLUGIN_VERSION}" in texts(replies)
                assert entry.runtime_config.context_ttl == (120 if existing_database else 300)
                expected_ttl = 7200 if existing_database else 604800
                assert f"动态频道取图有效期：{expected_ttl} 秒" in texts(replies)
                await obj._import_support_after_login(Event(group="B"), "bot:u")
                context.get_registered_star.assert_called_once_with("astrbot_plugin_arksupport")
                if existing_database:
                    assert obj.store.path.read_bytes() == original_database
            finally:
                await obj.terminate()
                assert obj._sanity_task.cancelled()
                assert obj._role_profile_task.cancelled()
                assert obj._channel_task.cancelled()
    finally:
        sys.meta_path.remove(blocker)
