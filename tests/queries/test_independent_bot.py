"""Task 03. Exercise the independent entry with SQLite and in-process transports."""

import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx

from jx3_bot.bot import IndependentBot
from jx3_bot.cache import SHANGHAI
from jx3_bot.commands import CommandContext
from jx3_bot.config import parse_config
from jx3_bot.providers.client import RequestClient
from jx3_bot.storage import StateStore, StorageError, SessionContext


def fixture(name):
    return json.loads((Path(__file__).parent / "fixtures" / f"{name}.json").read_text(encoding="utf-8"))


def signature(url):
    parts = urlsplit(str(url))
    return parts.scheme, parts.netloc, unquote(parts.path), sorted(parse_qsl(parts.query))


class FakeOneBot:
    connected = True
    last_error = ""

    def __init__(self):
        self.sent = []
        self.messages = asyncio.Queue()

    async def start(self):
        pass

    async def stop(self):
        self.connected = False

    async def events(self):
        while True:
            yield await self.messages.get()

    async def call_action(self, action, params, *, timeout):
        self.sent.append((action, params))
        return {"status": "ok", "retcode": 0, "data": {"message_id": len(self.sent)}}


class IndependentQueries(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime(2026, 12, 26, 12, tzinfo=SHANGHAI)
        self.requests = []
        self.overrides = {}
        self.msg_id = 0
        self.qq = FakeOneBot()
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.state = StateStore(Path(directory) / "state.db")
        config = parse_config({
            "onebot": {"url": "ws://127.0.0.1:3001/", "expected_self_id": "900",
                       "instance": "trial", "token_env": "TEST_ONLY"},
            "access": {"admin_ids": ["101"], "allowed_group_ids": ["201", "202"],
                       "allowed_private_ids": ["101", "102"]},
            "jx3": {"default_server": "梦江南", "enable_file_logging": False},
        }, {"TEST_ONLY": "mock"})
        self.client = RequestClient(clock=lambda: self.now, transport=httpx.MockTransport(self.respond))
        self.bot = IndependentBot(config, client=self.qq, request_client=self.client, state=self.state)
        self.addAsyncCleanup(self.bot.stop)
        await self.bot.start()

    async def respond(self, request):
        self.requests.append(request)
        rid = request.extensions["jx3_id"]
        if rid in self.overrides:
            value = self.overrides[rid]
            if isinstance(value, BaseException):
                raise value
            if callable(value):
                return await value(request)
            return value
        return httpx.Response(200, json=self.body(rid, request.url.params.get("server")))

    def body(self, rid, server):
        if rid == "01-01":
            return fixture(rid)
        if rid == "01-03":
            return {"status": 200, **fixture("server-01-03")}
        if rid == "01-04":
            return {"status": 200, "detail": [{"server": server, "status": 1, "time": "12:34"}]}
        if rid == "01-05":
            return {"status": 200, "detail": {"server": server, "load": "拥挤"}}
        if rid.startswith("01-"):
            detail = {
                "01-06": {"ver": "1.2.3", "num": 4, "size": 123},
                "01-10": [{"question": "问题", "answer": "天策"}],
                "01-12": [{"map": "金水", "color": "红"}],
            }.get(rid, [{"title": "测试标题", "date": "今天"}])
            return {"status": 200, "detail": detail}
        if rid == "05-01":
            return {"specs": [{"name": "山海", "rotations": [{"id": 1}]}]}
        if rid.startswith("06-"):
            return {"code": 1, "data": {"list": [{"title": f"<b>官网样本 {rid}</b>"}]}}
        if rid in ("02-04", "P-02"):
            return {"code": 200, **fixture("achievement-" + rid)}
        if rid == "02-05":
            return {"list": [{"id": 1, "name": "三山四海"}]}
        if rid == "P-01":
            return {"code": 200, "data": {"menus": {"1": {"name": "综合"}}}}
        if rid == "P-03":
            return fixture("achievement-P-03")["data"]
        return fixture(rid)

    def calls(self):
        return [req.extensions["jx3_id"] for req in self.requests]

    def event(self, command, user=102, group=201, role="member"):
        self.msg_id += 1
        msg = [{"type": "text", "data": {"text": "/剑三 " + command}}]
        if group:
            msg.insert(0, {"type": "at", "data": {"qq": "900"}})
        return {"post_type": "message", "message_type": "group" if group else "private",
                "message": msg, "time": int(time.time()), "message_id": self.msg_id,
                "user_id": user, "self_id": 900, "group_id": group, "sender": {"role": role}}

    async def send(self, command, user=102, group=201, role="member"):
        before = len(self.qq.sent)
        await self.bot.process_event(self.event(command, user, group, role))
        self.assertEqual(len(self.qq.sent), before + 1, command)
        action, params = self.qq.sent[-1]
        self.assertEqual(action, "send_group_msg" if group else "send_private_msg")
        self.assertEqual(str(params["group_id" if group else "user_id"]), str(group or user))
        segment, = params["message"]
        self.assertEqual(segment["type"], "text")
        text = segment["data"]["text"]
        self.assertLessEqual(len(text), 500)
        return text

    async def dispatch(self, command, user):
        return await self.bot.dispatcher.handle("/jx3 " + command, CommandContext(
            platform="trial:900", session_id="group:201", group_id="201", user_id=str(user)))

    async def test_open_commands_match_table_and_routes(self):
        expected = {k: v for k, v in fixture("postman").items() if not k.startswith("07-")}
        names = {row[0].split()[0] for row in expected.values()}
        names.update({"周常", "设区服", "清除区服", "我的区服", "设群服", "清除群服", "状态"})
        self.assertEqual(len(expected), 37)
        self.assertEqual(set(self.bot.dispatcher.specs), names)
        self.assertEqual(len(names), 44)
        for provider in (self.bot.group2, self.bot.group3):
            self.assertIs(provider.client, self.client)
            with self.assertRaises(ValueError):
                provider.register(self.bot.dispatcher)
        self.assertIs(self.bot.service.client, self.client)
        for i, (rid, (command, url)) in enumerate(expected.items()):
            with self.subTest(command=command):
                reply = await self.send(command, 300 + i)
                self.assertNotIn("排查码", reply)
                self.assertNotIn("未知指令", reply)
                self.assertNotIn("暂无匹配", reply)
                self.assertTrue(any(r.method == "GET" and r.extensions["jx3_id"] == rid
                                    and signature(r.url) == signature(url) for r in self.requests), rid)
        self.assertEqual(set(self.calls()), set(expected))

    async def test_help_and_blocked_commands_are_local(self):
        help_text = await self.send("帮助")
        self.assertIn("日历", help_text)
        self.assertIn("成就与奇遇", help_text)
        self.assertIn("配方详情", await self.send("帮助 技艺"))
        self.assertNotIn("设群服", await self.send("帮助 区服"))
        self.assertIn("设群服", await self.send("帮助 区服", role="admin"))
        self.assertNotIn("设群服", await self.send("帮助 区服", user=101, group=None))
        for name in ("订阅", "取消订阅", "最近事件", "订阅列表", "宏", "公开配装", "历史价", "答案之书"):
            with self.subTest(name=name):
                self.assertNotIn(name, help_text)
                self.assertNotIn(name, self.bot.dispatcher.specs)
                self.assertIn("未知指令", await self.send(name, user=101))
        self.assertEqual(self.requests, [])

    async def test_missing_arguments_and_unknown_commands_stay_local(self):
        for name in ("科举", "活动", "小药", "循环"):
            with self.subTest(name=name):
                self.assertIn("请补充参数", await self.send(name))
        self.bot.group3.preferences.default_server = ""
        for name in ("鲜花", "帮战", "统战"):
            with self.subTest(name=name):
                self.assertIn("请补充区服", await self.send(name))
        self.assertIn("/jx3 帮助", await self.send("不存在"))
        self.assertEqual(self.requests, [])

    async def test_activity_cleans_html_and_limits_rows_before_truncation(self):
        rows = [{"title": f"<b>活动{i}</b>\x00"} for i in range(1, 7)]
        self.overrides["01-02"] = httpx.Response(200, json={"status": 200, "detail": rows})
        text = await self.send("活动 披风会")
        self.assertEqual(self.calls(), ["01-02"])
        self.assertEqual(self.requests[0].url.params["name"], "披风会")
        self.assertEqual([line for line in text.splitlines() if line.startswith("· ")],
                         [f"· 活动{i}" for i in range(1, 6)])
        self.assertNotIn("活动6", text)

    async def test_switches_alone_cannot_activate_unavailable_features(self):
        flags = dict.fromkeys(("enable_events", "enable_push", "enable_818", "enable_earthquake",
                               "enable_macro", "enable_builds", "enable_price_history"), True)
        config = replace(self.bot.config, jx3={**self.bot.config.jx3, **flags})
        bot = IndependentBot(config, client=FakeOneBot(), state=StateStore(),
                             request_client=RequestClient(transport=httpx.MockTransport(self.respond)))
        self.addAsyncCleanup(bot.stop)
        await bot.start()
        self.assertEqual(set(bot.dispatcher.specs), set(self.bot.dispatcher.specs))
        self.assertFalse(bot.events.enable_events)
        self.assertFalse(bot.events.enable_push)
        self.assertEqual(self.requests, [])

    async def test_q07_shanghai_day_and_week(self):
        for hour, minute, date in [(6, 59, "2026-12-25"), (7, 0, "2026-12-26")]:
            self.now = self.now.replace(hour=hour, minute=minute)
            value = fixture("01-01")
            value["detail"]["date"] = date
            self.overrides["01-01"] = httpx.Response(200, json=value)
            daily = await self.send("日常")
            weekly = await self.send("周常")
            self.assertIn("大战", daily)
            self.assertNotIn("大战", weekly)
            for reply in (daily, weekly):
                self.assertIn(date, reply)
                self.assertIn("洛阳之战", reply)
        self.assertEqual(self.calls(), ["01-01", "01-01"])

    async def test_q07_alias_status_and_load_coalesce(self):
        arrived = asyncio.Event()

        async def overlap(request):
            if {"01-04", "01-05"} <= set(self.calls()):
                arrived.set()
            await asyncio.wait_for(arrived.wait(), 1)
            return httpx.Response(200, json=self.body(
                request.extensions["jx3_id"], request.url.params["server"]))

        self.overrides = {"01-04": overlap, "01-05": overlap}
        commands = ["开服 华乾", "负载 华乾", "开服 乾坤一掷", "负载 乾坤一掷"] * 4
        replies = await asyncio.gather(*(self.dispatch(cmd, i) for i, cmd in enumerate(commands)))
        for cmd, text in zip(commands, replies):
            self.assertIn("乾坤一掷", text)
            self.assertIn("12:34" if cmd.startswith("开服") else "拥挤", text)
        for command, expected in [("开服 华乾", "开服"), ("负载 华乾", "拥挤")]:
            self.assertIn(expected, await self.send(command))
        self.assertEqual(Counter(self.calls()), {"01-03": 2, "01-04": 1, "01-05": 1})
        status = [(r.url.params["server"], r.url.params["type"]) for r in self.requests
                  if r.extensions["jx3_id"] != "01-03"]
        self.assertCountEqual(status, [("乾坤一掷", "1"), ("乾坤一掷", "2")])

    async def test_permissions_preferences_and_invalid_explicit_server(self):
        self.assertIn("授权管理者", await self.send("设群服 华乾", role=""))
        self.assertIn("授权管理者", await self.send("清除群服"))
        self.assertIn("群聊", await self.send("设群服 华乾", user=101, group=None))
        self.assertIn("梦江南", await self.send("我的区服"))
        self.assertEqual(self.requests, [])
        self.assertIn("乾坤一掷", await self.send("设群服 华乾", role="owner"))
        self.assertIn("乾坤一掷", await self.send("我的区服", user=103))
        self.assertIn("梦江南", await self.send("我的区服", group=202))
        self.now += timedelta(seconds=3)
        self.assertIn("长安城", await self.send("设区服 长安"))
        self.assertIn("长安城", await self.send("我的区服"))
        self.assertIn("乾坤一掷", await self.send("我的区服", user=103))
        self.assertIn("梦江南", await self.send("我的区服", group=None))
        self.assertIn("梦江南", await self.send("我的区服", group=202))
        self.now += timedelta(seconds=3)
        self.assertIn("无法识别", await self.send("开服 错服"))
        self.assertNotIn("01-04", self.calls())
        self.now += timedelta(seconds=3)
        self.assertIn("乾坤一掷", await self.send("开服 华乾"))
        self.now += timedelta(seconds=3)
        self.assertIn("长安城", await self.send("开服"))
        self.assertIn("已清除", await self.send("清除区服"))
        self.assertIn("乾坤一掷", await self.send("我的区服"))
        self.assertIn("授权管理者", await self.send("清除群服"))
        self.assertIn("乾坤一掷", await self.send("我的区服"))
        self.assertIn("已清除", await self.send("清除群服", role="admin"))
        self.assertIn("梦江南", await self.send("我的区服"))

    async def test_identical_catalogue_search_does_not_share_cursor(self):
        async def page(request):
            item = fixture("03-01")
            item["data"].update(next_cursor=f"opaque-{len(self.requests)}",
                                has_more="cursor" not in request.url.params)
            return httpx.Response(200, json=item)

        self.overrides["03-01"] = page
        for user, group in [(102, 201), (103, 201), (102, 202), (102, None)]:
            self.now += timedelta(seconds=3)
            self.assertIn("重新搜索", await self.send("物品库 下一页", user, group))
            self.assertIn("下一页", await self.send("物品库 百脉根", user, group))
        self.assertEqual(len(self.requests), 4)
        for i, (user, group) in enumerate([(102, 201), (103, 201), (102, 202), (102, None)], 1):
            self.now += timedelta(seconds=3)
            self.assertNotIn("下一页", await self.send("物品库 下一页", user, group))
            self.assertEqual(self.requests[-1].url.params["cursor"], f"opaque-{i}")

    async def test_server_lookup_error_does_not_write_or_start_status_request(self):
        self.overrides["01-03"] = httpx.Response(429)
        self.assertIn("来源繁忙", await self.send("设群服 华乾", role="admin"))
        self.assertIn("来源繁忙", await self.send("开服 华乾"))
        self.assertIn("梦江南", await self.send("我的区服"))
        self.assertEqual(self.calls(), ["01-03"])

    async def test_lifecycle_closes_injected_resources(self):
        self.assertIn("长安城", await self.send("设区服 长安"))
        await self.bot.stop()
        self.assertEqual((await self.client.request("01-01")).status, "closed")
        with self.assertRaises(StorageError):
            await self.state.get_personal_server(SessionContext("trial:900", "102"))
        self.assertFalse(self.qq.connected)

    async def test_news_and_game_data_share_rate_limit_cache_and_status(self):
        replies = await asyncio.gather(*(self.dispatch("新闻", i) for i in range(10)))
        self.assertTrue(all("测试标题" in text for text in replies))
        self.assertEqual(self.calls(), ["01-08"])
        self.assertIn("查询太频繁", await self.dispatch("日常", 0))
        self.assertIn("游戏日", await self.send("日常"))
        self.assertIn("测试标题", await self.send("新闻"))
        self.assertIn("查询太频繁", await self.send("物品 五行石"))
        self.now += timedelta(seconds=3)
        self.assertIn("聚义坠", await self.send("物品 五行石"))
        self.assertIn("查询太频繁", await self.send("官网新闻"))
        self.assertIn("机器人管理员", await self.send("状态", role="owner"))
        status = await self.send("状态", user=101)
        for text in ("QQ 连接：已连接", "游戏事件连接：未连接", "缓存条目：3",
                     "www.jx3api.com", "node.jx3box.com"):
            self.assertIn(text, status)
        self.assertNotIn("五行石", status)
        self.assertEqual(self.calls(), ["01-08", "01-01", "02-01"])
        self.assertEqual(self.client.stats()["coalesced"], 9)
        self.assertEqual(self.client.stats()["cache_hits"], 1)

    async def test_q05_fallback_once_and_reuse_official_cache(self):
        for i, (cmd, primary, secondary, exc) in enumerate((
            ("新闻", "01-08", "06-02", httpx.ReadTimeout("private")),
            ("维护", "01-07", "06-01", httpx.ConnectError("private")),
            ("新闻", "01-08", "06-02", httpx.ConnectError("private")),
            ("维护", "01-07", "06-01", TimeoutError("private")),
        )):
            if i == 2:
                self.now += timedelta(seconds=301)  # 下一组使用过期后的官网缓存。
            self.overrides[primary] = exc
            reply = await self.send(cmd, user=300 + i)
            self.assertIn("官网备用栏目", reply)
            self.assertIn(secondary, reply)
            self.assertNotIn("<b>", reply)
            self.assertIn(secondary, await self.send("官网" + cmd))
            self.assertNotIn("备用栏目", await self.send("官网" + cmd))
        self.assertEqual(self.calls(), ["01-08", "06-02", "01-07", "06-01"] * 2)
        self.assertEqual(self.client.stats()["cache_entries"], 2)

    async def test_q05_rejections_and_local_failures_never_fall_back(self):
        cases = (
            (RuntimeError("private"), "处理失败"),
            (PermissionError("private"), "处理失败"),
            (httpx.LocalProtocolError("private"), "处理失败"),
            (httpx.Response(401), "需要授权"),
            (httpx.Response(403), "需要授权"),
            (httpx.Response(500), "不可用"),
            (httpx.Response(503), "不可用"),
            (httpx.Response(200, json={"status": 401}), "需要授权"),
            (httpx.Response(200, json={"status": "403"}), "需要授权"),
            (httpx.Response(200, json={"status": 500}), "不可用"),
            (httpx.Response(200, json={"status": 200}), "格式"),
            (httpx.Response(200, content=b"private"), "格式"),
            (httpx.Response(429), "来源繁忙"),
            (httpx.Response(200, json={"status": 429}), "来源繁忙"),
        )
        for cmd, rid in (("新闻", "01-08"), ("维护", "01-07")):
            for i, (error, hint) in enumerate(cases):
                with self.subTest(command=cmd, case=i):
                    self.now += timedelta(seconds=61)
                    self.overrides[rid] = error
                    before = len(self.requests)
                    reply = await self.send(cmd)
                    self.assertIn(hint, reply)
                    self.assertNotIn("private", reply)
                    self.assertRegex(reply, r"排查码 [a-f0-9]{12}$")
                    self.assertEqual(reply.count("排查码"), 1)
                    self.assertEqual(self.calls()[before:], [rid])
        self.assertIn("来源繁忙", await self.send("周常", user=103))
        self.assertNotIn("01-01", self.calls())
        self.assertEqual(self.client.stats()["cache_entries"], 0)

    async def test_q05_failed_backup_and_send_share_one_redacted_trace(self):
        directory = Path(self.state.path).parent
        self.bot.diagnostics.open(directory)
        path = directory / "logs" / "jx3.jsonl"
        self.overrides = {"01-08": httpx.ConnectError("private-network"),
                          "01-07": TimeoutError("private-timeout"),
                          "06-02": httpx.Response(503), "06-01": httpx.Response(503)}
        # 第一条发送正常，第二条回执丢失。两次都只回退一次，发送均不得重试。
        first = await self.send("新闻 private-param")
        failed = AsyncMock(side_effect=TimeoutError("private-send"))
        with patch.object(self.qq, "call_action", failed):
            await self.bot.process_event(self.event("维护", user=103))
        failed.assert_awaited_once()
        second = failed.await_args.args[1]["message"][0]["data"]["text"]
        self.assertEqual(self.calls(), ["01-08", "06-02", "01-07", "06-01"])
        raw = path.read_text(encoding="utf-8")
        for marker in ("private-", "user_id", "group_id", "message_id", "self_id",
                       "/剑三", "Authorization", "mock"):
            self.assertNotIn(marker, raw)
        entries = [json.loads(line) for line in raw.splitlines()]
        traces = set()
        for reply, result in ((first, "call_success"), (second, "result_unknown")):
            self.assertRegex(reply, r"排查码 [a-f0-9]{12}$")
            trace_id = reply[-12:]
            traces.add(trace_id)
            records = [r for r in entries if r["trace_id"] == trace_id]
            self.assertEqual([r["status"] for r in records if r["event"] == "sender"],
                             ["reply_ready", result])
            self.assertEqual([r["event"] for r in records].count("fallback"), 1)
            self.assertEqual([r["status"] for r in records if r["event"] == "command"],
                             ["start", "failed"])
            self.assertEqual(sum(r["event"] == "request" and r["status"] == "start"
                                 for r in records), 2)
        self.assertEqual(len(traces), 2)
        self.assertEqual({r["trace_id"] for r in entries}, traces)

    async def test_q05_slow_primary_and_backup_share_one_deadline(self):
        async def stall(request):
            await asyncio.Event().wait()

        self.assertEqual(self.client.timeout, 8)
        # Scale the real monotonic timer down, preserving the 3:1 split.
        self.client.timeout = 0.4
        self.overrides = {"01-07": stall, "06-01": stall}
        result = await asyncio.wait_for(self.send("维护"), timeout=1.5)
        self.assertIn("超时", result)
        self.assertEqual(self.calls(), ["01-07", "06-01"])
        primary, backup = [r.extensions["timeout"]["read"] for r in self.requests]
        self.assertLessEqual(primary, 0.301)
        self.assertGreater(backup, 0)
        self.assertLess(backup, 0.15)
        self.assertEqual(self.client.stats()["cache_entries"], 0)

    async def test_mixed_recipe_list_and_direct_overflow_do_not_cache(self):
        rows = fixture("02-13")
        rows.append({**rows[0], "ID": "2147483648"})
        self.overrides["02-13"] = httpx.Response(200, json=rows)
        reply = await self.send("配方 大力丸")
        self.assertIn("编号异常", reply)
        self.assertNotIn("配方详情", reply)
        self.assertEqual(self.client.stats()["cache_entries"], 0)
        self.assertIn("检查参数", await self.send("配方详情 medicine 2147483648"))
        self.assertEqual(self.calls(), ["02-13"])
        del self.overrides["02-13"]
        self.assertIn("/jx3 配方详情 medicine 344", await self.send("配方 大力丸", user=103))
        self.assertEqual(self.calls(), ["02-13", "02-13"])
