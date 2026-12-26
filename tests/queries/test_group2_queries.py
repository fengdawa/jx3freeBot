"""Group ② end-to-end command tests using the real dispatcher and mock HTTP."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl

import httpx


from jx3_bot.commands import CommandContext, CommandDispatcher
from jx3_bot.providers.client import RequestClient
from jx3_bot.providers.group2 import Group2Queries
from jx3_bot.providers.routes import build


def fixture(rid):
    return json.loads((Path(__file__).parent / "fixtures" / f"{rid}.json").read_text(encoding="utf8"))


# Independent expectations, including the original parameter names and envelopes.
CASES = {
    "01-01": ("日常", "/active/calendar?mode=day", ["大战！英雄玄元观", "洛阳之战"]),
    "02-01": (
        "物品 五行石",
        "/item/search?client=std&keyword=五行石&page=1&per=2",
        ["聚义坠", "8_8283", "换取五行石"],
    ),
    "02-02": (
        "精确物品 百脉根",
        "/item_merged/name/百脉根?client=std&strict=1&per=2",
        ["5_17030 · 绑定类型 1", "5_17159 · 绑定类型 3"],
    ),
    "02-03": ("物品详情 5_17030", "/item/5_17030?client=std", ["百脉根", "5_17030", "喂养"]),
    "02-06": ("宠物 阿里", "/pets?client=std&Name=阿里&per=1", ["阿里", "洛阳·战乱"]),
    "02-07": ("任务 1", "/quests?client=std&page=1&per=1", ["第 1 页", "执法堂", "恶人谷", "陶寒亭"]),
    "02-08": ("声望 万花", "/reputations?keyword=万花&per=1", ["万花·同心盟", "244"]),
    "02-11": (
        "掉落 828",
        "/fb/drop/v2/828?client=std",
        ["洛阳之战", "十人普通", "828", "史朝义　甲、丙", "田承嗣　乙"],
    ),
    "02-12": ("百战首领 1", "/monster/boss?per=2&page=1", ["卫栖梧", "牡丹"]),
    "02-13": (
        "配方 大力丸",
        "/manufactures?client=std&name=大力丸",
        ["奉天·上品大力丸", "/jx3 配方详情 medicine 344"],
    ),
    "02-14": (
        "配方详情 medicine 344",
        "/manufacture/medicine/344?client=std",
        ["材料", "5_30855 × 1", "精力 90", "体力 0", "产出", "5_36816 × 2–3"],
    ),
    "02-15": (
        "商店价 旦火油",
        "/craft/price?client=std&name=旦火油",
        ["NPC 商店价格", "300000 铜", "赠品 · 0 铜", "缺价样品 · 暂无标价"],
    ),
    "03-01": (
        "物品库 百脉根",
        "/v2/item?client=std&$Name=百脉根&per=2",
        ["百脉根", "5_17030", "/jx3 物品库 下一页"],
    ),
    "03-06": ("地图列表", "/v2/map/list?client=std&per=1", ["995", "八荒衡鉴·仙踪林"]),
    "03-07": (
        "外观 白发",
        "/v2/exterior/list?keyword=白发&limit=1",
        ["滇林雨·寻意·标准", "绿裤衩白发", "21990232604803"],
    ),
}


class QueryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime(2026, 12, 26, 2, tzinfo=timezone.utc)
        self.requests = []
        self.overrides = {}
        self.config = {}

        def respond(request):
            self.requests.append(request)
            rid = request.extensions["jx3_id"]
            if rid.startswith("07-"):
                self.fail("community request reached transport")
            raw = self.overrides[rid] if rid in self.overrides else fixture(rid)
            if isinstance(raw, Exception):
                raise raw
            return httpx.Response(200, json=raw)

        self.client = RequestClient(
            transport=httpx.MockTransport(respond), clock=lambda: self.now, config=self.config
        )
        self.addAsyncCleanup(self.client.aclose)
        self.queries = Group2Queries(self.client, dungeon_lookup={828: ("洛阳之战", "十人普通")}.get)
        self.dispatcher = CommandDispatcher(service=object())
        self.queries.register(self.dispatcher)

    async def send(self, command, *, user="alice", platform="mock", group="alpha", session="example"):
        ctx = CommandContext(platform=platform, user_id=user, group_id=group, session_id=session)
        return await self.dispatcher.handle("/剑三 " + command, ctx)

    def advance(self, seconds=3):
        self.now += timedelta(seconds=seconds)

    async def test_fifteen_default_requests(self):
        for rid, (cmd, expected, snippets) in CASES.items():
            with self.subTest(rid=rid):
                reply = await self.send(cmd, user=rid)
                req = self.requests[-1]
                self.assertEqual(rid, req.extensions["jx3_id"])
                self.assertEqual((req.method, req.url.scheme), ("GET", "https"))
                self.assertEqual(req.url.host, "www.jx3api.com" if rid == "01-01" else "node.jx3box.com")
                path, _, query = expected.partition("?")
                self.assertEqual(req.url.path, ("" if rid == "01-01" else "/api/node") + path)
                self.assertCountEqual(req.url.params.multi_items(), parse_qsl(query))
                self.assertFalse(req.content)
                self.assertNotIn("example", str(req.url))
                self.assertIn("来源", reply)
                self.assertLessEqual(len(reply), 500)
                for snippet in snippets:
                    self.assertIn(snippet, reply)
                self.assertNotIn("多余条目", reply)
                self.assertNotIn("<", reply)
                self.assertNotIn("font=", reply)
        self.assertEqual([r.extensions["jx3_id"] for r in self.requests], list(CASES))
        self.assertEqual(len(self.requests), 15)

    async def test_every_default_route_rejects_broken_envelopes(self):
        for rid, (cmd, _, _) in CASES.items():
            with self.subTest(rid=rid):
                self.overrides[rid] = {"garbage": "secret"}
                reply = await self.send(cmd, user=rid)
                self.assertIn("格式", reply)
                self.assertNotIn("secret", reply)
        self.assertEqual(self.client.stats()["cache_entries"], 0)
        self.assertEqual(len(self.requests), 15)

    async def test_calendar_boundary_in_utc(self):
        self.now = datetime(2026, 12, 25, 22, 59, tzinfo=timezone.utc)
        self.overrides["01-01"] = fixture("01-01")
        self.overrides["01-01"]["detail"]["date"] = "2026-12-25"
        for command in ("日常", "周常"):
            self.assertIn("2026-12-25", await self.send(command))
        self.assertEqual(len(self.requests), 1)
        self.advance(60)
        self.overrides.clear()
        for command in ("周常", "日常"):
            self.assertIn("2026-12-26", await self.send(command))
        self.assertEqual(len(self.requests), 2)

    async def test_calendar_failure_messages(self):
        for raw, hint in (
            (httpx.ReadTimeout("secret"), "查询超时"),
            ({"status": 200, "detail": {}}, "没有日历数据"),
            ({"status": 401, "detail": "secret"}, "需要授权"),
        ):
            with self.subTest(hint=hint):
                self.overrides["01-01"] = raw
                reply = await self.send("日常")
                self.assertIn(hint, reply)
                self.assertNotIn("secret", reply)
                self.advance()
        self.assertEqual(len(self.requests), 3)

    async def test_no_match_and_not_a_valid_list_are_different(self):
        self.overrides["02-07"] = {"list": {"byKeyword": []}}
        self.assertIn("没有找到", await self.send("任务 1"))
        self.overrides["02-07"] = {"list": {}}
        self.advance()
        self.assertIn("格式", await self.send("任务 1"))
        self.assertEqual(len(self.requests), 2)

    async def test_recipe_link_and_identity_checks(self):
        result = await self.send("配方 大力丸")
        self.advance()
        detail = await self.send(result.split("/jx3 ")[1].splitlines()[0])
        self.assertIn("精力 90", detail)
        for wrong in ("cooking 344", "medicine 345"):
            self.advance()
            self.assertIn("格式", await self.send("配方详情 " + wrong))
        self.assertEqual(len(self.requests), 4)

    async def test_invalid_args_are_local(self):
        for cmd in (
            "物品",
            "物品详情 517030",
            "物品详情 5_1/2",
            "精确物品 ..",
            "外观",
            "配方详情 medicine",
            "配方详情 other 344",
            "配方详情 medicine -1",
            "宠物",
            "任务 0",
            "百战首领 10001",
            "地图列表 1",
            "周常 xxx",
            "物品库 >2",
            "掉落 0",
            "掉落 1?client=origin",
            "声望 " + "长" * 65,
            "物品 词 5001",
        ):
            with self.subTest(cmd=cmd):
                self.assertIn("例如", await self.send(cmd))
        self.assertEqual(self.requests, [])

    async def test_keywords_encoded_as_single_values(self):
        await self.send("精确物品 甲 /乙?key=1")
        self.assertIn(b"%2F", self.requests[-1].url.raw_path)
        self.assertEqual(dict(self.requests[-1].url.params), {"strict": "1", "per": "2", "client": "std"})
        self.advance()
        await self.send("物品 甲  乙&client=origin 2")
        self.assertEqual(self.requests[-1].url.params["keyword"], "甲  乙&client=origin")
        self.assertEqual(self.requests[-1].url.params["page"], "2")
        self.assertEqual(self.requests[-1].url.params["client"], "std")

    async def test_cursor_scope_and_last_page(self):
        self.assertIn("下一页", await self.send("物品库 百脉根"))
        for args in (
            {"user": "bob"},
            {"group": "beta"},
            {"group": ""},
            {"platform": "other"},
            {"session": "other"},
        ):
            self.assertIn("重新搜索", await self.send("物品库 下一页", **args))
        self.assertEqual(len(self.requests), 1)
        self.advance()
        last = fixture("03-01")
        last["data"].update(has_more=False, next_cursor="stale")
        self.overrides["03-01"] = last
        self.assertNotIn("下一页", await self.send("物品库 下一页"))
        self.assertEqual(self.requests[-1].url.params["$Name"], "百脉根")
        self.assertEqual(self.requests[-1].url.params["cursor"], "cursor-A==")
        self.assertIn("重新搜索", await self.send("物品库 下一页"))
        self.assertEqual(len(self.requests), 2)

    async def test_cursor_replacement_and_expiry(self):
        await self.send("物品库 百脉根")
        self.advance()
        await self.send("物品库 五行石")
        self.advance(299)
        self.overrides["03-01"] = fixture("03-01")
        self.overrides["03-01"]["data"]["next_cursor"] = "second"
        await self.send("物品库 下一页")
        self.assertEqual(self.requests[-1].url.params["$Name"], "五行石")
        self.advance(300)
        self.assertIn("过期", await self.send("物品库 下一页"))
        self.assertEqual(len(self.requests), 3)

    async def test_cached_search_cannot_extend_cursor_ttl(self):
        await self.send("物品库 百脉根")
        self.advance(299)
        await self.send("物品库 百脉根")
        self.assertEqual(len(self.requests), 1)
        self.advance(1)
        self.assertIn("过期", await self.send("物品库 下一页"))
        self.assertEqual(self.client.stats()["cache_entries"], 0)
        self.assertIn("下一页", await self.send("物品库 百脉根"))
        self.assertEqual(len(self.requests), 2)

    async def test_invalid_cursor_and_detail_are_not_cached(self):
        self.overrides["03-01"] = fixture("03-01")
        self.overrides["03-01"]["data"]["next_cursor"] = None
        self.assertIn("格式", await self.send("物品库 百脉根"))
        self.assertIn("过期", await self.send("物品库 下一页"))
        self.advance()
        self.assertIn("格式", await self.send("物品详情 5_999"))
        self.assertEqual(self.client.stats()["cache_entries"], 0)

    async def test_compendium_limits_and_wrong_map(self):
        self.dispatcher.update_config({"max_items": 1})
        result = await self.send("百战首领 1")
        self.assertEqual(result.count("卫栖梧"), 1)
        self.assertNotIn("牡丹", result)
        self.advance()
        self.assertIn("格式", await self.send("掉落 123"))

    async def test_sanitized_bounded_response(self):
        self.overrides["02-03"] = fixture("02-03")
        self.overrides["02-03"]["data"]["item"]["Desc"] = (
            "<script>hidden</script><b>物品</b>@全体成员[CQ:at,qq=all]\x00" + "长" * 10000
        )
        reply = await self.send("物品详情 5_17030")
        self.assertLessEqual(len(reply), 500)
        for unsafe in ("<", "@", "[CQ:", "\x00", "hidden"):
            self.assertNotIn(unsafe, reply)

    async def test_item_description_caches_only_visible_text(self):
        self.overrides["02-03"] = fixture("02-03")
        for desc, expected in (
            ('<script>text="隐藏"</script><b>草料</b>', "草料"),
            ('<style>text="隐藏"</style><b>草料</b>', "草料"),
            ('<b data-text="隐藏">草料</b>', "草料"),
            ('<b data-text="&quot; > 隐藏">草料</b>', "草料"),
            ('<!-- text="隐藏" --><Text data-text="隐藏" text="草料"/>', "草料"),
            ("&lt;Text&gt;text=&quot;草料&quot; font=100&lt;/Text&gt;", "草料"),
            ('<b>用途</b><Text>text="喂养" font=100</text><Text>text="坐骑"</Text>', "用途 喂养 坐骑"),
        ):
            with self.subTest(desc=desc):
                self.client.invalidate("02-03", item_id="5_17030")
                self.overrides["02-03"]["data"]["item"]["Desc"] = desc
                before = len(self.requests)
                self.advance()
                first = await self.send("物品详情 5_17030")
                second = await self.send("物品详情 5_17030", user="bob")
                cached = await self.client.request("02-03", item_id="5_17030")
                self.assertTrue(cached.cached)
                self.assertEqual(cached.data["data"]["item"]["Desc"], expected)
                self.assertEqual(len(self.requests), before + 1)
                self.assertEqual(first, second)
                self.assertIn(expected, first)
                self.assertNotIn("隐藏", first)
                self.assertNotIn("font=", first)

    async def test_independent_community_switches_are_not_a_license(self):
        for rid, flag, cmd in (
            ("07-01", "enable_macro", "宏 花间游"),
            ("07-02", "enable_builds", "公开配装 1"),
            ("07-03", "enable_price_history", "历史价 长安城 5_17030"),
        ):
            with self.subTest(rid=rid):
                raw = fixture(rid)
                if rid == "07-03":
                    self.assertTrue(all({"price", "sample", "timestamp"} <= row.keys() for row in raw))
                else:
                    self.assertEqual(raw["code"], 0)
                    field = "post_title" if rid == "07-01" else "title"
                    self.assertTrue(raw["data"]["list"][0][field])
                self.assertIn("未知指令", await self.send(cmd))
                self.assertEqual((await self.client.request(rid)).status, "disabled")
                self.config[flag] = True
                self.dispatcher.update_config(self.config)
                self.assertIn("未知指令", await self.send(cmd))
                # Even an invalid argument must be stopped before building a route.
                self.assertIn("许可", (await self.client.request(rid, url="invalid")).message)
                self.assertNotIn(cmd.split()[0], self.dispatcher.specs)
                self.assertNotIn(cmd, str(self.dispatcher.help_examples()))
                self.config[flag] = False
                self.dispatcher.update_config(self.config)
                self.assertIn("未知指令", await self.send(cmd))
        self.assertEqual(self.requests, [])
        self.assertEqual(self.client.stats()["cache_entries"], 0)

    async def test_community_contracts_offline_only(self):
        macro = build("07-01", {"subtype": "花间游", "page": 1})
        self.assertEqual(macro.url, "https://cms.jx3box.com/api/cms/posts")
        self.assertEqual(macro.params, dict(type="macro", subtype="花间游", page="1", per="1", client="std"))
        build_list = build("07-02", {"page": 1})
        self.assertEqual(build_list.url, "https://cms.jx3box.com/api/cms/app/pz")
        self.assertEqual(build_list.params, dict(client="std", per="1", page="1"))
        history = build("07-03", {"item_id": "5_17030", "server": "长安城"})
        self.assertEqual(history.url, "https://next2.jx3box.com/api/auction/")
        self.assertEqual(history.body, dict(item_id="5_17030", server="长安城", aggregate_type="hourly"))
        self.assertEqual(self.requests, [])
