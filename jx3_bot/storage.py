"""SQLite 区服偏好，按平台、会话和用户隔离。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class StorageError(RuntimeError):
    """Base error for persistent state operations."""


class PermissionDenied(StorageError):
    """Raised when a group-only operation lacks an administrator context."""


class InvalidServer(StorageError):
    """Raised when a server name cannot be normalized."""


@dataclass(frozen=True, slots=True)
class SessionContext:
    """The stable identity needed to isolate private and group state.

    ``conversation_id`` is the group ID for a group conversation.  For a
    private conversation it defaults to ``user_id``.  Display names are never
    used as keys.
    """

    platform_id: str
    user_id: str
    conversation_type: str = "private"
    conversation_id: str | None = None
    group_id: str | None = None
    is_admin: bool = False
    unified_msg_origin: str | None = None

    def __post_init__(self) -> None:
        kind = self.conversation_type.lower().strip()
        if kind not in {"private", "group"}:
            raise ValueError("conversation_type must be 'private' or 'group'")
        object.__setattr__(self, "conversation_type", kind)
        if kind == "group":
            group = self.group_id or self.conversation_id
            if not group:
                raise ValueError("group conversations require group_id")
            object.__setattr__(self, "group_id", str(group))
            object.__setattr__(self, "conversation_id", str(group))
        else:
            object.__setattr__(self, "conversation_id", str(self.conversation_id or self.user_id))

    @property
    def personal_scope_id(self) -> str:
        return self.conversation_id or self.user_id


@dataclass(frozen=True, slots=True)
class Subscription:
    platform_id: str
    group_id: str
    action: str
    target: str
    msg_origin: str | None
    enabled: bool
    push_enabled: bool
    push_error: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class StoredEvent:
    platform_id: str
    group_id: str
    action: str
    target: str
    event_id: str
    occurred_at: str
    summary: str
    payload: Mapping[str, Any]
    delivered: bool
    push_error: str | None


class StateStore:
    """One SQLite connection per instance. Initialize and close on the same event loop."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._db: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with self._lock:
            if self._db is not None:
                return
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS personal_preferences (
                    platform_id TEXT NOT NULL,
                    conversation_type TEXT NOT NULL,
                    conversation_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    server TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (platform_id, conversation_type, conversation_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS group_preferences (
                    platform_id TEXT NOT NULL,
                    group_id TEXT NOT NULL,
                    server TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (platform_id, group_id)
                );
                CREATE TABLE IF NOT EXISTS subscriptions (
                    platform_id TEXT NOT NULL,
                    group_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    msg_origin TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    push_enabled INTEGER NOT NULL DEFAULT 1,
                    push_error TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (platform_id, group_id, action, target)
                );
                CREATE TABLE IF NOT EXISTS event_records (
                    platform_id TEXT NOT NULL,
                    group_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    event_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0,
                    push_error TEXT,
                    PRIMARY KEY (platform_id, group_id, action, target, event_id)
                );
                CREATE INDEX IF NOT EXISTS event_records_time
                    ON event_records (platform_id, group_id, occurred_at);
                """
            )
            self._db.commit()

    async def open(self) -> None:
        """Compatibility alias for callers that model the DB as a session."""
        await self.initialize()

    async def close(self) -> None:
        async with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    async def __aenter__(self) -> "StateStore":
        await self.initialize()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    def _connection(self) -> sqlite3.Connection:
        if self._db is None:
            raise StorageError("state store is not initialized")
        return self._db

    async def set_personal_server(self, context: SessionContext, server: str) -> None:
        async with self._lock:
            db = self._connection()
            db.execute(
                """INSERT INTO personal_preferences
                (platform_id, conversation_type, conversation_id, user_id, server, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform_id, conversation_type, conversation_id, user_id)
                DO UPDATE SET server=excluded.server, updated_at=excluded.updated_at""",
                (context.platform_id, context.conversation_type, context.personal_scope_id,
                 context.user_id, server, utc_now()),
            )
            db.commit()

    async def get_personal_server(self, context: SessionContext) -> str | None:
        async with self._lock:
            row = self._connection().execute(
                """SELECT server FROM personal_preferences
                WHERE platform_id=? AND conversation_type=? AND conversation_id=? AND user_id=?""",
                (context.platform_id, context.conversation_type, context.personal_scope_id, context.user_id),
            ).fetchone()
            return str(row[0]) if row else None

    async def clear_personal_server(self, context: SessionContext) -> bool:
        async with self._lock:
            cur = self._connection().execute(
                """DELETE FROM personal_preferences
                WHERE platform_id=? AND conversation_type=? AND conversation_id=? AND user_id=?""",
                (context.platform_id, context.conversation_type, context.personal_scope_id, context.user_id),
            )
            self._connection().commit()
            return cur.rowcount > 0

    async def set_group_server(self, context: SessionContext, server: str) -> None:
        if context.conversation_type != "group" or not context.group_id:
            raise PermissionDenied("群默认区服只能在群会话中设置")
        if not context.is_admin:
            raise PermissionDenied("只有当前群授权管理者可以设置群服")
        async with self._lock:
            db = self._connection()
            db.execute(
                """INSERT INTO group_preferences (platform_id, group_id, server, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(platform_id, group_id)
                DO UPDATE SET server=excluded.server, updated_at=excluded.updated_at""",
                (context.platform_id, context.group_id, server, utc_now()),
            )
            db.commit()

    async def get_group_server(self, context: SessionContext) -> str | None:
        if context.conversation_type != "group" or not context.group_id:
            return None
        async with self._lock:
            row = self._connection().execute(
                "SELECT server FROM group_preferences WHERE platform_id=? AND group_id=?",
                (context.platform_id, context.group_id),
            ).fetchone()
            return str(row[0]) if row else None

    async def clear_group_server(self, context: SessionContext) -> bool:
        if context.conversation_type != "group" or not context.group_id:
            raise PermissionDenied("群默认区服只能在群会话中清除")
        if not context.is_admin:
            raise PermissionDenied("只有当前群授权管理者可以清除群服")
        async with self._lock:
            cur = self._connection().execute(
                "DELETE FROM group_preferences WHERE platform_id=? AND group_id=?",
                (context.platform_id, context.group_id),
            )
            self._connection().commit()
            return cur.rowcount > 0


    async def upsert_subscription(
        self,
        platform_id: str,
        group_id: str,
        action: str,
        target: str = "",
        msg_origin: str | None = None,
    ) -> Subscription:
        async with self._lock:
            db = self._connection()
            now = utc_now()
            db.execute(
                """INSERT INTO subscriptions
                (platform_id, group_id, action, target, msg_origin, enabled, push_enabled, push_error, created_at)
                VALUES (?, ?, ?, ?, ?, 1, 1, NULL, ?)
                ON CONFLICT(platform_id, group_id, action, target)
                DO UPDATE SET msg_origin=excluded.msg_origin, enabled=1, push_enabled=1,
                              push_error=NULL, created_at=excluded.created_at""",
                (str(platform_id), str(group_id), action, target, msg_origin, now),
            )
            db.commit()
            return await self._get_subscription_locked(str(platform_id), str(group_id), action, target)

    async def _get_subscription_locked(
        self, platform_id: str, group_id: str, action: str, target: str
    ) -> Subscription:
        row = self._connection().execute(
            """SELECT * FROM subscriptions
            WHERE platform_id=? AND group_id=? AND action=? AND target=?""",
            (platform_id, group_id, action, target),
        ).fetchone()
        if row is None:
            raise StorageError("subscription was not saved")
        return self._subscription_from_row(row)

    @staticmethod
    def _subscription_from_row(row: sqlite3.Row) -> Subscription:
        return Subscription(
            platform_id=str(row["platform_id"]), group_id=str(row["group_id"]), action=str(row["action"]),
            target=str(row["target"]), msg_origin=row["msg_origin"], enabled=bool(row["enabled"]),
            push_enabled=bool(row["push_enabled"]), push_error=row["push_error"],
            created_at=str(row["created_at"]),
        )

    async def list_subscriptions(self, platform_id: str, group_id: str) -> list[Subscription]:
        async with self._lock:
            rows = self._connection().execute(
                """SELECT * FROM subscriptions
                WHERE platform_id=? AND group_id=? AND enabled=1 ORDER BY action, target""",
                (str(platform_id), str(group_id)),
            ).fetchall()
            return [self._subscription_from_row(row) for row in rows]

    async def all_subscriptions(self) -> list[Subscription]:
        async with self._lock:
            rows = self._connection().execute(
                "SELECT * FROM subscriptions WHERE enabled=1 ORDER BY platform_id, group_id, action, target"
            ).fetchall()
            return [self._subscription_from_row(row) for row in rows]

    async def remove_subscription(self, platform_id: str, group_id: str, action: str, target: str = "") -> bool:
        async with self._lock:
            db = self._connection()
            cur = db.execute(
                "DELETE FROM subscriptions WHERE platform_id=? AND group_id=? AND action=? AND target=?",
                (str(platform_id), str(group_id), action, target),
            )
            db.execute(
                "DELETE FROM event_records WHERE platform_id=? AND group_id=? AND action=? AND target=?",
                (str(platform_id), str(group_id), action, target),
            )
            db.commit()
            return cur.rowcount > 0

    async def disable_push(self, platform_id: str, group_id: str, action: str, target: str, error: str) -> None:
        async with self._lock:
            self._connection().execute(
                """UPDATE subscriptions SET push_enabled=0, push_error=?
                WHERE platform_id=? AND group_id=? AND action=? AND target=?""",
                (error[:300], str(platform_id), str(group_id), action, target),
            )
            self._connection().commit()

    async def insert_event(self, event: StoredEvent) -> bool:
        async with self._lock:
            db = self._connection()
            cur = db.execute(
                """INSERT OR IGNORE INTO event_records
                (platform_id, group_id, action, target, event_id, occurred_at, summary,
                 payload_json, delivered, push_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (event.platform_id, event.group_id, event.action, event.target, event.event_id,
                 event.occurred_at, event.summary, json.dumps(dict(event.payload), ensure_ascii=False),
                 int(event.delivered), event.push_error),
            )
            db.commit()
            return cur.rowcount > 0

    async def mark_event_delivery(
        self, platform_id: str, group_id: str, action: str, target: str, event_id: str,
        delivered: bool, push_error: str | None = None,
    ) -> None:
        async with self._lock:
            self._connection().execute(
                """UPDATE event_records SET delivered=?, push_error=?
                WHERE platform_id=? AND group_id=? AND action=? AND target=? AND event_id=?""",
                (int(delivered), push_error, str(platform_id), str(group_id), action, target, event_id),
            )
            self._connection().commit()

    async def list_recent_events(
        self, platform_id: str, group_id: str, action: str | None = None, since: str | None = None,
    ) -> list[StoredEvent]:
        async with self._lock:
            query = """SELECT * FROM event_records WHERE platform_id=? AND group_id=?"""
            params: list[Any] = [str(platform_id), str(group_id)]
            if action:
                query += " AND action=?"
                params.append(action)
            if since:
                query += " AND occurred_at>=?"
                params.append(since)
            query += " ORDER BY occurred_at DESC"
            rows = self._connection().execute(query, params).fetchall()
            return [
                StoredEvent(
                    platform_id=str(row["platform_id"]), group_id=str(row["group_id"]),
                    action=str(row["action"]), target=str(row["target"]), event_id=str(row["event_id"]),
                    occurred_at=str(row["occurred_at"]), summary=str(row["summary"]),
                    payload=json.loads(row["payload_json"]), delivered=bool(row["delivered"]),
                    push_error=row["push_error"],
                )
                for row in rows
            ]

    async def prune_events(self, before: str) -> int:
        async with self._lock:
            cur = self._connection().execute("DELETE FROM event_records WHERE occurred_at<?", (before,))
            self._connection().commit()
            return cur.rowcount


@dataclass(frozen=True, slots=True)
class ServerSelection:
    value: str | None
    source: str | None
    invalid_input: str | None = None

    @property
    def ok(self) -> bool:
        return self.value is not None and self.invalid_input is None


class PreferenceStore:
    """Server preference facade with the documented precedence rules."""

    def __init__(self, state: StateStore, resolver: Any, default_server: str | None = None) -> None:
        self.state = state
        self.resolver = resolver
        self.default_server = default_server

    def normalize(self, value: str) -> str:
        normalized = self.resolver.normalize(value)
        if normalized is None:
            raise InvalidServer(f"无法识别区服：{value}")
        return normalized

    async def set_personal(self, context: SessionContext, value: str) -> str:
        server = self.normalize(value)
        await self.state.set_personal_server(context, server)
        return server

    async def clear_personal(self, context: SessionContext) -> bool:
        return await self.state.clear_personal_server(context)

    async def set_group(self, context: SessionContext, value: str) -> str:
        server = self.normalize(value)
        await self.state.set_group_server(context, server)
        return server

    async def clear_group(self, context: SessionContext) -> bool:
        return await self.state.clear_group_server(context)

    async def resolve(self, context: SessionContext, explicit: str | None = None) -> ServerSelection:
        if explicit is not None and explicit.strip():
            normalized = self.resolver.normalize(explicit)
            if normalized is None:
                return ServerSelection(None, None, explicit.strip())
            return ServerSelection(normalized, "explicit")
        personal = await self.state.get_personal_server(context)
        if personal:
            return ServerSelection(personal, "personal")
        group = await self.state.get_group_server(context)
        if group:
            return ServerSelection(group, "group")
        if self.default_server:
            normalized = self.resolver.normalize(self.default_server)
            if normalized:
                return ServerSelection(normalized, "default")
        return ServerSelection(None, None)
