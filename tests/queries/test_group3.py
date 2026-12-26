from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone


from jx3_bot.commands import CommandContext, CommandDispatcher
from jx3_bot.providers.group3 import Group3Queries
from jx3_bot.providers.client import Result
from jx3_bot.providers.achievements import (
    link_adventure_achievements,
    parse_achievement_points,
    parse_achievement_search,
    parse_serendipity_achievements,
)
from jx3_bot.server import (
    ServerResolver,
    parse_server_search,
    parse_server_status,
    update_resolver_from_search,
)
from jx3_bot.storage import (
    PermissionDenied,
    PreferenceStore,
    SessionContext,
    StateStore,
)


ROOT = Path(__file__).parent / "fixtures"


def fixture(name: str):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


class Group3ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "state.db"
        self.state = StateStore(self.path)
        await self.state.initialize()
        self.resolver = ServerResolver()
        update_resolver_from_search(self.resolver, fixture("server-01-03.json"))
        self.preferences = PreferenceStore(self.state, self.resolver, default_server="长安城")

    async def asyncTearDown(self):
        await self.state.close()
        self.temp.cleanup()

    async def test_alias_status_and_session_precedence_persist(self):
        self.assertEqual(self.resolver.normalize("华乾"), "乾坤一掷")
        self.assertEqual(parse_server_search(fixture("server-01-03.json"))[0]["server"], "乾坤一掷")
        status = parse_server_status(fixture("server-01-04.json"), 1, "长安城")
        self.assertTrue(status and status.online)
        load = parse_server_status(fixture("server-01-05.json"), 2, "长安城")
        self.assertEqual(load and load.load, "拥挤")

        group_a = SessionContext("qq", "u1", "group", group_id="g1", is_admin=True)
        group_b = SessionContext("qq", "u1", "group", group_id="g2", is_admin=True)
        private = SessionContext("qq", "u1", "private")
        await self.preferences.set_group(group_a, "华乾")
        await self.preferences.set_personal(group_a, "长安")
        self.assertEqual((await self.preferences.resolve(group_a)).value, "长安城")
        self.assertEqual((await self.preferences.resolve(group_a, "华乾")).value, "乾坤一掷")
        self.assertEqual((await self.preferences.resolve(group_b)).value, "长安城")
        self.assertEqual((await self.preferences.resolve(private)).value, "长安城")
        self.assertIsNotNone((await self.preferences.resolve(group_a, "不存在的区服")).invalid_input)

        await self.state.close()
        self.state = StateStore(self.path)
        await self.state.initialize()
        self.preferences = PreferenceStore(self.state, self.resolver)
        self.assertEqual(await self.state.get_personal_server(group_a), "长安城")
        self.assertEqual(await self.state.get_group_server(group_a), "乾坤一掷")

    async def test_group_permission_is_enforced(self):
        user = SessionContext("qq", "u1", "group", group_id="g1", is_admin=False)
        with self.assertRaises(PermissionDenied):
            await self.preferences.set_group(user, "长安城")

    async def test_personal_and_group_clear_operations_are_idempotent_and_isolated(self):
        private = SessionContext("qq", "u1", "private")
        other_platform = SessionContext("webchat", "u1", "private")
        group = SessionContext("qq", "u1", "group", group_id="g1", is_admin=True)

        await self.preferences.set_personal(private, "长安城")
        await self.preferences.set_group(group, "华乾")
        self.assertEqual(await self.state.get_personal_server(private), "长安城")
        self.assertIsNone(await self.state.get_personal_server(other_platform))
        self.assertEqual(await self.state.get_group_server(group), "乾坤一掷")

        self.assertTrue(await self.preferences.clear_personal(private))
        self.assertFalse(await self.preferences.clear_personal(private))
        self.assertTrue(await self.preferences.clear_group(group))
        self.assertFalse(await self.preferences.clear_group(group))

    def test_dynamic_search_shapes_and_malformed_status_are_safe(self):
        resolver = ServerResolver()
        payload = {"data": {"list": [{"main_server": "新服", "alias": ["新", "新服别名"]}]}}
        rows = parse_server_search(payload)
        self.assertEqual(rows, [{"server": "新服", "aliases": "新|新服别名"}])
        update_resolver_from_search(resolver, payload)
        self.assertEqual(resolver.normalize("新服别名"), "新服")
        self.assertIsNone(parse_server_status({"detail": "坏数据"}, 1, "长安城"))
        self.assertIsNone(parse_server_status({"detail": [{"server": "长安城"}]}, 1, "不存在"))


class Group3AchievementTests(unittest.TestCase):
    def test_achievement_search_and_points_keep_zero(self):
        rows = parse_achievement_search(fixture("achievement-02-04.json"))
        self.assertEqual(rows[0].achievement_id, 4605)
        self.assertEqual(rows[0].points, 40)
        self.assertEqual(parse_achievement_points(fixture("achievement-P-02.json"), 4605)["points"], 40)
        self.assertEqual(parse_achievement_points(fixture("achievement-P-02.json"), 9999)["points"], 0)

    def test_many_to_many_relation_deduplicates_pair(self):
        relations = parse_serendipity_achievements(fixture("achievement-P-03.json"), 1)
        self.assertEqual([(r["adventure_id"], r["achievement_id"]) for r in relations], [(1, 4605), (1, 9999)])
        records = link_adventure_achievements(1, relations, parse_achievement_search(fixture("achievement-02-04.json")))
        self.assertEqual(records[0].points, 40)
        self.assertEqual(records[0].achievement_id, 4605)

    def test_rendering_does_not_expose_player_completion_state(self):
        rows = parse_achievement_search({"detail": {"achievements": [{
            "id": 7, "name": "测试成就", "points": 0, "completed": True,
        }]}})
        self.assertEqual(len(rows), 1)
        from jx3_bot.providers.achievements import render_achievement_summary

        rendered = render_achievement_summary(rows[0])
        self.assertIn("0 点", rendered)
        self.assertNotIn("完成", rendered)


class _FakeQuery:
    def __init__(self, payloads):
        self.payloads = payloads
        self.calls: list[tuple[str, object]] = []

    async def request(self, request_id, params=None, **kwargs):
        self.calls.append((request_id, params))
        value = self.payloads.get(request_id)
        if value is None:
            return Result(request_id, "empty", "test", datetime.now(timezone.utc), message="empty")
        return Result(request_id, "ok", "test", datetime.now(timezone.utc), data=value)


class _FakeClient:
    def __init__(self, payloads):
        self.query_obj = _FakeQuery(payloads)

    def query(self, *_):
        return self.query_obj


class Group3CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_a3_and_b4_handlers_use_shared_contract(self):
        payloads = {
            "01-03": fixture("server-01-03.json"),
            "01-04": fixture("server-01-04.json"),
            "01-05": fixture("server-01-05.json"),
            "02-04": fixture("achievement-02-04.json"),
            "P-03": fixture("achievement-P-03.json"),
            "P-02": fixture("achievement-P-02.json"),
        }
        state = StateStore(":memory:")
        group3 = Group3Queries(_FakeClient(payloads), state)
        self.addAsyncCleanup(state.close)
        await group3.initialize()
        dispatcher = CommandDispatcher(service=object())
        group3.register(dispatcher)
        context = CommandContext(platform="qq", user_id="u", group_id="g", is_group_admin=True)
        self.assertIn("乾坤一掷", await dispatcher.handle("/jx3 设群服 华乾", context))
        self.assertIn("乾坤一掷", await dispatcher.handle("/jx3 我的区服", context))
        self.assertIn("开服", await dispatcher.handle("/jx3 开服 长安城", context))
        self.assertIn("三山四海", await dispatcher.handle("/jx3 成就 三山四海", context))
        self.assertIn("40", await dispatcher.handle("/jx3 奇遇成就 1", context))
        await group3.close()

    async def test_dispatcher_rejects_local_errors_and_uses_distinct_status_routes(self):
        payloads = {
            "01-03": fixture("server-01-03.json"),
            "01-04": fixture("server-01-04.json"),
            "01-05": fixture("server-01-05.json"),
        }
        client = _FakeClient(payloads)
        state = StateStore(":memory:")
        group3 = Group3Queries(client, state)
        self.addAsyncCleanup(state.close)
        await group3.initialize()
        dispatcher = CommandDispatcher(service=object())
        group3.register(dispatcher)
        admin = CommandContext(platform="qq", user_id="u", group_id="g", is_group_admin=True)
        regular = CommandContext(platform="qq", user_id="u", group_id="g", is_group_admin=False)

        self.assertIn("补充区服", await dispatcher.handle("/jx3 开服", admin))
        self.assertEqual(client.query_obj.calls, [])
        self.assertIn("群的授权管理者", await dispatcher.handle("/jx3 设群服 华乾", regular))
        self.assertEqual(client.query_obj.calls, [])

        self.assertIn("开服", await dispatcher.handle("/jx3 开服 长安城", admin))
        self.assertEqual([item[0] for item in client.query_obj.calls], ["01-03", "01-04"])
        client.query_obj.calls.clear()
        self.assertIn("负载", await dispatcher.handle("/jx3 负载 长安城", admin))
        self.assertEqual([item[0] for item in client.query_obj.calls], ["01-03", "01-05"])
        await group3.close()
