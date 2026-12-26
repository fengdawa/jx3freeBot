"""离线备份、恢复和从旧部署选择性导入区服。仅在停写后使用。"""

import argparse
import asyncio
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import tomllib
from typing import Iterator

from .config import Config, account_id, load_config
from .persistence import StateBusy, exclusive_state, platform_id
from .server import ServerResolver
from .storage import SessionContext, StateStore


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_database(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("integrity_check")


@contextmanager
def snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    # immutable=1 会漏读未检查点的 WAL。mode=ro 同时防止路径填错时创建空库。
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as source:
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("BEGIN")
        check_database(source)
        tables = {r[0] for r in source.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not {"personal_preferences", "group_preferences"} <= tables:
            raise ValueError("schema")
        yield source


@contextmanager
def fresh_database(output: Path) -> Iterator[Path]:
    """在同一文件系统的临时目录构建，验证后一次发布，禁止覆盖原库或遗留日志。"""
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(os.path.lexists(str(output) + suffix) for suffix in ("", "-wal", "-shm", "-journal")):
        raise FileExistsError("destination")
    with TemporaryDirectory(dir=output.parent) as stage:
        path = Path(stage) / "state.db"
        yield path
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise ValueError("journal_mode")
            check_database(db)
        path.chmod(0o600)
        os.link(path, output)  # 同目录，无覆盖的原子发布


def backup(source: Path, output: Path) -> dict:
    """SQLite 一致性副本，不单独复制主文件。"""
    with snapshot(source) as old, fresh_database(output) as stage:
        with closing(sqlite3.connect(stage)) as dest:
            old.backup(dest)
    return {"sha256": checksum(output), "integrity_check": "ok"}


def restore(source: Path, expected_sha256: str, directory: Path) -> dict:
    """完整恢复只供同版本回退。拒绝覆盖当前库，恢复到独立的空目录。"""
    with exclusive_state(directory) as dest:
        if checksum(source) != expected_sha256.lower() or any(
            os.path.lexists(str(source) + suffix) for suffix in ("-wal", "-shm", "-journal")
        ):
            raise ValueError("snapshot")
        return backup(source, dest)


def _id_map(data: dict, key: str) -> dict[str, str]:
    pairs = data.get(key, {})
    if not isinstance(pairs, dict) or any(
        not k.strip() or k != k.strip() or not isinstance(v, str) or not account_id(v)
        for k, v in pairs.items()
    ) or len(set(pairs.values())) != len(pairs):
        raise ValueError(key)
    return pairs


@dataclass(frozen=True, repr=False)
class IdentityMap:
    source_platform: str
    users: dict[str, str]
    groups: dict[str, str]

    @classmethod
    def read(cls, path: Path | None, config: Config) -> "IdentityMap":
        if path is None:
            return cls("", {}, {})
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        if data.keys() - {"source_platform", "source_self_id", "target_instance", "users", "groups"}:
            raise ValueError("mapping")
        origin = data.get("source_platform")
        if (not isinstance(origin, str) or not origin.strip() or origin != origin.strip()
                or data.get("source_self_id") != config.onebot.expected_self_id
                or data.get("target_instance") != config.onebot.instance):
            raise ValueError("account")
        return cls(origin, _id_map(data, "users"), _id_map(data, "groups"))


def _stats(count: int, reasons: Counter) -> dict:
    skipped = reasons.total()
    return {"source": count, "imported": count - skipped, "skipped": skipped, "reasons": dict(reasons)}


async def _copy_preferences(old: sqlite3.Connection, state: StateStore, config: Config,
                            mapping: IdentityMap) -> dict:
    target = platform_id(config.onebot.instance, config.onebot.expected_self_id)
    resolver = ServerResolver()
    report = {}
    for table, sql in (
        ("group_preferences", "SELECT platform_id, 'group', group_id, NULL, server FROM group_preferences"),
        ("personal_preferences",
         "SELECT platform_id, conversation_type, conversation_id, user_id, server FROM personal_preferences"),
    ):
        count = 0
        skipped = Counter()
        for origin, kind, scope, user, raw in old.execute(sql):
            count += 1
            personal = table == "personal_preferences"
            uid = mapping.users.get(user)
            group = mapping.groups.get(scope) if kind == "group" else None
            server = resolver.normalize(raw) if isinstance(raw, str) else None
            if not mapping.source_platform or origin != mapping.source_platform:
                skipped["unmapped_platform"] += 1
            elif kind not in ("group", "private") or (kind == "private" and scope != user):
                skipped["invalid_session"] += 1
            elif kind == "group" and group is None:
                skipped["unmapped_group"] += 1
            elif kind == "group" and group not in config.access.allowed_group_ids:
                skipped["group_not_allowed"] += 1
            elif personal and (uid is None or uid == config.onebot.expected_self_id):
                skipped["unmapped_user"] += 1
            elif kind == "private" and not (
                config.access.private_enabled and uid in config.access.allowed_private_ids
            ):
                skipped["private_not_allowed"] += 1
            elif not server:
                skipped["unknown_server"] += 1
            elif personal:
                await state.set_personal_server(SessionContext(target, uid, kind, group_id=group), server)
            else:
                # 此权限仅用于已核对的离线导入，不授予消息发送者。
                admin = SessionContext(target, config.onebot.expected_self_id, "group",
                                       group_id=group, is_admin=True)
                await state.set_group_server(admin, server)
        report[table] = _stats(count, skipped)
    for table, reason in (("subscriptions", "requires_confirmation"), ("event_records", "excluded")):
        exists = old.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone()
        count = old.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] if exists else 0
        report[table] = _stats(count, Counter({reason: count}) if count else Counter())
    return report


async def migrate(source: Path, directory: Path, config: Config, mapping_path: Path | None = None) -> dict:
    mapping = IdentityMap.read(mapping_path, config)
    with exclusive_state(directory) as output, snapshot(source) as old, fresh_database(output) as stage:
        async with StateStore(stage) as state:
            report = await _copy_preferences(old, state, config, mapping)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backup", "restore", "migrate"):
        sub = commands.add_parser(name)
        sub.add_argument("--source", required=True, type=Path)
        if name == "backup":
            sub.add_argument("--output", required=True, type=Path)
        else:
            sub.add_argument("--data-dir", required=True, type=Path)
        if name == "restore":
            sub.add_argument("--sha256", required=True)
        elif name == "migrate":
            sub.add_argument("--config", required=True, type=Path)
            sub.add_argument("--mapping", type=Path, help="没有可靠映射时省略，全部跳过")
    args = parser.parse_args()
    try:
        if args.command == "backup":
            result = backup(args.source, args.output)
        elif args.command == "restore":
            result = restore(args.source, args.sha256, args.data_dir)
        else:
            result = asyncio.run(migrate(args.source, args.data_dir, load_config(args.config), args.mapping))
    except (ValueError, OSError, StateBusy, sqlite3.Error) as exc:
        # 异常正文可能包含真实路径、用户标识或映射内容。
        print(f"{args.command} 失败 ({type(exc).__name__})，请检查源库、校验值、映射、配置及空目标目录",
              file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
