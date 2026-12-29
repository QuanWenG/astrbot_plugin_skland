"""Per-platform, per-group channel state. Only the accounts table holds credentials."""
from __future__ import annotations

import json
from dataclasses import dataclass, replace

from .models import Character

CHANNEL_DDL = (
    """CREATE TABLE IF NOT EXISTS channel_groups (
    platform_id TEXT NOT NULL, group_id TEXT NOT NULL, route TEXT NOT NULL,
    subscribed INTEGER NOT NULL DEFAULT 0,
    character_id INTEGER REFERENCES characters(id) ON DELETE SET NULL,
    seen TEXT NOT NULL DEFAULT '[]', pending TEXT NOT NULL DEFAULT '[]',
    result TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(platform_id,group_id))""",
    """CREATE TRIGGER IF NOT EXISTS channel_role_unavailable
    AFTER UPDATE OF uid,account_id ON characters
    WHEN OLD.uid!=NEW.uid OR OLD.account_id!=NEW.account_id
    BEGIN
        UPDATE channel_groups SET character_id=NULL, seen='[]', pending='[]',
            result='expired', revision=revision+1 WHERE character_id=OLD.id;
    END""",
    """CREATE TRIGGER IF NOT EXISTS channel_role_deleted BEFORE DELETE ON characters
    BEGIN
        UPDATE channel_groups SET character_id=NULL, seen='[]', pending='[]',
            result='expired', revision=revision+1 WHERE character_id=OLD.id;
    END""",
)


@dataclass(frozen=True, slots=True)
class ChannelGroup:
    platform_id: str
    group_id: str
    route: str = ""
    subscribed: bool = False
    character_id: int | None = None
    seen: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()
    result: str = ""
    revision: int = 0
    owner: str | None = None
    uid: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return self.platform_id, self.group_id

    @property
    def active(self) -> bool:
        return self.subscribed and bool(self.uid)


class ChannelStore:
    def __init__(self, store):
        self.store = store

    @staticmethod
    async def _read(db, platform: str, group: str) -> ChannelGroup:
        row = await (await db.execute("""SELECT g.*, c.owner_id, c.uid,
            length(trim(a.access_token)) AS valid FROM channel_groups g
            LEFT JOIN characters c ON c.id=g.character_id AND c.is_available=1 AND c.app_code='arknights'
            LEFT JOIN accounts a ON a.id=c.account_id AND a.owner_id=c.owner_id
            WHERE g.platform_id=? AND g.group_id=?""", (platform, group))).fetchone()
        if not row:
            return ChannelGroup(platform, group)
        return ChannelGroup(platform, group, row["route"], bool(row["subscribed"]), row["character_id"],
                            tuple(json.loads(row["seen"])), tuple(json.loads(row["pending"])),
                            row["result"], row["revision"], row["owner_id"], row["uid"] if row["valid"] else None)

    async def get(self, platform: str, group: str) -> ChannelGroup:
        async with self.store.connection() as db:
            return await self._read(db, platform, group)

    async def subscriptions(self):
        async with self.store.connection() as db:
            rows = await (await db.execute("""SELECT platform_id,group_id FROM channel_groups
                WHERE subscribed=1 AND character_id IS NOT NULL""")).fetchall()
            return [(row[0], row[1]) for row in rows]

    @staticmethod
    async def _token(db, character_id, owner, uid) -> str | None:
        row = await (await db.execute("""SELECT a.access_token FROM characters c
            JOIN accounts a ON a.id=c.account_id AND a.owner_id=c.owner_id
            WHERE c.id=? AND c.owner_id=? AND c.uid=? AND c.app_code='arknights' AND c.is_available=1""",
            (character_id, owner, uid))).fetchone()
        return row[0] if row and row[0] and row[0].strip() else None

    async def token(self, group: ChannelGroup) -> str | None:
        async with self.store.connection() as db:
            if await self._read(db, *group.key) == group:
                return await self._token(db, group.character_id, group.owner, group.uid)
        return None

    async def configure(self, old: ChannelGroup, *, subscribed: bool, route: str,
                        role: Character | None = None, token: str | None = None,
                        baseline=(), revoke=False) -> None:
        """Compare against state before any confirmation or network I/O."""
        async with self.store.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if old != await self._read(db, *old.key):
                raise ValueError("本群订阅或授权已变更，请重新查看状态")
            char_id = role.id if role else old.character_id
            if revoke:
                char_id = None
            elif role or subscribed:
                owner, uid = (role.owner_id, role.uid) if role else (old.owner, old.uid)
                if not token or token != await self._token(db, char_id, owner, uid):
                    raise ValueError("授权角色已变化，请重新操作")
            await db.execute("""INSERT INTO channel_groups
                (platform_id,group_id,route,subscribed,character_id,seen,pending,result,revision)
                VALUES (?,?,?,?,?,?,'[]','',?) ON CONFLICT(platform_id,group_id) DO UPDATE SET
                route=excluded.route, subscribed=excluded.subscribed, character_id=excluded.character_id,
                seen=excluded.seen, pending='[]', result='', revision=excluded.revision""",
                (*old.key, route, subscribed, char_id, json.dumps(list(baseline)), old.revision + 1))

    async def expire(self, group: ChannelGroup, token: str) -> None:
        async with self.store.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if group != await self._read(db, *group.key):
                return
            if token == await self._token(db, group.character_id, group.owner, group.uid):
                await db.execute("""UPDATE channel_groups SET character_id=NULL, seen='[]', pending='[]',
                    result='expired', revision=revision+1 WHERE character_id=?""", (group.character_id,))

    async def progress(self, group: ChannelGroup, token: str, **changes) -> ChannelGroup | None:
        """Compare-and-swap prevents a stale poll from overwriting a group command."""
        updated = replace(group, revision=group.revision + 1, **changes)
        async with self.store.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if not group.active or group != await self._read(db, *group.key):
                return None
            if token != await self._token(db, group.character_id, group.owner, group.uid):
                return None
            await db.execute("""UPDATE channel_groups SET seen=?, pending=?, result=?, revision=?
                WHERE platform_id=? AND group_id=?""", (json.dumps(updated.seen), json.dumps(updated.pending),
                updated.result, updated.revision, *updated.key))
            return updated
