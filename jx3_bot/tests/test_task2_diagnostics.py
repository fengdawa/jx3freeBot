"""任务 02 的离线日志回归，使用临时目录和内存 HTTP 传输。"""

import asyncio
import json
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from jx3_bot import diagnostics
from jx3_bot.commands import CommandContext, CommandDispatcher
from jx3_bot.diagnostics import Diagnostics, record, trace
from jx3_bot.services import Jx3QueryService


class Task2DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = Mock()
        self.sink = Diagnostics(self.host)
        self.addCleanup(self.sink.close)
        self.enterContext(trace(self.sink))

    def test_rotation_keeps_three_backups_with_parseable_sanitized_records(self):
        self.assertEqual((diagnostics.MAX_BYTES, diagnostics.BACKUPS), (5 * 1024 * 1024, 3))
        with patch.object(diagnostics, "MAX_BYTES", 600):
            self.sink.open(self.directory)
        for i in range(40):
            with trace(fresh=True):
                record("sender", "reply_ready", count=i, user_id="hidden", payload="hidden",
                       config={"token": "hidden"}, command={"invalid": "hidden"})
        self.sink.close()
        folder = self.directory / "logs"
        self.assertEqual({file.name for file in folder.iterdir()},
                         {"jx3.jsonl", "jx3.jsonl.1", "jx3.jsonl.2", "jx3.jsonl.3"})
        counts = []
        for suffix in (".3", ".2", ".1", ""):
            body = (folder / ("jx3.jsonl" + suffix)).read_text(encoding="utf-8")
            self.assertTrue(body)
            self.assertNotIn("hidden", body)
            for line in body.splitlines():
                row = json.loads(line)
                self.assertRegex(row["trace_id"], r"^[a-f0-9]{12}$")
                counts.append(row["count"])
        self.assertEqual(counts, list(range(counts[0], 40)))

    async def test_write_failure_retains_record_and_local_help(self):
        self.sink.open(self.directory)
        with patch.object(self.sink.file, "shouldRollover", side_effect=OSError("hidden-path")):
            reply = await CommandDispatcher(service=Mock()).handle("/jx3 帮助")
        self.assertIn("帮助", reply)
        self.assertIsNone(self.sink.file)
        self.assertIn("log_write_failed", str(self.host.warning.call_args))
        self.assertIn('"status":"start"', str(self.host.info.call_args_list))
        self.assertNotIn("hidden-path", str(self.host.method_calls))

    async def test_handler_error_and_cancellation_are_distinct(self):
        dispatcher = CommandDispatcher(service=Mock())
        dispatcher.register_query("异常", AsyncMock(side_effect=RuntimeError("hidden")))
        dispatcher.register_query("取消", AsyncMock(side_effect=asyncio.CancelledError()))
        reply = await dispatcher.handle("/jx3 异常 hidden")
        self.assertRegex(reply, r"排查码 [a-f0-9]{12}$")
        with self.assertRaises(asyncio.CancelledError):
            await dispatcher.handle("/jx3 取消")
        self.assertIn(reply[-12:], str(self.host.error.call_args))
        self.assertIn('"status":"cancelled"', str(self.host.info.call_args))
        self.assertNotIn("hidden", str(self.host.method_calls))

    async def test_http_logging_and_shared_failure_are_isolated_per_command(self):
        entered, release = asyncio.Event(), asyncio.Event()
        logger = logging.getLogger("httpx")
        filters = list(logger.filters)

        async def respond(request):
            entered.set()
            await release.wait()
            logging.getLogger("httpcore.http11").debug("hidden-body")
            return httpx.Response(500)

        service = Jx3QueryService(transport=httpx.MockTransport(respond))
        self.addAsyncCleanup(service.aclose)
        dispatcher = CommandDispatcher(service)

        async def query(user):
            with trace(fresh=True):
                return await dispatcher.handle("/jx3 活动 hidden-param", CommandContext(user_id=user))

        with self.assertLogs("httpx", "INFO") as out, self.assertLogs("httpcore", "DEBUG") as core:
            async with asyncio.timeout(3), asyncio.TaskGroup() as group:
                first = group.create_task(query("101"))
                await entered.wait()
                second = group.create_task(query("102"))
                logger.info("unrelated")
                logging.getLogger("httpcore.http11").debug("unrelated")
                release.set()
        self.assertEqual(logger.filters, filters)
        self.assertEqual([r.getMessage() for r in out.records + core.records], ["unrelated"] * 2)
        self.assertEqual(service.client.stats()["coalesced"], 1)
        codes = set()
        for result in (first.result(), second.result()):
            self.assertRegex(result, r"排查码 [a-f0-9]{12}$")
            codes.add(result[-12:])
            self.assertIn(result[-12:], str(self.host.warning.call_args_list))
        self.assertEqual(len(codes), 2)
        self.assertNotIn("hidden", str(self.host.method_calls))
