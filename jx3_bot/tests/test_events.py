"""Task 05 independent event tests.

All tests use an in-memory SQLite store and fake transport/push callbacks. No
旧宿主, LLBot or network service is imported or contacted.
"""

from __future__ import annotations

import asyncio
import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from jx3_bot import events
from jx3_bot.events import EventFeatureDisabled, EventPermissionDenied, EventManager
from jx3_bot.commands import CommandContext, CommandDispatcher
from jx3_bot.providers.group3 import Group3Queries
from jx3_bot.server import ServerResolver
from jx3_bot.storage import SessionContext, StateStore

ROOT = Path(__file__).resolve().parent / "fixtures"


def fixture(name: str) -> dict:
    return json.loads((ROOT / f"{name}.json").read_text(encoding="utf-8"))


class FakeStream:
    def __init__(self, frames=()):
        self.frames = list(frames)
        self.closed = False
        self.wakeup = asyncio.Event()

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.frames:
            return self.frames.pop(0)
        await self.wakeup.wait()
        raise StopAsyncIteration

    async def close(self):
        self.closed = True
        self.wakeup.set()


class EventManagerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = StateStore(":memory:")
        await self.state.initialize()
        self.addAsyncCleanup(self.state.close)
        self.now = datetime(2026, 12, 26, 5, tzinfo=timezone.utc)
        self.clock = self.enterContext(patch.object(events, "datetime", wraps=datetime))
        self.clock.now.return_value = self.now
        self.pushes: list[tuple[str, str]] = []
        self.rejected: set[str] = set()

        async def push(origin: str, message: str):
            self.pushes.append((origin, message))
            if origin in self.rejected:
                raise RuntimeError("simulated rejection")

        self.manager = EventManager(
            self.state,
            resolver=ServerResolver(),
            enable_events=True,
            enable_push=True,
            enable_818=True,
            enable_earthquake=True,
            push_callback=push,
        )
        self.group_a = SessionContext(
            "qq-main:100", "200", "group", group_id="g-a", is_admin=True,
            unified_msg_origin="qq:g-a",
        )
        self.group_b = SessionContext(
            "qq-main:100", "200", "group", group_id="g-b", is_admin=True,
            unified_msg_origin="qq:g-b",
        )
        self.addAsyncCleanup(self.manager.stop)

    async def test_required_timestamp_and_quake_fields_are_rejected(self):
        await self.manager.subscribe(self.group_a, "开服", "长安城")
        opening = fixture("W-2001")
        opening["detail"]["time"] = None
        result = await self.manager.ingest(opening)
        self.assertFalse(result.accepted)
        self.assertEqual(self.pushes, [])

        await self.manager.subscribe(self.group_a, "地震")
        empty = await self.manager.ingest({"action": 2007, "detail": {}})
        self.assertFalse(empty.accepted)
        self.assertEqual(self.pushes, [])

    async def test_nullable_magnitude_is_kept_when_time_and_location_are_valid(self):
        await self.manager.subscribe(self.group_a, "地震")
        quake = fixture("W-2007")
        quake["detail"]["magnitude"] = None
        result = await self.manager.ingest(quake)
        self.assertTrue(result.accepted)
        self.assertEqual(len(result.deliveries), 1)
        self.assertIn("未知", result.deliveries[0].event.summary)

    async def test_article_url_is_stable_identity_when_title_changes(self):
        await self.manager.subscribe(self.group_a, "818", "长安城")
        article = fixture("W-2004")
        first = await self.manager.ingest(article)
        article["detail"]["title"] += "（更正）"
        second = await self.manager.ingest(article)
        self.assertEqual((len(first), len(second), len(self.pushes)), (1, 0, 1))
        self.assertEqual(len(await self.manager.recent(self.group_a)), 1)

    async def test_undated_version_uses_receive_time_and_expires(self):
        await self.manager.subscribe(self.group_a, "版本")
        result = await self.manager.ingest(fixture("W-2003"))
        self.assertTrue(result.accepted)
        self.assertEqual(len(await self.manager.recent(self.group_a)), 1)
        self.clock.now.return_value = self.now + timedelta(hours=25)
        self.assertEqual(await self.manager.recent(self.group_a), [])

    async def test_opening_replay_after_23_hours_is_duplicate_and_recent(self):
        await self.manager.subscribe(self.group_a, "开服", "长安城")
        opening = fixture("W-2001")
        event_time = datetime.fromtimestamp(opening["detail"]["time"], timezone.utc)
        self.clock.now.return_value = event_time
        first = await self.manager.ingest(opening)
        self.clock.now.return_value = event_time + timedelta(hours=23)
        recent = await self.manager.recent(self.group_a)
        second = await self.manager.ingest(opening)
        self.assertEqual((len(first), len(recent), len(second), len(self.pushes)), (1, 1, 0, 1))

    async def test_server_subscriptions_are_isolated_between_groups(self):
        await self.manager.subscribe(self.group_a, "开服", "华乾")
        await self.manager.subscribe(self.group_b, "开服", "长安城")
        result = await self.manager.ingest(fixture("W-2001"))
        self.assertEqual([item.group_id for item in result], ["g-b"])
        self.assertEqual(len(await self.manager.recent(self.group_a)), 0)
        self.assertEqual(len(await self.manager.recent(self.group_b)), 1)

    async def test_push_rejection_pauses_only_that_subscription(self):
        self.rejected.add("qq:g-a")
        await self.manager.subscribe(self.group_a, "资讯")
        await self.manager.subscribe(self.group_b, "资讯")
        first = await self.manager.ingest(fixture("W-2002"))
        self.assertEqual({item.group_id: item.sent for item in first}, {"g-a": False, "g-b": True})
        second_frame = fixture("W-2002")
        second_frame["detail"]["url"] = "https://example.invalid/news/2"
        second = await self.manager.ingest(second_frame)
        self.assertEqual({item.group_id: item.sent for item in second}, {"g-a": False, "g-b": True})
        self.assertEqual([origin for origin, _ in self.pushes], ["qq:g-a", "qq:g-b", "qq:g-b"])
        self.assertEqual(len(await self.manager.recent(self.group_a)), 2)
        self.assertEqual(len(await self.manager.recent(self.group_b)), 2)

    async def test_unsubscribe_requires_current_group_admin_and_purges_records(self):
        await self.manager.subscribe(self.group_a, "资讯")
        await self.manager.ingest(fixture("W-2002"))
        non_admin = SessionContext("qq-main:100", "201", "group", group_id="g-a")
        with self.assertRaises(EventPermissionDenied):
            await self.manager.unsubscribe(non_admin, "资讯")
        self.assertTrue(await self.manager.unsubscribe(self.group_a, "资讯"))
        self.assertEqual(await self.manager.recent(self.group_a), [])
        self.assertFalse(await self.manager.has_subscriptions())

    async def test_feature_gate_blocks_subscription(self):
        manager = EventManager(self.state, enable_events=True)
        with self.assertRaises(EventFeatureDisabled):
            await manager.subscribe(self.group_a, "818", "长安城")
        await manager.stop()

    async def test_connection_has_one_stream_and_stops_after_last_unsubscribe(self):
        streams: list[FakeStream] = []

        def factory():
            stream = FakeStream()
            streams.append(stream)
            return stream

        manager = EventManager(
            self.state, enable_events=True, transport_factory=factory,
            retention_hours=100000,
        )
        await manager.subscribe(self.group_a, "资讯")
        await asyncio.sleep(0.02)
        await manager.subscribe(self.group_b, "资讯")
        self.assertEqual(manager.connection_count, 1)
        self.assertTrue(manager.connected)
        await manager.unsubscribe(self.group_a, "资讯")
        self.assertTrue(manager.connected)
        await manager.unsubscribe(self.group_b, "资讯")
        self.assertFalse(manager.connected)
        self.assertEqual(len(streams), 1)
        self.assertTrue(streams[0].closed)
        await manager.stop()

    async def test_persistent_subscription_and_event_survive_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            state = StateStore(path)
            await state.initialize()
            manager = EventManager(state, enable_events=True, retention_hours=100000)
            await manager.subscribe(self.group_a, "资讯")
            await manager.ingest(fixture("W-2002"))
            await manager.stop()
            await state.close()

            reopened = StateStore(path)
            await reopened.initialize()
            manager2 = EventManager(reopened, enable_events=True, retention_hours=100000)
            self.assertEqual(len(await manager2.list_for_group(self.group_a)), 1)
            self.assertEqual(len(await manager2.recent(self.group_a, "资讯")), 1)
            await manager2.stop()
            await reopened.close()

    async def test_opening_invalidates_only_normalized_target(self):
        invalidated: list[str] = []
        manager = EventManager(
            self.state, enable_events=True, cache_invalidator=invalidated.append,
        )
        await manager.subscribe(self.group_a, "开服", "华乾")
        result = await manager.ingest(fixture("W-2001"))
        self.assertTrue(result.invalidated_server_cache)
        self.assertEqual(invalidated, ["长安城"])
        await manager.stop()

    async def test_group3_commands_use_event_manager_contract(self):
        class FakeClient:
            def query(self, *_args, **_kwargs):
                return None

        group3 = Group3Queries(FakeClient(), self.state, event_manager=self.manager)
        dispatcher = CommandDispatcher(config={"enable_events": True})
        group3.register(dispatcher)
        context = CommandContext(
            platform="onebot11", session_id="instance:100:group:g-a",
            user_id="200", group_id="g-a", is_group_admin=True,
        )
        self.assertIn("已订阅资讯", await dispatcher.handle("/jx3 订阅 资讯", context))
        await self.manager.ingest(fixture("W-2002"))
        self.assertIn("维护完成", await dispatcher.handle("/jx3 最近事件 资讯", context))
        self.assertIn("已取消订阅", await dispatcher.handle("/jx3 取消订阅 资讯", context))
        self.assertIn("没有保留", await dispatcher.handle("/jx3 最近事件 资讯", context))


if __name__ == "__main__":
    unittest.main()
