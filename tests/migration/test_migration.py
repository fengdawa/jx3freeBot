"""任务 04 独立单元测试。只依赖标准库和独立版，不导入旧插件。"""

from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jx3_bot.config import parse_config
from jx3_bot.migration import backup, checksum, migrate, restore
from jx3_bot.persistence import StateBusy, exclusive_state, platform_id
from jx3_bot.server import ServerResolver
from jx3_bot.storage import PermissionDenied, PreferenceStore, SessionContext, StateStore

MAPPING = """
source_platform = "old-platform"
source_self_id = "7751"
target_instance = "trial"
[groups]
oa = "7741"
ob = "7742"
other = "7743"
[users]
ua = "7731"
ub = "7732"
uc = "7733"
"""


def settings():
    return parse_config({
        "onebot": {"url": "ws://127.0.0.1:3001/", "instance": "trial",
                   "expected_self_id": "7751", "token_env": "TEST_TOKEN"},
        "access": {"admin_ids": ["7732"], "allowed_private_ids": ["7731", "7732"],
                   "allowed_group_ids": ["7741", "7742"]},
        "jx3": {"default_server": "长安"},
    }, {"TEST_TOKEN": secrets.token_hex(16)})


def old_db(path: Path):
    # 固定旧表结构，不随独立版的模式变化。旧投递串、游标、缓存是不可导入的哨兵。
    with closing(sqlite3.connect(path)) as old:
        old.executescript("""
            CREATE TABLE personal_preferences (platform_id TEXT, conversation_type TEXT,
              conversation_id TEXT, user_id TEXT, server TEXT, updated_at TEXT DEFAULT '',
              PRIMARY KEY(platform_id,conversation_type,conversation_id,user_id));
            CREATE TABLE group_preferences (platform_id TEXT, group_id TEXT, server TEXT,
              updated_at TEXT DEFAULT '', PRIMARY KEY(platform_id,group_id));
            CREATE TABLE subscriptions (msg_origin TEXT, enabled INTEGER, push_enabled INTEGER);
            INSERT INTO subscriptions VALUES ('old:group:do-not-copy',1,1);
            CREATE TABLE event_records (event_id TEXT, delivered INTEGER);
            INSERT INTO event_records VALUES ('old-receipt',1);
            CREATE TABLE cache (value TEXT);
            INSERT INTO cache VALUES ('old-cache');
            CREATE TABLE cursors (value TEXT);
            INSERT INTO cursors VALUES ('old-cursor');
        """)
        old.executemany("INSERT INTO group_preferences(platform_id, group_id, server) VALUES (?,?,?)", [
            ("old-platform", "oa", "华乾"), ("old-platform", "ob", "唯我"),
            ("old-platform", "other", "长安"), ("old-platform", "7741", "双梦"),
            ("other-platform", "oa", "蝶恋花"),
        ])
        old.executemany("INSERT INTO personal_preferences VALUES (?,?,?,?,?, '')", [
            ("old-platform", "group", "oa", "ua", "双梦"),
            ("old-platform", "group", "ob", "ua", "剑胆"),
            ("old-platform", "private", "ua", "ua", "幽月轮"),
            ("old-platform", "group", "oa", "ub", "不存在的区服"),
            ("old-platform", "private", "uc", "uc", "长安"),
            ("old-platform", "private", "legacy:private:ua", "ua", "长安"),
            ("old-platform", "group", "ob", "7731", "长安"),
            ("other-platform", "group", "oa", "ua", "长安"),
        ])
        old.commit()


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root / "old #1.db"
        old_db(self.old)
        self.new = self.root / "standalone"
        self.path = self.new / "state.db"
        self.mapping = self.root / "mapping.toml"
        self.mapping.write_text(MAPPING, encoding="utf-8")
        self.config = settings()

    async def test_counts_isolation_and_no_legacy_routes(self):
        before = checksum(self.old)
        report = await migrate(self.old, self.new, self.config, self.mapping)
        self.assertEqual(before, checksum(self.old))
        self.assertEqual(report["personal_preferences"], {
            "source": 8, "imported": 3, "skipped": 5,
            "reasons": {"unmapped_user": 1, "unknown_server": 1, "unmapped_platform": 1,
                        "invalid_session": 1, "private_not_allowed": 1},
        })
        self.assertEqual(report["group_preferences"], {
            "source": 5, "imported": 2, "skipped": 3,
            "reasons": {"unmapped_group": 1, "unmapped_platform": 1, "group_not_allowed": 1},
        })
        self.assertEqual(report["subscriptions"]["reasons"], {"requires_confirmation": 1})
        self.assertEqual(report["event_records"]["reasons"], {"excluded": 1})
        for secret in ("old-platform", "7731", "oa:", "7741", "7751", "trial"):
            self.assertNotIn(secret, json.dumps(report))
        async with StateStore(self.path) as state:
            a = SessionContext("trial:7751", "7731", "group", group_id="7741")
            b = SessionContext("trial:7751", "7731", "group", group_id="7742")
            private = SessionContext("trial:7751", "7731")
            self.assertEqual(await state.get_personal_server(a), "双梦镇")
            self.assertEqual(await state.get_personal_server(b), "剑胆琴心")
            self.assertEqual(await state.get_personal_server(private), "幽月轮")
            self.assertEqual(await state.get_group_server(a), "乾坤一掷")
            self.assertEqual(await state.get_group_server(b), "唯我独尊")
        with closing(sqlite3.connect(self.path)) as db:
            names = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            self.assertTrue(names.isdisjoint({"cache", "cursors"}))
            for table in {"subscriptions", "event_records"} & names:
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (0,))
            self.assertNotIn("do-not-copy", "\n".join(db.iterdump()))

    async def test_no_mapping_even_numeric_ids_never_guessed(self):
        report = await migrate(self.old, self.new, self.config)
        self.assertTrue(all(v["imported"] == 0 for v in report.values()))
        self.assertEqual(report["personal_preferences"]["reasons"], {"unmapped_platform": 8})

    async def test_invalid_or_ambiguous_map_is_rejected_before_creation(self):
        for invalid in (MAPPING.replace("7751", "7752"), MAPPING.replace("trial", "batch"),
                        MAPPING.replace("7732", "7731"), MAPPING.replace("7741", "07741"),
                        MAPPING.replace("7742", "7741"), MAPPING.replace("7731", "legacy:group")):
            self.mapping.write_text(invalid, encoding="utf-8")
            with self.assertRaises(ValueError):
                await migrate(self.old, self.new, self.config, self.mapping)
            self.assertFalse(self.path.exists())

    async def test_interrupt_does_not_publish_half_migrated_database(self):
        with patch.object(StateStore, "set_personal_server", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                await migrate(self.old, self.new, self.config, self.mapping)
        self.assertFalse(self.path.exists())
        await migrate(self.old, self.new, self.config, self.mapping)

    async def test_exclusive_and_no_overwrite(self):
        with exclusive_state(self.new):
            with self.assertRaises(StateBusy):
                await migrate(self.old, self.new, self.config, self.mapping)
        await migrate(self.old, self.new, self.config, self.mapping)
        before = checksum(self.path)
        with self.assertRaises(FileExistsError):
            await migrate(self.old, self.new, self.config, self.mapping)
        with self.assertRaises(FileExistsError):
            backup(self.old, self.path)
        self.assertEqual(checksum(self.path), before)

    async def test_wal_snapshot_recovery_and_incremental_changes(self):
        copy = self.root / "backup.db"
        with closing(sqlite3.connect(self.old)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("UPDATE group_preferences SET server='破阵子' WHERE group_id='oa'")
            db.commit()
            self.assertGreater(Path(str(self.old) + "-wal").stat().st_size, 0)
            stats = backup(self.old, copy)
            db.execute("DELETE FROM group_preferences")
            db.commit()
        self.assertEqual(stats["integrity_check"], "ok")
        self.assertEqual(stats["sha256"], checksum(copy))
        with self.assertRaises(ValueError):
            restore(copy, "0" * 64, self.new)
        self.assertFalse(self.path.exists())
        restore(copy, stats["sha256"], self.new)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM group_preferences").fetchone(), (5,))
            self.assertEqual(db.execute("SELECT server FROM group_preferences WHERE group_id='oa' "
                                         "AND platform_id='old-platform'").fetchone(), ("破阵子",))
        with self.assertRaises(FileExistsError):
            restore(copy, stats["sha256"], self.new)

    def test_missing_corrupt_unknown_and_stale_wal_refused(self):
        src = self.root / "unknown.db"
        with self.assertRaises(FileNotFoundError):
            backup(src, self.path)
        self.assertFalse(src.exists())
        src.write_bytes(b"not a database")
        with self.assertRaises(sqlite3.DatabaseError):
            backup(src, self.path)
        src.write_bytes(b"")
        with self.assertRaises(ValueError):
            backup(src, self.path)
        self.new.mkdir(exist_ok=True)
        (self.new / "state.db-wal").touch()
        with self.assertRaises(FileExistsError):
            backup(self.old, self.path)
        self.assertFalse(self.path.exists())

    async def test_empty_database_q06_hierarchy_reopen_and_no_unauthorized_writes(self):
        app = platform_id("trial", "7751")
        a = SessionContext(app, "7731", "group", group_id="7741", is_admin=True)
        b = SessionContext(app, "7731", "group", group_id="7742", is_admin=True)
        m = SessionContext(app, "7732", "group", group_id="7741")
        dm = SessionContext(app, "7731", is_admin=True)
        with exclusive_state(self.new) as path:
            async with StateStore(path) as state:
                pref = PreferenceStore(state, ServerResolver(), "长安")
                self.assertEqual((await pref.resolve(a)).source, "default")
                await pref.set_group(a, "华乾")
                await pref.set_group(b, "剑胆")
                await pref.set_personal(a, "双梦")
                await pref.set_personal(b, "唯我")
                await pref.set_personal(dm, "幽月轮")
                for denied in (m, dm):
                    with self.assertRaises(PermissionDenied):
                        await pref.set_group(denied, "破阵子")
                    with self.assertRaises(PermissionDenied):
                        await pref.clear_group(denied)
        with exclusive_state(self.new) as path:
            async with StateStore(path) as state:
                pref = PreferenceStore(state, ServerResolver(), "长安")
                self.assertEqual((await pref.resolve(a, "蝶恋花")).value, "蝶恋花")
                self.assertFalse((await pref.resolve(a, "无此区服")).ok)
                self.assertEqual((await pref.resolve(a)).value, "双梦镇")
                self.assertEqual((await pref.resolve(b)).value, "唯我独尊")
                self.assertEqual((await pref.resolve(m)).value, "乾坤一掷")
                self.assertEqual((await pref.resolve(dm)).value, "幽月轮")
                for other in (platform_id("trial", "7752"), platform_id("other", "7751")):
                    ctx = SessionContext(other, "7731", "group", group_id="7741")
                    self.assertEqual((await pref.resolve(ctx)).source, "default")
                await pref.clear_personal(a)
                self.assertEqual((await pref.resolve(a)).source, "group")
                await pref.clear_group(a)
                self.assertEqual((await pref.resolve(a)).value, "长安城")
                self.assertEqual(await state.get_group_server(b), "剑胆琴心")
                self.assertEqual((await pref.resolve(dm)).value, "幽月轮")
