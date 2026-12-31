"""SQLite persistence with stable account/role identities and legacy upgrades."""
import json
import hashlib
import logging
import time
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import aiosqlite

from .garrison import garrison_match_trophies, garrison_trophy_cutoff
from .garrison_ranking import GarrisonGroupMember, GarrisonRanking, GarrisonRankMetric, read_garrison_ranking
from .channel_store import CHANNEL_DDL
from .models import Account, Character, GachaRecord, MasterySubscription, SanitySubscription
from .schemas.arknights.garrison import GARRISON_SEASON, GarrisonHistory, GarrisonRecord

logger = logging.getLogger("astrbot")
SCHEMA_VERSION = 18
GARRISON_REFRESH_INTERVAL = 24 * 60 * 60
ROLE_PROFILE_INTERVAL = 24 * 60 * 60
ROLE_PROFILE_RETRY_INTERVAL = 60 * 60
DDL = (
    """CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id TEXT NOT NULL,
    access_token TEXT, cred TEXT NOT NULL, cred_token TEXT NOT NULL, user_id TEXT, UNIQUE(owner_id,user_id))""",
    """CREATE TABLE characters (id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, owner_id TEXT NOT NULL,
    uid TEXT NOT NULL, role_id TEXT NOT NULL, app_code TEXT NOT NULL, channel_master_id TEXT NOT NULL,
    nickname TEXT NOT NULL, server_name TEXT NOT NULL DEFAULT '', level INTEGER,
    is_available INTEGER NOT NULL DEFAULT 1, is_skland_default INTEGER NOT NULL DEFAULT 0,
    UNIQUE(account_id,app_code,channel_master_id,role_id))""",
    """CREATE TABLE character_defaults (owner_id TEXT NOT NULL, app_code TEXT NOT NULL,
    character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE, PRIMARY KEY(owner_id,app_code))""",
    """CREATE TABLE sign_results (character_id INTEGER PRIMARY KEY REFERENCES characters(id) ON DELETE CASCADE,
    game TEXT NOT NULL, owner_id TEXT NOT NULL, nickname TEXT NOT NULL, result TEXT NOT NULL, updated_at TEXT NOT NULL)""",
    """CREATE TABLE gacha_records (character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    owner_id TEXT NOT NULL, char_uid TEXT NOT NULL, app_code TEXT NOT NULL, item_type TEXT NOT NULL,
    pool_id TEXT NOT NULL, pool_name TEXT NOT NULL, char_id TEXT NOT NULL, char_name TEXT NOT NULL,
    rarity INTEGER NOT NULL, is_new INTEGER NOT NULL, is_free INTEGER NOT NULL, gacha_ts INTEGER NOT NULL,
    pos INTEGER NOT NULL, PRIMARY KEY(character_id,item_type,gacha_ts,pos))""",
    """CREATE TABLE unresolved_records (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, owner_id TEXT NOT NULL,
    payload TEXT NOT NULL, reason TEXT NOT NULL, UNIQUE(kind,owner_id,payload))""",
    "CREATE TABLE rogue_cache (owner_id TEXT PRIMARY KEY,payload TEXT NOT NULL,updated_at TEXT NOT NULL)",
    """CREATE TABLE query_context (owner_id TEXT NOT NULL,session_id TEXT NOT NULL,message_id TEXT NOT NULL,
    kind TEXT NOT NULL,payload TEXT NOT NULL,expires_at REAL NOT NULL,PRIMARY KEY(owner_id,session_id,message_id,kind))""",
    "CREATE TABLE shortcuts (name TEXT PRIMARY KEY,argv TEXT NOT NULL)",
    "CREATE TABLE owner_versions (owner_id TEXT PRIMARY KEY,version INTEGER NOT NULL)",
)


SUBSCRIPTION_DDL = (
    """CREATE TABLE sanity_subscriptions (
    owner_id TEXT NOT NULL, character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    private_umo TEXT NOT NULL, advance_minutes INTEGER NOT NULL DEFAULT 10 CHECK(advance_minutes>=0),
    notified INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0,
    retry_at REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
    last_checked REAL NOT NULL DEFAULT 0, current INTEGER, maximum INTEGER,
    full_at REAL, last_notified REAL, revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(owner_id,character_id))""",
    "CREATE TABLE private_sessions (owner_id TEXT PRIMARY KEY,private_umo TEXT NOT NULL)",
)

MASTERY_SUBSCRIPTION_DDL = """CREATE TABLE IF NOT EXISTS mastery_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id TEXT NOT NULL,
    character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    private_umo TEXT NOT NULL, trainee_id TEXT, trainee_name TEXT, target_skill INTEGER,
    specialize_level INTEGER, remaining_seconds INTEGER, expected_at REAL,
    last_checked REAL NOT NULL DEFAULT 0, notified INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0,
    UNIQUE(owner_id,character_id))"""

GARRISON_DDL = (
    """CREATE TABLE garrison_records (
    character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    season_id TEXT NOT NULL, record_key TEXT NOT NULL, payload TEXT NOT NULL,
    game_end_ts INTEGER NOT NULL, first_seen INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    PRIMARY KEY(character_id,season_id,record_key))""",
)


GARRISON_RANK_DDL = (
    """CREATE TABLE garrison_group_members (
    platform_id TEXT NOT NULL, group_id TEXT NOT NULL, owner_id TEXT NOT NULL, nickname TEXT NOT NULL,
    PRIMARY KEY(platform_id,group_id,owner_id))""",
    "CREATE INDEX garrison_latest ON garrison_records(character_id,season_id,game_end_ts DESC,record_key DESC)",
    "CREATE INDEX garrison_owners ON characters(owner_id,app_code,is_available)",
)


GARRISON_REFRESH_DDL = (
    """CREATE TABLE garrison_refresh_windows (
    platform_id TEXT NOT NULL, group_id TEXT NOT NULL, season_id TEXT NOT NULL, next_refresh_at INTEGER NOT NULL,
    PRIMARY KEY(platform_id,group_id,season_id))""",
)


GARRISON_QQ_IDENTITY_DDL = (
    """CREATE TABLE garrison_qq_identities (
    platform_id TEXT NOT NULL, owner_id TEXT NOT NULL, union_key TEXT NOT NULL,
    PRIMARY KEY(platform_id,owner_id))""",
    "CREATE INDEX garrison_qq_union_key ON garrison_qq_identities(platform_id,union_key)",
)

GARRISON_GROUP_QUERY_DDL = """CREATE TABLE garrison_group_queries (
    platform_id TEXT NOT NULL, group_id TEXT NOT NULL, owner_id TEXT NOT NULL, nickname TEXT NOT NULL,
    PRIMARY KEY(platform_id,group_id,owner_id))"""

GARRISON_SEASON_TROPHIES_DDL = """CREATE TABLE garrison_season_trophies (
    character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    season_id TEXT NOT NULL, trophies INTEGER NOT NULL CHECK(trophies>=0),
    PRIMARY KEY(character_id,season_id))"""

GARRISON_TROPHY_SYNC_DDL = (
    "ALTER TABLE garrison_season_trophies ADD COLUMN covered_before INTEGER",
    "ALTER TABLE garrison_season_trophies ADD COLUMN fetched_at INTEGER",
    "ALTER TABLE garrison_season_trophies ADD COLUMN pending_trophies INTEGER NOT NULL DEFAULT 0 CHECK(pending_trophies>=0)",
)

ROLE_PROFILE_REFRESH_DDL = """CREATE TABLE role_profile_refresh (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    last_checked_at INTEGER NOT NULL DEFAULT 0, next_check_at INTEGER NOT NULL)"""

CHARACTER_SELECT = """SELECT c.*,COALESCE(d.character_id=c.id,0) AS isdefault FROM characters c LEFT JOIN
    character_defaults d ON d.owner_id=c.owner_id AND d.app_code=c.app_code"""


def _role_profile_jitter(account_id: int) -> int:
    digest = hashlib.sha256(str(account_id).encode("ascii")).digest()
    return int.from_bytes(digest[:4], "big") % (ROLE_PROFILE_RETRY_INTERVAL + 1)


def _unique_owner_ids(owner_ids: list[str]) -> list[str]:
    if not isinstance(owner_ids, list) or any(not isinstance(owner, str) or not owner.strip() for owner in owner_ids):
        raise ValueError("候选用户 ID 列表无效")
    return list(dict.fromkeys(owner_ids))


def _merge_garrison_record(previous: dict | None, incoming: dict) -> dict:
    """Keep known per-unit details when a later match omits optional fields."""
    merged = (previous or {}) | incoming
    if not previous or "chessSquad" not in incoming:
        return merged
    old_squad = previous.get("chessSquad", [])
    chess_counts = Counter(unit.get("chessId") for unit in incoming["chessSquad"])
    char_counts = Counter(unit.get("charId") or unit.get("chessInfo", {}).get("charId")
                          for unit in incoming["chessSquad"])
    squad = []
    for unit in incoming["chessSquad"]:
        chess_id = unit.get("chessId")
        char_id = unit.get("charId") or unit.get("chessInfo", {}).get("charId")
        if (chess_id and chess_counts[chess_id] > 1) or (not chess_id and char_counts[char_id] > 1):
            squad.append(unit)
            continue
        candidates = [old for old in old_squad if chess_id and old.get("chessId") == chess_id]
        if not candidates and char_id and char_counts[char_id] == 1:
            candidates = [old for old in old_squad
                          if (old.get("charId") or old.get("chessInfo", {}).get("charId")) == char_id
                          and (not chess_id or not old.get("chessId"))]
        if len(candidates) == 1:
            old = candidates[0]
            old_char_id = old.get("charId") or old.get("chessInfo", {}).get("charId")
            if char_id and old_char_id and char_id != old_char_id:
                squad.append(unit)
                continue
            current = old | unit
            if "chessInfo" in unit:
                current["chessInfo"] = old.get("chessInfo", {}) | unit["chessInfo"]
            squad.append(current)
        else:
            squad.append(unit)
    merged["chessSquad"] = squad
    return merged


class SklandStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.migration_summary = {}

    @asynccontextmanager
    async def connection(self):
        async with aiosqlite.connect(self.path, timeout=30) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("PRAGMA foreign_keys=ON")
            try:
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        async with self.connection() as db:
            version = (await (await db.execute("PRAGMA user_version")).fetchone())[0]
            if version == SCHEMA_VERSION:
                return
            if version not in (0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17):
                raise RuntimeError(f"不支持的数据库版本：{version}，请保留原库")
            tables = {row[0] for row in await (await db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )).fetchall()}
            if version == 0 and tables - {"accounts", "characters", "gacha_records", "sign_results", "rogue_cache"}:
                raise RuntimeError("未知数据库结构，未执行迁移")
            if tables:
                backup = self.path.with_name(
                    self.path.name + f".pre-v{SCHEMA_VERSION}-" + datetime.now().strftime("%Y%m%d%H%M%S%f") + ".bak"
                )
                async with aiosqlite.connect(backup) as destination:
                    await db.backup(destination)
                self.migration_summary["backup"] = str(backup)
            await db.execute("BEGIN IMMEDIATE")
            # A second initializer may have finished while we backed up.
            version = (await (await db.execute("PRAGMA user_version")).fetchone())[0]
            if version == SCHEMA_VERSION:
                return
            if version == 0:
                old = {}
                for table in tables:
                    old[table] = [dict(row) for row in await (await db.execute(f"SELECT * FROM {table}")).fetchall()]
                    await db.execute(f"DROP TABLE {table}")
                for statement in DDL:
                    await db.execute(statement)
                if old:
                    await self._migrate(db, old)
            if version in (0, 3, 4):
                await self._upgrade_subscriptions(db)
            if version < 6:
                for statement in GARRISON_DDL:
                    await db.execute(statement)
            if version < 7:
                for statement in GARRISON_RANK_DDL:
                    await db.execute(statement)
            if version < 8:
                for statement in GARRISON_REFRESH_DDL:
                    await db.execute(statement)
            if version < 9:
                await db.execute("DROP TABLE IF EXISTS garrison_refresh_grants")
            if version < 10:
                for statement in GARRISON_QQ_IDENTITY_DDL:
                    await db.execute(statement)
            if version < 11:
                await db.execute(GARRISON_GROUP_QUERY_DDL)
                if version in (7, 8):
                    await db.execute("""INSERT INTO garrison_group_queries
                        SELECT platform_id,group_id,owner_id,nickname FROM garrison_group_members""")
                elif version >= 9:
                    await self._restore_garrison_group_queries(db)
            if version < 12:
                await db.execute(GARRISON_SEASON_TROPHIES_DDL)
            if version < 13:
                await db.execute(ROLE_PROFILE_REFRESH_DDL)
                accounts = await (await db.execute("SELECT id FROM accounts")).fetchall()
                now = int(time.time())
                await db.executemany("INSERT INTO role_profile_refresh(account_id,next_check_at) VALUES (?,?)",
                    ((row[0], now + _role_profile_jitter(row[0])) for row in accounts))
            if version < 14:
                for statement in GARRISON_TROPHY_SYNC_DDL:
                    await db.execute(statement)
            await db.execute(MASTERY_SUBSCRIPTION_DDL)
            if version < 16:
                columns = await (await db.execute("PRAGMA table_info(gacha_records)")).fetchall()
                if not any(r[1] == "pool_version" for r in columns):
                    await db.execute("ALTER TABLE gacha_records ADD COLUMN pool_version INTEGER")
            for statement in CHANNEL_DDL:
                await db.execute(statement)
            await db.execute("""CREATE TABLE IF NOT EXISTS ef_year_sources (
                character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
                source TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(character_id, source))""")
            await db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        if self.migration_summary:
            logger.info("森空岛数据库迁移：%s", self.migration_summary)

    async def _restore_garrison_group_queries(self, db) -> None:
        """Recover personal-query entries from the latest backup before rosters were mixed in."""
        backups = [path for target in (8, 9, 10)
                   for path in self.path.parent.glob(f"{self.path.name}.pre-v{target}-*.bak")]
        for path in sorted(backups, key=lambda path: path.name.rsplit("-", 1)[1], reverse=True):
            try:
                async with aiosqlite.connect(path.absolute().as_uri() + "?mode=ro", uri=True) as backup:
                    version = (await (await backup.execute("PRAGMA user_version")).fetchone())[0]
                    if version not in (7, 8):
                        continue
                    rows = await (await backup.execute("""SELECT m.platform_id,m.group_id,m.owner_id,m.nickname,a.id,a.user_id
                        FROM garrison_group_members m JOIN accounts a ON a.owner_id=m.owner_id""")).fetchall()
            except aiosqlite.Error as exc:
                logger.warning("读取旧版卫戍查询记录备份失败：%s", type(exc).__name__)
                continue
            await db.executemany("""INSERT OR IGNORE INTO garrison_group_queries
                SELECT ?,?,?,? WHERE EXISTS (SELECT 1 FROM accounts WHERE id=? AND owner_id=? AND user_id IS ?)""",
                [(platform, group, owner, name, account_id, owner, user_id)
                 for platform, group, owner, name, account_id, user_id in rows])
            return

    async def _upgrade_subscriptions(self, db) -> None:
        await db.execute("DROP TABLE IF EXISTS credential_groups")
        for statement in SUBSCRIPTION_DDL:
            await db.execute(statement)

    async def private_session(self, owner_id: str) -> str | None:
        async with self.connection() as db:
            row = await (await db.execute("SELECT private_umo FROM private_sessions WHERE owner_id=?", (owner_id,))).fetchone()
            return row[0] if row else None

    async def remember_private_session(self, owner_id: str, private_umo: str) -> None:
        async with self.connection() as db:
            await db.execute("INSERT INTO private_sessions VALUES (?,?) ON CONFLICT(owner_id) DO UPDATE SET private_umo=excluded.private_umo", (owner_id, private_umo))
            await db.execute("UPDATE sanity_subscriptions SET private_umo=?,revision=revision+1 WHERE owner_id=? AND private_umo<>?", (private_umo, owner_id, private_umo))
            await db.execute("UPDATE mastery_subscriptions SET private_umo=?,revision=revision+1 WHERE owner_id=? AND private_umo<>?", (private_umo, owner_id, private_umo))

    async def subscribe_sanity(self, owner_id: str, character_id: int, private_umo: str, advance_minutes: int = 10) -> None:
        if not isinstance(advance_minutes, int) or advance_minutes < 0:
            raise ValueError("提前分钟须为非负整数")
        if advance_minutes > 2**63 - 1:
            raise ValueError("提前分钟数值过大")
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if not await (await db.execute("SELECT 1 FROM characters WHERE id=? AND owner_id=? AND is_available=1", (character_id, owner_id))).fetchone():
                raise ValueError("角色已不可用，请重新查看 /sk char")
            await db.execute("""INSERT INTO sanity_subscriptions(owner_id,character_id,private_umo,advance_minutes)
                VALUES (?,?,?,?) ON CONFLICT(owner_id,character_id) DO UPDATE SET
                private_umo=excluded.private_umo,advance_minutes=excluded.advance_minutes,revision=revision+1""",
                (owner_id, character_id, private_umo, advance_minutes))

    async def list_sanity_subscriptions(self, owner_id: str | None = None) -> list[SanitySubscription]:
        async with self.connection() as db:
            sql = "SELECT * FROM sanity_subscriptions"
            rows = await (await db.execute(sql + (" WHERE owner_id=?" if owner_id is not None else "") + " ORDER BY owner_id,character_id", (owner_id,) if owner_id is not None else ())).fetchall()
            return [SanitySubscription(**dict(row)) for row in rows]

    async def update_sanity_subscription(self, subscription: SanitySubscription, **changes) -> bool:
        allowed = {"notified", "blocked", "retry_at", "last_error", "last_checked", "current", "maximum", "full_at", "last_notified"}
        if not changes or changes.keys() - allowed:
            raise ValueError("无效订阅状态字段")
        async with self.connection() as db:
            cursor = await db.execute("UPDATE sanity_subscriptions SET " + ",".join(f"{key}=?" for key in changes) + " WHERE owner_id=? AND character_id=? AND revision=?",
                (*changes.values(), subscription.owner_id, subscription.character_id, subscription.revision))
            return cursor.rowcount > 0

    async def unsubscribe_sanity(self, owner_id: str, game: str, character_id: int | None = None) -> int:
        async with self.connection() as db:
            sql = "DELETE FROM sanity_subscriptions WHERE owner_id=? AND character_id IN (SELECT id FROM characters WHERE owner_id=? AND app_code=?)"
            params = [owner_id, owner_id, game]
            if character_id is not None:
                sql += " AND character_id=?"
                params.append(character_id)
            return (await db.execute(sql, params)).rowcount

    async def subscribe_mastery(self, owner_id: str, character_id: int, private_umo: str) -> None:
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            role = await (await db.execute(
                "SELECT 1 FROM characters WHERE id=? AND owner_id=? AND app_code='arknights' AND is_available=1",
                (character_id, owner_id),
            )).fetchone()
            if not role:
                raise ValueError("明日方舟角色已不可用，请重新查看 /sk char")
            await db.execute("""INSERT INTO mastery_subscriptions(owner_id,character_id,private_umo)
                VALUES (?,?,?) ON CONFLICT(owner_id,character_id) DO UPDATE SET
                private_umo=excluded.private_umo,revision=revision+1""", (owner_id, character_id, private_umo))

    async def list_mastery_subscriptions(self, owner_id: str | None = None) -> list[MasterySubscription]:
        async with self.connection() as db:
            sql = "SELECT * FROM mastery_subscriptions"
            params = ()
            if owner_id is not None:
                sql += " WHERE owner_id=?"
                params = (owner_id,)
            rows = await (await db.execute(sql + " ORDER BY owner_id,character_id", params)).fetchall()
            return [MasterySubscription(**dict(row)) for row in rows]

    async def update_mastery_subscription(self, subscription: MasterySubscription, **changes) -> bool:
        allowed = {"trainee_id", "trainee_name", "target_skill", "specialize_level", "remaining_seconds",
                   "expected_at", "last_checked", "notified", "blocked", "retry_at", "last_error"}
        if not changes or changes.keys() - allowed:
            raise ValueError("无效专精订阅状态字段")
        async with self.connection() as db:
            assignments = ",".join(f"{key}=?" for key in changes)
            cursor = await db.execute(
                f"UPDATE mastery_subscriptions SET {assignments} WHERE id=? AND revision=? AND retry_at=? AND notified=?",
                (*changes.values(), subscription.id, subscription.revision, subscription.retry_at, subscription.notified),
            )
            return cursor.rowcount > 0

    async def unsubscribe_mastery(self, owner_id: str, character_id: int | None = None) -> int:
        async with self.connection() as db:
            sql, params = "DELETE FROM mastery_subscriptions WHERE owner_id=?", [owner_id]
            if character_id is not None:
                sql += " AND character_id=?"
                params.append(character_id)
            return (await db.execute(sql, params)).rowcount

    async def _migrate(self, db, old: dict) -> None:
        accounts = {r["owner_id"]: r for r in old.get("accounts", [])}
        for role in old.get("characters", []):
            accounts.setdefault(role["owner_id"], dict(owner_id=role["owner_id"], access_token=None, cred="", cred_token="", user_id=None))
        ids = {}
        for owner, row in accounts.items():
            cursor = await db.execute("INSERT INTO accounts(owner_id,access_token,cred,cred_token,user_id) VALUES (?,?,?,?,?)",
                (owner, row.get("access_token"), row["cred"], row["cred_token"], row.get("user_id")))
            ids[owner] = cursor.lastrowid
        defaults = set()
        for row in sorted(old.get("characters", []), key=lambda r: (-r["is_default"], r["nickname"])):
            role = Character(row["owner_id"], row["uid"], row["role_id"] or None, row["app_code"],
                row["channel_master_id"], row["nickname"], bool(row["is_default"]), account_id=ids[row["owner_id"]],
                is_skland_default=bool(row["is_default"]))
            await self._upsert_role(db, role)
            key = (role.owner_id, role.app_code)
            if key not in defaults:
                await db.execute("INSERT INTO character_defaults VALUES (?,?,?)", (*key, role.id))
                defaults.add(key)
        unresolved = 0
        for kind, table in (("gacha", "gacha_records"), ("sign", "sign_results")):
            for row in old.get(table, []):
                game = row.get("app_code", row.get("game"))
                column, value = ("uid", row["char_uid"]) if kind == "gacha" else ("nickname", row["nickname"])
                matches = await (await db.execute(f"SELECT id FROM characters WHERE owner_id=? AND app_code=? AND {column}=?",
                    (row["owner_id"], game, value))).fetchall()
                if len(matches) != 1:
                    await self._unresolved(db, kind, row, "旧数据无法唯一确定区服或角色")
                    unresolved += 1
                elif kind == "gacha":
                    await self._insert_gacha(db, GachaRecord(**row, character_id=matches[0][0]))
                else:
                    await db.execute("INSERT INTO sign_results VALUES (?,?,?,?,?,?)",
                        (matches[0][0], row["game"], row["owner_id"], row["nickname"], row["result"], row["updated_at"]))
        for row in old.get("rogue_cache", []):
            await db.execute("INSERT INTO rogue_cache VALUES (?,?,?)", (row["owner_id"], row["payload"], row["updated_at"]))
        self.migration_summary.update(accounts=len(ids), roles=len(old.get("characters", [])), unresolved=unresolved)

    @staticmethod
    async def _unresolved(db, kind, payload, reason):
        await db.execute("INSERT OR IGNORE INTO unresolved_records(kind,owner_id,payload,reason) VALUES (?,?,?,?)",
            (kind, payload["owner_id"], json.dumps(payload, ensure_ascii=False, sort_keys=True), reason))

    @staticmethod
    async def _bump(db, owner):
        await db.execute("INSERT INTO owner_versions VALUES (?,1) ON CONFLICT(owner_id) DO UPDATE SET version=version+1", (owner,))

    async def owner_version(self, owner: str, db=None) -> int:
        if db is None:
            async with self.connection() as connection:
                return await self.owner_version(owner, connection)
        row = await (await db.execute("SELECT version FROM owner_versions WHERE owner_id=?", (owner,))).fetchone()
        return row[0] if row else 0

    async def _check_version(self, db, owner, expected):
        if expected is not None and await self.owner_version(owner, db) != expected:
            raise ValueError("账号或角色数据已变化，请重新查看并确认")

    async def _save_account(self, db, account: Account):
        if account.id is None and account.user_id:
            row = await (await db.execute("SELECT id FROM accounts WHERE owner_id=? AND user_id=?", (account.owner_id, account.user_id))).fetchone()
            if row:
                account.id = row[0]
        values = (account.access_token, account.cred, account.cred_token, account.user_id)
        if account.id is not None:
            cursor = await db.execute("UPDATE accounts SET access_token=?,cred=?,cred_token=?,user_id=? WHERE id=? AND owner_id=?", (*values, account.id, account.owner_id))
            if not cursor.rowcount:
                raise ValueError("账号已解绑，请重新绑定")
        else:
            cursor = await db.execute("INSERT INTO accounts(access_token,cred,cred_token,user_id,owner_id) VALUES (?,?,?,?,?)", (*values, account.owner_id))
            account.id = cursor.lastrowid

    async def save_account(self, account: Account) -> None:
        async with self.connection() as db:
            await self._save_account(db, account)
            await self._bump(db, account.owner_id)

    async def save_refreshed_credentials(self, account: Account, original: tuple[str, str]) -> None:
        async with self.connection() as db:
            cursor = await db.execute("UPDATE accounts SET cred=?,cred_token=? WHERE id=? AND owner_id=? AND cred=? AND cred_token=?",
                (account.cred, account.cred_token, account.id, account.owner_id, *original))
            if not cursor.rowcount:
                raise ValueError("账号凭证已变更，请重试查询")

    async def get_account(self, owner_id: str, account_id: int | None = None) -> Account | None:
        async with self.connection() as db:
            sql, params = "SELECT * FROM accounts WHERE owner_id=?", [owner_id]
            if account_id is not None:
                sql += " AND id=?"
                params.append(account_id)
            row = await (await db.execute(sql + " ORDER BY id LIMIT 1", params)).fetchone()
            return Account(**dict(row)) if row else None

    async def list_accounts(self, owner_id: str | None = None) -> list[Account]:
        async with self.connection() as db:
            rows = await (await db.execute("SELECT * FROM accounts" + (" WHERE owner_id=?" if owner_id is not None else "") + " ORDER BY id",
                (owner_id,) if owner_id is not None else ())).fetchall()
            return [Account(**dict(row)) for row in rows]

    async def filter_bound_owners(self, owner_ids: list[str]) -> list[str]:
        """Filter caller-scoped IDs without exporting account or credential rows."""
        candidates = _unique_owner_ids(owner_ids)
        bound = set()
        async with self.connection() as db:
            for index in range(0, len(candidates), 400):
                chunk = candidates[index:index + 400]
                rows = await (await db.execute("SELECT DISTINCT owner_id FROM accounts WHERE owner_id IN ("
                    + ",".join("?" for _ in chunk) + ")", chunk)).fetchall()
                bound.update(row["owner_id"] for row in rows)
        return [owner for owner in candidates if owner in bound]

    async def delete_account(self, owner_id: str, account_ids: list[int] | None = None, *, expected_version=None) -> bool:
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            await self._check_version(db, owner_id, expected_version)
            sql, params = "DELETE FROM accounts WHERE owner_id=?", [owner_id]
            if account_ids is not None:
                if not account_ids:
                    return False
                sql += " AND id IN (" + ",".join("?" for _ in account_ids) + ")"
                params.extend(account_ids)
            cursor = await db.execute(sql, params)
            await db.execute("DELETE FROM query_context WHERE owner_id=?", (owner_id,))
            await db.execute("DELETE FROM rogue_cache WHERE owner_id=?", (owner_id,))
            if not await (await db.execute("SELECT 1 FROM accounts WHERE owner_id=?", (owner_id,))).fetchone():
                await db.execute("DELETE FROM unresolved_records WHERE owner_id=?", (owner_id,))
                await db.execute("DELETE FROM garrison_group_members WHERE owner_id=?", (owner_id,))
                await db.execute("DELETE FROM garrison_group_queries WHERE owner_id=?", (owner_id,))
                await db.execute("DELETE FROM garrison_qq_identities WHERE owner_id=?", (owner_id,))
            await self._bump(db, owner_id)
            return cursor.rowcount > 0

    @staticmethod
    async def _upsert_role(db, role: Character):
        cursor = await db.execute("""INSERT INTO characters(account_id,owner_id,uid,role_id,app_code,
            channel_master_id,nickname,server_name,level,is_available,is_skland_default) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(account_id,app_code,channel_master_id,role_id) DO UPDATE SET uid=excluded.uid,
            nickname=COALESCE(NULLIF(excluded.nickname,''),characters.nickname),server_name=excluded.server_name,level=excluded.level,
            is_available=excluded.is_available,is_skland_default=excluded.is_skland_default RETURNING id""",
            (role.account_id, role.owner_id, role.uid, role.role_id or role.uid, role.app_code, role.channel_master_id,
             role.nickname if role.nickname.strip() else "", role.server_name, role.level,
             int(role.is_available), int(role.is_skland_default or role.isdefault)))
        role.id = (await cursor.fetchone())[0]

    async def _reconcile(self, db, owner_id, account_id, chars):
        before = {r[0] for r in await (await db.execute("SELECT DISTINCT app_code FROM characters WHERE owner_id=? AND is_available=1", (owner_id,))).fetchall()}
        await db.execute("UPDATE characters SET is_available=0 WHERE account_id=?", (account_id,))
        seen = set()
        for role in chars:
            if role.owner_id != owner_id:
                raise ValueError("角色归属不匹配")
            key = (role.app_code, role.channel_master_id, role.role_id or role.uid)
            if key in seen:
                raise ValueError("接口返回了重复角色")
            seen.add(key)
            role.account_id = account_id
            await self._upsert_role(db, role)
        # The first UPDATE temporarily disables every role, so check only after restoring the current set.
        await db.execute("""UPDATE channel_groups SET character_id=NULL, seen='[]', pending='[]',
            result='expired', revision=revision+1 WHERE character_id IN
            (SELECT id FROM characters WHERE account_id=? AND is_available=0)""", (account_id,))
        await db.execute("DELETE FROM character_defaults WHERE character_id IN (SELECT id FROM characters WHERE is_available=0)")
        for game in ("arknights", "endfield"):
            default = await (await db.execute("SELECT 1 FROM character_defaults WHERE owner_id=? AND app_code=?", (owner_id, game))).fetchone()
            if default or game in before:
                continue
            roles = await (await db.execute("SELECT id,is_skland_default FROM characters WHERE owner_id=? AND app_code=? AND is_available=1 ORDER BY id", (owner_id, game))).fetchall()
            remote = [r for r in roles if r[1]]
            chosen = remote[0] if len(remote) == 1 else roles[0] if len(roles) == 1 else None
            if chosen:
                await db.execute("INSERT INTO character_defaults VALUES (?,?,?)", (owner_id, game, chosen[0]))

    async def commit_binding(self, account: Account, chars: list[Character], expected_version: int) -> None:
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            await self._check_version(db, account.owner_id, expected_version)
            await self._save_account(db, account)
            await self._reconcile(db, account.owner_id, account.id, chars)
            await self._record_role_profile_check(db, account.id, int(time.time()))
            await self._bump(db, account.owner_id)

    async def replace_characters(self, owner_id: str, chars: list[Character], account_id: int | None = None, *, expected_version=None) -> None:
        if account_id is None:
            accounts = await self.list_accounts(owner_id)
            if len(accounts) != 1:
                raise ValueError("同步角色需要明确所属账号")
            account_id = accounts[0].id
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            await self._check_version(db, owner_id, expected_version)
            if not await (await db.execute("SELECT 1 FROM accounts WHERE id=? AND owner_id=?", (account_id, owner_id))).fetchone():
                raise ValueError("账号不存在")
            await self._reconcile(db, owner_id, account_id, chars)
            await self._record_role_profile_check(db, account_id, int(time.time()))
            await self._bump(db, owner_id)

    @staticmethod
    async def _record_role_profile_check(db, account_id: int, checked_at: int) -> None:
        await db.execute("""INSERT INTO role_profile_refresh(account_id,last_checked_at,next_check_at) VALUES (?,?,?)
            ON CONFLICT(account_id) DO UPDATE SET last_checked_at=excluded.last_checked_at,next_check_at=excluded.next_check_at""",
            (account_id, checked_at, checked_at + ROLE_PROFILE_INTERVAL + _role_profile_jitter(account_id)))

    async def due_role_profile_accounts(self, now: int, *, owner_id: str | None = None,
                                        limit: int | None = None) -> list[tuple[str, int]]:
        sql = """SELECT a.owner_id,a.id FROM role_profile_refresh r JOIN accounts a ON a.id=r.account_id
            WHERE r.next_check_at<=? AND EXISTS (SELECT 1 FROM characters c WHERE c.account_id=a.id
                AND c.is_available=1 AND c.app_code IN ('arknights','endfield'))"""
        params = [now]
        if owner_id is not None:
            sql += " AND a.owner_id=?"
            params.append(owner_id)
        sql += " ORDER BY r.next_check_at,a.id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        async with self.connection() as db:
            return [(row[0], row[1]) for row in await (await db.execute(sql, params)).fetchall()]

    async def get_due_role_profile_account(self, owner_id: str, account_id: int, now: int) -> tuple[Account, int, int] | None:
        async with self.connection() as db:
            row = await (await db.execute("""SELECT a.*,r.next_check_at,COALESCE(v.version,0) AS version
                FROM accounts a JOIN role_profile_refresh r ON r.account_id=a.id
                LEFT JOIN owner_versions v ON v.owner_id=a.owner_id
                WHERE a.owner_id=? AND a.id=? AND r.next_check_at<=?""", (owner_id, account_id, now))).fetchone()
        if row is None:
            return None
        account = dict(row)
        version, next_check_at = account.pop("version"), account.pop("next_check_at")
        return Account(**account), version, next_check_at

    async def apply_role_profile_check(self, owner_id: str, account_id: int,
                                       nicknames: dict[tuple[str, str, str], str], *,
                                       expected_version: int, expected_check_at: int, now: int) -> bool:
        """Record one check and update matching nicknames without reconciling bindings."""
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            scheduled = await (await db.execute("""SELECT 1 FROM role_profile_refresh r
                JOIN accounts a ON a.id=r.account_id WHERE a.owner_id=? AND a.id=? AND r.next_check_at=?""",
                (owner_id, account_id, expected_check_at))).fetchone()
            if not scheduled or await self.owner_version(owner_id, db) != expected_version:
                logger.debug("跳过过期的角色昵称刷新（账号 %s）", account_id)
                return False

            rows = await (await db.execute("""SELECT id,app_code,channel_master_id,role_id,nickname FROM characters
                WHERE account_id=? AND owner_id=? AND is_available=1""", (account_id, owner_id))).fetchall()
            found = False
            changes = []
            for row in rows:
                nickname = nicknames.get((row["app_code"], row["channel_master_id"], row["role_id"]))
                if nickname and nickname.strip():
                    found = True
                    if nickname != row["nickname"]:
                        changes.append((nickname, row["id"]))
            if not found:
                await db.execute("UPDATE role_profile_refresh SET next_check_at=? WHERE account_id=?",
                    (now + ROLE_PROFILE_RETRY_INTERVAL, account_id))
                return False

            await self._record_role_profile_check(db, account_id, now)
            if changes:
                await db.executemany("UPDATE characters SET nickname=? WHERE id=?", changes)
                await self._bump(db, owner_id)
            return bool(changes)

    async def get_characters(self, owner_id: str, game: str | None = None, *, include_unavailable=False) -> list[Character]:
        sql = CHARACTER_SELECT + " WHERE c.owner_id=?"
        params = [owner_id]
        if game:
            sql += " AND c.app_code=?"
            params.append(game)
        if not include_unavailable:
            sql += " AND c.is_available=1"
        async with self.connection() as db:
            rows = await (await db.execute(sql + " ORDER BY c.account_id,c.app_code,c.channel_master_id,c.role_id", params)).fetchall()
            return [Character(**dict(row)) for row in rows]

    async def get_arknights_characters_by_owner(self, owner_ids: list[str]) -> dict[str, list[Character]]:
        candidates = _unique_owner_ids(owner_ids)
        by_owner = {owner: [] for owner in candidates}
        if not candidates:
            return by_owner
        async with self.connection() as db:
            for index in range(0, len(candidates), 400):
                chunk = candidates[index:index + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = await (await db.execute(CHARACTER_SELECT + f""" WHERE c.app_code='arknights'
                    AND c.is_available=1 AND c.owner_id IN ({placeholders})
                    ORDER BY c.account_id,c.channel_master_id,c.role_id""", chunk)).fetchall()
                for row in rows:
                    by_owner[row["owner_id"]].append(Character(**dict(row)))
        return by_owner

    async def set_default(self, owner_id: str, game: str, character_id: int) -> None:
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if not await (await db.execute("SELECT 1 FROM characters WHERE id=? AND owner_id=? AND app_code=? AND is_available=1", (character_id, owner_id, game))).fetchone():
                raise ValueError("角色序号无效，请查看最新角色卡")
            await db.execute("INSERT INTO character_defaults VALUES (?,?,?) ON CONFLICT(owner_id,app_code) DO UPDATE SET character_id=excluded.character_id", (owner_id, game, character_id))
            await self._bump(db, owner_id)

    async def save_sign_result(self, game, owner_id, nickname, result, updated_at, *, character_id=None):
        async with self.connection() as db:
            if character_id is None:
                rows = await (await db.execute("SELECT id FROM characters WHERE owner_id=? AND app_code=? AND nickname=?", (owner_id, game, nickname))).fetchall()
                character_id = rows[0][0] if len(rows) == 1 else None
            if character_id is None:
                await self._unresolved(db, "sign", dict(game=game, owner_id=owner_id, nickname=nickname, result=result, updated_at=updated_at), "无法唯一确定角色")
                return
            await db.execute("""INSERT INTO sign_results VALUES (?,?,?,?,?,?) ON CONFLICT(character_id) DO UPDATE SET
                nickname=excluded.nickname,result=excluded.result,updated_at=excluded.updated_at""", (character_id, game, owner_id, nickname, result, updated_at))

    async def get_sign_results(self, game: str, owner_id: str | None = None, *, character_id=None) -> list[dict]:
        sql, params = """SELECT s.character_id,s.game,s.owner_id,c.nickname,s.result,s.updated_at,
            c.channel_master_id,c.server_name,c.account_id FROM sign_results s
            JOIN characters c ON c.id=s.character_id WHERE s.game=?""", [game]
        if owner_id is not None:
            sql += " AND s.owner_id=?"
            params.append(owner_id)
        if character_id is not None:
            sql += " AND s.character_id=?"
            params.append(character_id)
        async with self.connection() as db:
            return [dict(r) for r in await (await db.execute(sql + " ORDER BY s.updated_at DESC,s.character_id", params)).fetchall()]

    @staticmethod
    async def _insert_gacha(db, record):
        data = asdict(record)
        if data["pool_version"] is None:
            # The legacy v0 migration also uses this path before adding the column.
            del data["pool_version"]
        cursor = await db.execute("INSERT OR IGNORE INTO gacha_records(" + ",".join(data) + ") VALUES (" + ",".join("?" for _ in data) + ")", tuple(data.values()))
        if cursor.rowcount == 0 and record.pool_version is not None:
            await db.execute("""UPDATE gacha_records SET pool_version=? WHERE character_id=? AND item_type=?
                AND gacha_ts=? AND pos=? AND pool_id=? AND pool_version IS NULL""",
                (record.pool_version, record.character_id, record.item_type, record.gacha_ts, record.pos, record.pool_id))
        return max(cursor.rowcount, 0)

    async def save_gacha_records(self, records: list[GachaRecord]) -> int:
        inserted = 0
        async with self.connection() as db:
            for record in records:
                if record.character_id is None:
                    rows = await (await db.execute("SELECT id FROM characters WHERE owner_id=? AND uid=? AND app_code=?", (record.owner_id, record.char_uid, record.app_code))).fetchall()
                    if len(rows) != 1:
                        before = db.total_changes
                        await self._unresolved(db, "gacha", asdict(record), "无法唯一确定角色")
                        inserted += db.total_changes - before
                        continue
                    record.character_id = rows[0][0]
                inserted += await self._insert_gacha(db, record)
        return inserted

    async def get_gacha_records(self, owner_id, char_uid, app_code, *, character_id=None) -> list[GachaRecord]:
        sql, params = "SELECT * FROM gacha_records WHERE owner_id=? AND app_code=?", [owner_id, app_code]
        if character_id is not None:
            sql += " AND character_id=?"
            params.append(character_id)
        else:
            sql += " AND char_uid=?"
            params.append(char_uid)
        async with self.connection() as db:
            return [GachaRecord(**dict(r)) for r in await (await db.execute(sql + " ORDER BY gacha_ts DESC,pos DESC", params)).fetchall()]

    async def ef_year_sources(self, char: Character) -> dict:
        async with self.connection() as db:
            cursor = await db.execute("""SELECT source, payload FROM ef_year_sources s
                JOIN characters c ON c.id=s.character_id WHERE c.owner_id=? AND c.id=?
                AND c.app_code='endfield' AND c.is_available=1""", (char.owner_id, char.id))
            return {row["source"]: json.loads(row["payload"]) for row in await cursor.fetchall()}

    async def save_ef_year_source(self, char: Character, source: str, payload: dict) -> None:
        async with self.connection() as db:
            cursor = await db.execute("""INSERT INTO ef_year_sources(character_id, source, payload)
                SELECT id, ?, ? FROM characters WHERE owner_id=? AND id=? AND is_available=1
                AND app_code='endfield' AND role_id=? AND channel_master_id=?
                ON CONFLICT(character_id, source) DO UPDATE SET payload=excluded.payload""",
                (source, json.dumps(payload, ensure_ascii=False), char.owner_id, char.id,
                 char.role_id or "", char.channel_master_id))
            if not cursor.rowcount:
                raise ValueError("角色已变化或解绑，请重新查询年报")

    async def save_rogue_cache(self, owner_id: str, payload: dict) -> None:
        async with self.connection() as db:
            await db.execute("INSERT INTO rogue_cache VALUES (?,?,datetime('now')) ON CONFLICT(owner_id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at", (owner_id, json.dumps(payload, ensure_ascii=False)))

    async def get_rogue_cache(self, owner_id: str) -> dict | None:
        async with self.connection() as db:
            row = await (await db.execute("SELECT payload FROM rogue_cache WHERE owner_id=?", (owner_id,))).fetchone()
            return json.loads(row[0]) if row else None

    async def merge_garrison_history(
        self, owner_id: str, character_id: int, history: GarrisonHistory, *, season_id: str = GARRISON_SEASON,
        group: GarrisonGroupMember | None = None, refresh_scope: tuple[str, str] | None = None,
    ) -> GarrisonHistory:
        """Atomically merge overlapping server windows without deleting older matches."""
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if not await (await db.execute(
                "SELECT 1 FROM characters WHERE id=? AND owner_id=? AND app_code='arknights' AND is_available=1",
                (character_id, owner_id),
            )).fetchone():
                raise ValueError("角色已变化或解绑，请重新查询卫戍协议")
            if refresh_scope is not None and not await (await db.execute(
                "SELECT 1 FROM garrison_group_members WHERE platform_id=? AND group_id=? AND owner_id=?",
                (*refresh_scope, owner_id),
            )).fetchone():
                raise ValueError("该成员已不在本群排行更新范围内")
            rows = await (await db.execute(
                "SELECT record_key,payload FROM garrison_records WHERE character_id=? AND season_id=?",
                (character_id, season_id),
            )).fetchall()
            saved = {row["record_key"]: json.loads(row["payload"]) for row in rows}
            added = 0
            now = int(time.time())
            for record in history.records:
                incoming = record.model_dump(mode="json", exclude_unset=True)
                if record.id:
                    key = "id:" + record.id
                else:
                    # Valid API records have an ID. A stable timestamp identity also
                    # keeps ID-less responses from being counted on every query.
                    identity = [record.gameStartTs or record.gameEndTs, record.modeType, record.modeDifficulty]
                    if not identity[0]:
                        identity = incoming
                    key = "fallback:" + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
                previous = saved.get(key)
                merged = _merge_garrison_record(previous, incoming)
                if previous == merged:
                    continue
                canonical = GarrisonRecord.model_validate(merged)
                await db.execute("""INSERT INTO garrison_records VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT(character_id,season_id,record_key) DO UPDATE SET
                    payload=excluded.payload,game_end_ts=excluded.game_end_ts,updated_at=excluded.updated_at""",
                    (character_id, season_id, key, json.dumps(merged, ensure_ascii=False, sort_keys=True),
                     canonical.gameEndTs, now, now))
                added += previous is None
                saved[key] = merged
            records = [GarrisonRecord.model_validate(saved[key]) for key in sorted(
                saved, key=lambda key: (saved[key].get("gameEndTs", 0), key), reverse=True)]
            total_trophies, pending_trophies = await self._merge_garrison_trophies(
                db, character_id, season_id, history.total_trophies, records, history.fetched_at or now,
            )
            if group is not None:
                await db.execute("""INSERT INTO garrison_group_queries(platform_id,group_id,owner_id,nickname)
                    VALUES (?,?,?,?) ON CONFLICT(platform_id,group_id,owner_id) DO UPDATE SET nickname=excluded.nickname""",
                    (group.platform_id, group.group_id, owner_id, group.nickname))
            by_id = {record.id: record for record in records if record.id}
            return GarrisonHistory(
                career=history.career, player=history.player, fetched_at=history.fetched_at,
                favourRecords=[by_id.get(record.id, record) for record in history.favourRecords],
                records=records, total_trophies=total_trophies, pending_trophies=pending_trophies,
                is_archived=True, new_count=added,
            )

    async def garrison_teammates(self, role: Character, record: GarrisonRecord):
        """Resolve only exact multiplayer matches belonging to currently bound roles."""
        scene = record.joint_scene_id
        if not scene or not record.activityId:
            return []
        async with self.connection() as db:
            rows = await (await db.execute("""SELECT c.owner_id,c.uid,c.role_id,c.app_code,c.channel_master_id,
                c.nickname,c.id,c.account_id,r.payload FROM garrison_records r
                JOIN characters c ON c.id=r.character_id
                WHERE r.season_id=? AND c.app_code='arknights' AND c.is_available=1
                AND json_extract(r.payload,'$.sceneId')=? AND json_extract(r.payload,'$.modeType')='MULTI'
                AND json_extract(r.payload,'$.activityId')=?
                ORDER BY r.updated_at DESC, c.id""", (GARRISON_SEASON, scene, record.activityId))).fetchall()
        seen = {(role.channel_master_id, role.uid)}
        teammates = []
        for row in rows:
            identity = (row["channel_master_id"], row["uid"])
            if identity in seen:
                continue
            seen.add(identity)
            values = dict(row)
            match = GarrisonRecord.model_validate_json(values.pop("payload"))
            teammates.append((Character(**values), match))
            if len(teammates) == 3:
                break
        return teammates

    @staticmethod
    async def _merge_garrison_trophies(
        db: aiosqlite.Connection, character_id: int, season_id: str,
        total: int | None, records: list[GarrisonRecord], fetched_at: int,
    ) -> tuple[int | None, int]:
        snapshot = await (await db.execute(
            "SELECT trophies,covered_before,fetched_at FROM garrison_season_trophies WHERE character_id=? AND season_id=?",
            (character_id, season_id),
        )).fetchone()
        if total is None and snapshot is None:
            return None, 0
        covered_before = snapshot["covered_before"] if snapshot is not None else None
        last_fetched_at = snapshot["fetched_at"] if snapshot is not None else None
        if total is None or (last_fetched_at is not None and fetched_at < last_fetched_at):
            total = snapshot["trophies"]
        else:
            cutoff = garrison_trophy_cutoff(fetched_at)
            # A response may still contain the prior total just after the daily batch is due.
            awaiting_batch = (
                covered_before is not None and cutoff > covered_before and total == snapshot["trophies"]
                and any(covered_before <= record.gameEndTs < cutoff and garrison_match_trophies(record)
                        for record in records)
            )
            if not awaiting_batch:
                covered_before = cutoff
            last_fetched_at = fetched_at
        pending = 0
        if covered_before is not None:
            pending = sum(garrison_match_trophies(record) for record in records
                          if record.gameEndTs > 0 and record.gameEndTs >= covered_before)
        await db.execute("""INSERT INTO garrison_season_trophies
            (character_id,season_id,trophies,covered_before,fetched_at,pending_trophies) VALUES (?,?,?,?,?,?)
            ON CONFLICT(character_id,season_id) DO UPDATE SET trophies=excluded.trophies,
            covered_before=excluded.covered_before,fetched_at=excluded.fetched_at,pending_trophies=excluded.pending_trophies""",
            (character_id, season_id, total, covered_before, last_fetched_at, pending))
        return total, pending

    async def garrison_group_query_members(self, platform_id: str, group_id: str, *, db=None) -> dict[str, str]:
        """Read members who made a personal Garrison query in this group."""
        if db is None:
            async with self.connection() as connection:
                return await self.garrison_group_query_members(platform_id, group_id, db=connection)
        prefix = platform_id + ":"
        rows = await (await db.execute("""SELECT q.owner_id,q.nickname FROM garrison_group_queries q
            WHERE q.platform_id=? AND q.group_id=? AND EXISTS (
                SELECT 1 FROM characters c WHERE c.owner_id=q.owner_id AND c.app_code='arknights' AND c.is_available=1)""",
            (platform_id, group_id))).fetchall()
        return {row["owner_id"][len(prefix):]: row["nickname"] for row in rows if row["owner_id"].startswith(prefix)}

    @staticmethod
    async def _save_garrison_qq_identities(db, platform_id: str, keys_by_owner: dict[str, str]) -> None:
        await db.executemany("""INSERT INTO garrison_qq_identities(platform_id,owner_id,union_key)
            SELECT ?,?,? WHERE EXISTS (
                SELECT 1 FROM characters WHERE owner_id=? AND app_code='arknights' AND is_available=1)
            ON CONFLICT(platform_id,owner_id) DO UPDATE SET union_key=excluded.union_key
            WHERE garrison_qq_identities.union_key<>excluded.union_key""",
            [(platform_id, owner, key, owner) for owner, key in keys_by_owner.items()])

    async def remember_garrison_qq_identity(self, platform_id: str, owner_id: str, union_openid: str) -> None:
        """Associate an authenticated QQ sender with its Ark binding for ranking only."""
        union_key = hashlib.sha256(union_openid.encode()).hexdigest()
        async with self.connection() as db:
            await self._save_garrison_qq_identities(db, platform_id, {owner_id: union_key})

    async def garrison_qq_aliases(self, platform_id: str, union_ids: dict[str, str]) -> dict[str, str]:
        """Remember verified identities and match members without a direct Ark binding."""
        if not union_ids:
            return {}
        prefix = platform_id + ":"
        hashes = {member: hashlib.sha256(identity.encode()).hexdigest() for member, identity in union_ids.items()}
        owners_by_key: dict[str, set[str]] = {}
        async with self.connection() as db:
            direct = await self._available_garrison_owners(db, [prefix + member for member in hashes])
            if direct:
                await self._save_garrison_qq_identities(db, platform_id, {owner: hashes[owner[len(prefix):]] for owner in direct})
            unmatched = {member: key for member, key in hashes.items() if prefix + member not in direct}
            keys = list(dict.fromkeys(unmatched.values()))
            for offset in range(0, len(keys), 400):
                chunk = keys[offset:offset + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows = await (await db.execute(f"""SELECT q.union_key,q.owner_id FROM garrison_qq_identities q
                    WHERE q.platform_id=? AND q.union_key IN ({placeholders}) AND EXISTS (
                        SELECT 1 FROM characters c WHERE c.owner_id=q.owner_id AND c.app_code='arknights' AND c.is_available=1)
                """, (platform_id, *chunk))).fetchall()
                for row in rows:
                    owner = row["owner_id"]
                    if owner.startswith(prefix):
                        owners_by_key.setdefault(row["union_key"], set()).add(owner[len(prefix):])
        return {member: next(iter(owners_by_key[key])) for member, key in unmatched.items()
                if len(owners_by_key.get(key, ())) == 1}

    @staticmethod
    async def _available_garrison_owners(db, candidates: list[str]) -> set[str]:
        bound = set()
        for offset in range(0, len(candidates), 400):
            chunk = candidates[offset:offset + 400]
            placeholders = ",".join("?" for _ in chunk)
            rows = await (await db.execute(f"""SELECT DISTINCT owner_id FROM characters
                WHERE owner_id IN ({placeholders}) AND app_code='arknights' AND is_available=1""", chunk)).fetchall()
            bound.update(row[0] for row in rows)
        return bound

    async def count_garrison_bound_members(self, platform_id: str, members: dict[str, str]) -> int:
        """Count confirmed ranking members with an available Arknights role."""
        async with self.connection() as db:
            return len(await self._available_garrison_owners(db, [f"{platform_id}:{member}" for member in members]))

    async def claim_garrison_refresh(
        self, platform_id: str, group_id: str, members: dict[str, str] | None, *, force: bool = False,
        recorded_only: bool = False,
    ) -> list[str]:
        """Reserve a 24-hour refresh; an administrator may bypass the current window."""
        if not platform_id or not group_id or (members is None and not recorded_only):
            return []
        scope = (platform_id, group_id, GARRISON_SEASON)
        async with self.connection() as db:
            await db.execute("BEGIN IMMEDIATE")
            if recorded_only:
                members = await self.garrison_group_query_members(platform_id, group_id, db=db)
            names = {f"{platform_id}:{sender_id}": nickname for sender_id, nickname in (members or {}).items()}
            bound = await self._available_garrison_owners(db, list(names))
            owners = [owner for owner in names if owner in bound]
            # Only owners selected for this refresh can be fetched by its workers.
            await db.execute("DELETE FROM garrison_group_members WHERE platform_id=? AND group_id=?", (platform_id, group_id))
            await db.executemany("INSERT INTO garrison_group_members VALUES (?,?,?,?)",
                [(platform_id, group_id, owner, names[owner]) for owner in owners])
            now = int(time.time())
            window = await (await db.execute("""SELECT next_refresh_at FROM garrison_refresh_windows
                WHERE platform_id=? AND group_id=? AND season_id=?""", scope)).fetchone()
            if window and now < window[0] and not force:
                return []
            if owners:
                await db.execute("""INSERT INTO garrison_refresh_windows VALUES (?,?,?,?)
                    ON CONFLICT(platform_id,group_id,season_id) DO UPDATE SET next_refresh_at=excluded.next_refresh_at""",
                    (*scope, now + GARRISON_REFRESH_INTERVAL))
            return owners

    async def garrison_refresh_account(
        self, platform_id: str, group_id: str, role: Character,
    ) -> Account | None:
        async with self.connection() as db:
            row = await (await db.execute("""SELECT a.* FROM garrison_group_members member
                JOIN characters c ON c.owner_id=member.owner_id JOIN accounts a ON a.id=c.account_id AND a.owner_id=c.owner_id
                WHERE member.platform_id=? AND member.group_id=? AND member.owner_id=?
                AND c.id=? AND c.account_id=? AND c.uid=? AND c.app_code='arknights' AND c.is_available=1""",
                (platform_id, group_id, role.owner_id, role.id, role.account_id, role.uid))).fetchone()
            return Account(**dict(row)) if row else None

    async def garrison_ranking(
        self, platform_id: str, group_id: str, members: dict[str, str] | None, *,
        limit: int = 10, personal_owner: str | None = None, pin_personal: bool = False,
        metric: GarrisonRankMetric = GarrisonRankMetric.TROPHIES, recorded_only: bool = False,
        strategy_id: str | None = None, bond_id: str | None = None,
    ) -> GarrisonRanking:
        if not platform_id or not group_id:
            raise ValueError("请在群聊中使用卫戍协议排行")
        async with self.connection() as db:
            if recorded_only:
                await db.execute("BEGIN")
                members = await self.garrison_group_query_members(platform_id, group_id, db=db)
            names = {f"{platform_id}:{sender_id}": nickname for sender_id, nickname in (members or {}).items()}
            return await read_garrison_ranking(db, names, limit=limit, personal_owner=personal_owner,
                pin_personal=pin_personal, metric=metric, recorded_only=recorded_only or members is None,
                strategy_id=strategy_id, bond_id=bond_id)

    async def garrison_total_ranking(
        self, owner_id: str, metric: GarrisonRankMetric = GarrisonRankMetric.TROPHIES, *,
        strategy_id: str | None = None, bond_id: str | None = None,
    ) -> GarrisonRanking:
        async with self.connection() as db:
            return await read_garrison_ranking(db, None, personal_owner=owner_id, pin_personal=True, metric=metric,
                strategy_id=strategy_id, bond_id=bond_id)

    async def save_context(self, owner, session, kind, payload, *, message_id="", ttl=300):
        async with self.connection() as db:
            await db.execute("DELETE FROM query_context WHERE expires_at<=?", (time.time(),))
            for key in {"", str(message_id)}:
                await db.execute("INSERT OR REPLACE INTO query_context VALUES (?,?,?,?,?,?)", (owner, session, key, kind, json.dumps(payload, ensure_ascii=False), time.time() + ttl))

    async def get_context(self, owner, session, kind, message_id="") -> dict | None:
        data, _ = await self.get_context_state(owner, session, kind, message_id)
        return data

    async def get_context_state(self, owner, session, kind, message_id="") -> tuple[dict | None, bool]:
        """Return the live payload and whether this exact reference is known to have expired."""
        async with self.connection() as db:
            row = await (await db.execute(
                """SELECT payload, expires_at FROM query_context
                   WHERE owner_id=? AND session_id=? AND kind=? AND message_id=?""",
                (owner, session, kind, str(message_id)),
            )).fetchone()
        if row is None:
            return None, False
        if row["expires_at"] <= time.time():
            return None, True
        return json.loads(row["payload"]), False

    async def shortcuts(self) -> dict[str, list[str]]:
        async with self.connection() as db:
            return {r[0]: json.loads(r[1]) for r in await (await db.execute("SELECT name,argv FROM shortcuts ORDER BY name")).fetchall()}

    async def save_shortcut(self, name: str, argv: list[str] | None) -> None:
        async with self.connection() as db:
            if argv is None:
                await db.execute("DELETE FROM shortcuts WHERE name=?", (name,))
            else:
                await db.execute("INSERT OR REPLACE INTO shortcuts VALUES (?,?)", (name, json.dumps(argv, ensure_ascii=False)))
