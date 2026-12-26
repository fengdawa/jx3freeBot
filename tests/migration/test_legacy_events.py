"""任务 02 旧用例对照补测。只回放独立版样本，不连接事件源或发送 QQ 消息。"""

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from jx3_bot import events
from jx3_bot.diagnostics import Diagnostics, trace
from jx3_bot.providers.client import RequestClient
from jx3_bot.providers.group3 import Group3Queries
from jx3_bot.storage import SessionContext, StateStore


def frame(name):
    path = Path(__file__).resolve().parents[2] / "jx3_bot/tests/fixtures" / f"W-{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


class LegacyEventTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = await self.enterAsyncContext(StateStore())
        self.clock = self.enterContext(patch.object(events, "datetime", wraps=datetime))
        self.clock.now.return_value = datetime(2026, 12, 26, 5, tzinfo=timezone.utc)
        self.group = SessionContext("test:1", "2", "group", group_id="3", is_admin=True,
                                    unified_msg_origin="private-target")
        self.push = AsyncMock()
        self.manager = events.EventManager(self.store, enable_events=True, enable_push=True,
                                           enable_818=True, enable_earthquake=True,
                                           push_callback=self.push)
        self.addAsyncCleanup(self.manager.stop)

    async def test_each_action_twice_and_version_identity(self):
        for action in ("2001", "2002", "2003", "2004", "2007"):
            with self.subTest(action=action):
                sample = frame(action)
                detail = sample["detail"]
                if "time" in detail:
                    self.clock.now.return_value = datetime.fromtimestamp(detail["time"], timezone.utc)
                target = "长安城" if action in ("2001", "2004") else ""
                await self.manager.subscribe(self.group, action, target)
                self.push.reset_mock()
                self.assertEqual(len(await self.manager.ingest(sample)), 1)
                self.assertEqual(len(await self.manager.ingest(sample)), 0)
                if action == "2003":
                    detail.update(now_version="v0.1", package_num=99)
                    self.assertEqual(len(await self.manager.ingest(sample)), 0)
                self.push.assert_awaited_once()
                self.assertEqual(len(await self.manager.recent(self.group, action)), 1)
                if action == "2004":
                    summary = self.push.await_args.args[1]
                    self.assertIn("来源", summary)
                    self.assertNotIn(detail["url"], summary)

    async def test_invalid_frames_aliases_and_subscription_targets(self):
        for action, target in (("资讯", "长安城"), ("开服", "不存在"), ("未知", "")):
            with self.assertRaises(events.EventValidationError):
                await self.manager.subscribe(self.group, action, target)
        for invalid in ({"action": 9999, "detail": {}}, {"action": 2002, "detail": {"title": "无地址"}},
                        {"action": 2001, "detail": {"server": "长安城", "status": 1}}):
            self.assertFalse((await self.manager.ingest(invalid)).accepted)
        await self.manager.subscribe(self.group, "开服", "华乾")
        sample = frame("2001")
        sample["detail"]["server"] = "乾坤一掷"
        result = await self.manager.ingest(sample)
        self.assertEqual([d.target for d in result], ["乾坤一掷"])
        news = frame("2002")
        news["action"] = "资讯"
        news["detail"]["title"] = "<b>@维护</b>"
        normalized = events.normalize_event(json.dumps(news))
        self.assertEqual(normalized.action, "2002")
        self.assertIn("＠维护", normalized.summary)
        self.assertIn(news["detail"]["url"], events.render_event(normalized))

    async def test_switches_and_unmatched_targets_block_existing_subscriptions(self):
        await self.manager.subscribe(self.group, "818", "长安城")
        await self.manager.subscribe(self.group, "地震")
        for server in ("-", "乾坤一掷"):
            article = frame("2004")
            article["detail"]["server"] = server
            self.assertEqual(len(await self.manager.ingest(article)), 0)
        self.manager.enable_818 = self.manager.enable_earthquake = False
        for action in ("2004", "2007"):
            self.assertFalse((await self.manager.ingest(frame(action))).accepted)
        self.manager.enable_events = False
        self.assertFalse((await self.manager.ingest(frame("2001"))).invalidated_server_cache)
        self.assertEqual(await self.store.list_recent_events("test:1", "3"), [])
        self.push.assert_not_awaited()

    async def test_open_and_close_invalidate_only_target_status_and_load(self):
        def respond(request):
            server = request.url.params["server"]
            detail = ([{"server": server, "status": 1}] if request.extensions["jx3_id"] == "01-04"
                      else {"server": server, "load": "拥挤"})
            return httpx.Response(200, json={"status": 200, "detail": detail})

        async with RequestClient(transport=httpx.MockTransport(respond)) as client:
            queries = Group3Queries(client, self.store, event_manager=self.manager)
            await queries.initialize()
            self.addAsyncCleanup(queries.close)
            await self.manager.subscribe(self.group, "开服", "长安城")
            for server in ("长安城", "乾坤一掷"):
                for route in ("01-04", "01-05"):
                    self.assertTrue((await client.request(route, server=server)).ok)
                    self.assertTrue((await client.request(route, server=server)).cached)
            for name in ("2001", "2001-offline"):
                self.assertTrue((await self.manager.ingest(frame(name))).invalidated_server_cache)
                for route in ("01-04", "01-05"):
                    self.assertTrue((await client.request(route, server="乾坤一掷")).cached)
                    refreshed = await client.request(route, server="长安城")
                    self.assertTrue(refreshed.ok and not refreshed.cached)
        self.push.assert_awaited_once()

    async def test_retry_rejection_and_duplicate_logs_are_redacted(self):
        failed = asyncio.Event()

        async def connect():
            failed.set()
            raise ConnectionError("private-error")

        host = Mock()
        self.manager.transport_factory = connect
        self.push.side_effect = RuntimeError("private-error")
        sample = frame("2002")
        sample["detail"]["title"] = "private-content"
        with trace(Diagnostics(host)):
            await self.manager.subscribe(self.group, "资讯")
            try:
                await asyncio.wait_for(failed.wait(), 2)
                await self.manager.ingest(sample)
                await self.manager.ingest(sample)
            finally:
                await self.manager.stop()
        self.push.assert_awaited_once()
        self.assertNotIn("private-", str(host.method_calls))
        records = [json.loads(args[0].split(" ", 1)[1]) for _, args, _ in host.method_calls]
        ids = {(r["event"], r["status"]): r["trace_id"] for r in records}
        self.assertIn(("connection", "failed"), ids)
        self.assertIn(("connection", "retry"), ids)
        self.assertNotEqual(ids["push", "failed"], ids["frame", "duplicate"])
