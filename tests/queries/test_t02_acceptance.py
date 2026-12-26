"""JX3-T02 离线交叉验证。使用从对照表与 Postman 核对得到的独立样例。"""

import asyncio
import json
import tomllib
import unittest
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx

ROOT = Path(__file__).resolve().parent

from jx3_bot.commands import CommandContext, CommandDispatcher
from jx3_bot.providers import client, routes
from jx3_bot.providers.group2 import Group2Queries

DEFAULTS = [
    "01-01",
    "02-01",
    "02-02",
    "02-03",
    "02-06",
    "02-07",
    "02-08",
    "02-11",
    "02-12",
    "02-13",
    "02-14",
    "02-15",
    "03-01",
    "03-06",
    "03-07",
]
COMMUNITY = {
    "07-01": ("enable_macro", {"subtype": "花间游", "page": 1}),
    "07-02": ("enable_builds", {"page": 1}),
    "07-03": ("enable_price_history", {"server": "长安城", "item_id": "5_17030"}),
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sample(rid):
    return read_json(ROOT / "fixtures" / f"{rid}.json")


def signature(method, url, body=None):
    parts = urlsplit(str(url))
    return (
        method,
        parts.scheme,
        parts.netloc,
        unquote(parts.path),
        sorted(parse_qsl(parts.query, keep_blank_values=True)),
        parts.fragment,
        body,
    )


class CrossCheck(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # Frozen command samples checked against the public Postman collections.
        cls.table = read_json(ROOT / "fixtures" / "postman.json")
        cls.postman = {
            rid: signature("POST" if len(row) == 3 else "GET", *row[1:])
            for rid, row in cls.table.items()
        }

    def setUp(self):
        self.now = datetime(2026, 12, 26, 3, tzinfo=UTC)
        self.requests = []
        self.config = {}
        self.fallback = Mock(
            query=AsyncMock(side_effect=AssertionError("unexpected fallback"))
        )

    def setup_client(self, respond):
        async def record(req):
            self.requests.append(req)
            result = respond(req)
            return await result if asyncio.iscoroutine(result) else result

        self.client = client.RequestClient(
            transport=httpx.MockTransport(record),
            clock=lambda: self.now,
            config=self.config,
        )
        self.addAsyncCleanup(self.client.aclose)
        self.dispatcher = CommandDispatcher(self.fallback)
        Group2Queries(self.client).register(self.dispatcher)

    async def send(self, cmd, user="a"):
        ctx = CommandContext(
            platform="mock", group_id="alpha", user_id=user, session_id="session"
        )
        return await self.dispatcher.handle("/jx3 " + cmd, ctx)

    async def test_default_commands_against_table_and_postman(self):
        self.setup_client(
            lambda req: httpx.Response(200, json=sample(req.extensions["jx3_id"]))
        )
        for rid in DEFAULTS:
            with self.subTest(rid=rid):
                cmd = self.table[rid][0]
                expected = self.postman[rid]
                count = len(self.requests)
                first = await self.send(cmd, user=rid)
                self.assertIn("来源", first)
                self.assertLessEqual(len(first), 500)
                self.assertEqual(len(self.requests), count + 1)
                request = self.requests[-1]
                self.assertEqual(request.extensions["jx3_id"], rid)
                self.assertEqual(
                    signature(request.method, request.url, request.content or None),
                    expected,
                )
                self.assertEqual(await self.send(cmd, user=rid), first)
                self.assertEqual(len(self.requests), count + 1)
        self.assertEqual(len(self.requests), 15)

    def test_community_templates_only(self):
        # 仅构造本地路由定义，独立于下方禁用状态的指令测试。
        for rid, (_, args) in COMMUNITY.items():
            with self.subTest(rid=rid):
                route = routes.build(rid, args)
                method = "POST" if route.body else "GET"
                url = httpx.URL(route.url, params=route.params)
                self.assertEqual(signature(method, url, route.body), self.postman[rid])

    async def test_all_community_flag_combinations(self):
        example = ROOT.parents[1] / "jx3_bot/config.example.toml"
        if not example.is_file():
            example = ROOT.parents[1] / "config.example.toml"
        schema = tomllib.loads(example.read_text(encoding="utf-8"))["jx3"]
        keys = [key for key, _ in COMMUNITY.values()]
        for key in keys:
            self.assertIs(schema[key], False)
        self.setup_client(Mock(side_effect=AssertionError("unexpected transport")))
        with (
            patch.object(
                client, "build", side_effect=AssertionError("built route")
            ) as build,
            patch.object(
                self.client._cache, "get", side_effect=AssertionError("cache read")
            ) as read,
        ):
            for flags in product((False, True), repeat=3):
                self.config.update(zip(keys, flags))
                self.dispatcher.update_config(self.config)
                for rid, (key, args) in COMMUNITY.items():
                    with self.subTest(rid=rid, flags=flags):
                        cmd = self.table[rid][0]
                        self.assertIn(
                            "未知指令", await self.send(cmd)
                        )
                        self.assertEqual(
                            (await self.client.request(rid, args)).status, "disabled"
                        )
                        self.assertNotIn(cmd, str(self.dispatcher.help_examples()))
            build.assert_not_called()
            read.assert_not_called()
            self.fallback.query.assert_not_called()
            self.assertEqual(self.requests, [])

    async def test_midnight_and_exact_game_day_reset(self):
        def calendar(req):
            data = sample("01-01")
            data["detail"]["date"] = (
                "2026-12-25" if len(self.requests) == 1 else "2026-12-26"
            )
            return httpx.Response(200, json=data)

        self.setup_client(calendar)
        # UTC 时间分别对应上海 23:59:59、00:00、06:59:59 和 07:00。
        self.now = datetime(2026, 12, 25, 15, 59, 59, tzinfo=UTC)
        for seconds, count, day in [
            (0, 1, "25"),
            (1, 1, "25"),
            (25199, 1, "25"),
            (1, 2, "26"),
        ]:
            self.now += timedelta(seconds=seconds)
            replies = await asyncio.gather(
                *(self.send(cmd, str(i)) for i, cmd in enumerate(["周常", "日常"] * 8))
            )
            self.assertTrue(all(f"游戏日 2026-12-{day}" in reply for reply in replies))
            self.assertEqual(len(self.requests), count)

    async def test_business_429_cooldown_and_other_source(self):
        def respond(req):
            if len(self.requests) == 1:
                return httpx.Response(
                    200, json={"code": 429}, headers={"Retry-After": "5"}
                )
            return httpx.Response(200, json=sample(req.extensions["jx3_id"]))

        self.setup_client(respond)
        self.assertEqual((await self.client.request("03-06")).status, "rate_limited")
        self.assertTrue((await self.client.request("01-01")).ok)
        self.now += timedelta(milliseconds=4999)
        self.assertEqual(
            (await self.client.request("02-07", page=1)).status, "rate_limited"
        )
        self.now += timedelta(milliseconds=1)
        self.assertTrue((await self.client.request("02-07", page=1)).ok)
        self.assertEqual(
            [req.extensions["jx3_id"] for req in self.requests],
            ["03-06", "01-01", "02-07"],
        )

    async def test_late_search_cannot_replace_new_cursor(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def respond(req):
            data = sample("03-01")
            if req.url.params["$Name"] == "百脉根":
                started.set()
                await release.wait()
            elif "cursor" not in req.url.params:
                data["data"]["next_cursor"] = "new-B"
            else:
                data["data"]["has_more"] = False
            return httpx.Response(200, json=data)

        self.setup_client(respond)
        old = asyncio.create_task(self.send("物品库 百脉根"))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            self.now += timedelta(seconds=3)
            self.assertIn("下一页", await self.send("物品库 五行石"))
        finally:
            release.set()
            await old
        self.now += timedelta(seconds=3)
        self.assertIn("重新搜索", await self.send("物品库 下一页", "b"))
        self.assertNotIn("下一页", await self.send("物品库 下一页"))
        self.assertEqual(len(self.requests), 3)
        params = self.requests[-1].url.params
        self.assertEqual((params["$Name"], params["cursor"]), ("五行石", "new-B"))
        self.assertIn("重新搜索", await self.send("物品库 下一页"))

    async def test_late_load_after_invalidation_and_failed_refresh(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def respond(req):
            if len(self.requests) == 1:
                started.set()
                await release.wait()
                status = "拥挤"
            elif len(self.requests) == 2:
                return httpx.Response(503)
            else:
                status = "流畅"
            return httpx.Response(
                200,
                json={"status": 200, "detail": {"server": "长安城", "status": status}},
            )

        self.setup_client(respond)
        old = asyncio.create_task(self.client.request("01-05", server="长安城"))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            self.client.invalidate_server("长安城")
            refresh = await self.client.request("01-05", server="长安城")
            self.assertEqual(refresh.status, "upstream")
        finally:
            release.set()
            await old
        self.assertEqual(self.client.stats()["cache_entries"], 0)
        current = await self.client.request("01-05", server="长安城")
        self.assertFalse(current.cached)
        self.assertEqual(current.data["detail"]["status"], "流畅")
        self.assertEqual(len(self.requests), 3)

    async def check_visible_text(self, desc):
        data = sample("02-03")
        data["data"]["item"]["Desc"] = desc
        self.setup_client(lambda req: httpx.Response(200, json=data))
        replies = [await self.send("物品详情 5_17030", user) for user in ("a", "b")]
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(replies[0], replies[1])
        self.assertNotIn("隐藏", replies[0])
        self.assertIn("草料", replies[0])

    async def test_game_text_element(self):
        await self.check_visible_text('<Text>text="草料" font=100 </Text>')

    async def test_ordinary_script_removed(self):
        await self.check_visible_text("<script>隐藏</script><b>草料</b>")

    async def test_script_text_ignored(self):
        await self.check_visible_text('<script>text="隐藏"</script><b>草料</b>')

    async def test_style_text_ignored(self):
        await self.check_visible_text('<style>text="隐藏"</style><b>草料</b>')

    async def test_data_text_attribute_ignored(self):
        await self.check_visible_text('<b data-text="隐藏">草料</b>')

    async def check_recipe_link(self, recipe_id):
        def respond(req):
            rid = req.extensions["jx3_id"]
            data = sample(rid)
            row = data[0] if rid == "02-13" else data
            row["ID"] = recipe_id
            return httpx.Response(200, json=data)

        self.setup_client(respond)
        result = await self.send("配方 大力丸")
        if recipe_id > 2_147_483_647:
            self.assertIn("编号异常", result)
            self.assertIn("格式", result)
            self.assertEqual([r.extensions["jx3_id"] for r in self.requests], ["02-13"])
            self.assertNotIn("/jx3 配方详情", result)
            self.assertEqual(self.client.stats()["cache_entries"], 0)
            return
        command = f"配方详情 medicine {recipe_id}"
        self.assertIn("/jx3 " + command, result)
        self.now += timedelta(seconds=3)
        copied = result.split("/jx3 ", 1)[1].splitlines()[0]
        self.assertEqual(command, copied)
        detail = await self.send(copied)
        self.assertIn("产出", detail)
        calls = [req.extensions["jx3_id"] for req in self.requests]
        self.assertIn("材料", detail, f"{command} → {detail}，模拟传输 {calls}")
        self.assertEqual(calls, ["02-13", "02-14"])

    async def test_recipe_link_at_id_limit(self):
        await self.check_recipe_link(2_147_483_647)

    async def test_recipe_link_above_id_limit(self):
        await self.check_recipe_link(2_147_483_648)


if __name__ == "__main__":
    unittest.main(verbosity=2)
