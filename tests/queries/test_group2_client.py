"""Shared request behaviour. All transports in this file are offline."""

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import httpx


from jx3_bot.providers.client import RequestClient
from jx3_bot.providers.routes import ROUTES

CALENDAR = json.loads((Path(__file__).parent / "fixtures/01-01.json").read_text(encoding="utf8"))


def sample(request):
    rid = request.extensions["jx3_id"]
    server = request.url.params.get("server")
    details = {
        "01-01": CALENDAR["detail"],
        "01-03": {"server": server},
        "01-04": [{"server": server, "status": 1, "lasttime": 1780000000}],
        "01-05": {"server": server, "status": "拥挤"},
        "01-06": {"ver": "1.0", "num": 1, "size": 128},
        "01-13": [{"server": server}],
    }
    if rid in details:
        return httpx.Response(200, json={"status": 200, "detail": details[rid]})
    if rid.startswith("06-"):
        return httpx.Response(200, json={"code": 1, "data": {"list": [{"title": rid}]}})
    if rid.startswith("08-"):
        return httpx.Response(200, json={"status": 200, "detail": {"text": "测试"}})
    if rid == "04-01":
        return httpx.Response(200, json=["长安城"])
    raise AssertionError(rid)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 26, 3, tzinfo=timezone.utc)
        self.requests = []

    def create_client(self, handler=sample, **options):
        async def record(request):
            self.requests.append(request)
            result = handler(request)
            return await result if asyncio.iscoroutine(result) else result

        client = RequestClient(transport=httpx.MockTransport(record), clock=lambda: self.now, **options)
        self.addAsyncCleanup(client.aclose)
        return client

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)

    async def test_bad_requests_never_reach_transport(self):
        client = self.create_client()
        self.assertEqual(len(ROUTES), 58)
        for rid, params in [
            ("https://example.org", {}),
            ("01-01", {"headers": "x"}),
            ("01-01", {"mode": "day"}),
            ("01-04", {"server": "长安城", "type": 2}),
            ("P-04", {}),
            ("03-01", {"$name": "百脉根"}),
            ("02-06", {"name": "阿里"}),
            ("02-14", {"type": "../../other", "id": "2"}),
            ("02-07", {"page": True}),
            ("02-01", {"keyword": "https://example.org/"}),
            ("02-10", {"SkillID": 0}),
            ("01-10", {"subject": "一\n二"}),
            ("05-01", {"spec": "../dps"}),
        ]:
            with self.subTest(rid=rid):
                self.assertEqual((await client.request(rid, params)).status, "invalid")
        self.assertEqual(self.requests, [])

    async def test_distinct_errors_and_recovery(self):
        def timeout(request):
            raise httpx.ReadTimeout("private-token")

        for status, expected, response in [
            ("timeout", "超时", timeout),
            ("auth", "授权", lambda r: httpx.Response(200, json={"status": 401, "detail": "private-token"})),
            ("auth", "授权", lambda r: httpx.Response(403)),
            ("empty", "没有找到", lambda r: httpx.Response(200, json={"status": 200, "detail": None})),
            ("format", "格式", lambda r: httpx.Response(200, text="private-token")),
            ("format", "格式", lambda r: httpx.Response(200, json={"status": 200, "detail": [1]})),
            ("format", "格式", lambda r: httpx.Response(200, json={"status": 200, "detail": {"war": "xx"}})),
            (
                "upstream",
                "暂时不可用",
                lambda r: httpx.Response(302, headers={"Location": "https://example.org"}),
            ),
        ]:
            with self.subTest(status=status):
                self.requests.clear()
                client = self.create_client(
                    lambda r, fn=response: fn(r) if len(self.requests) == 1 else sample(r)
                )
                result = await client.request("01-01")
                self.assertEqual(result.status, status)
                self.assertIn(expected, result.message)
                self.assertNotIn("private-token", str(result))
                self.assertEqual(len(self.requests), 1)
                self.assertEqual(client.stats()["cache_entries"], 0)
                self.assertTrue((await client.request("01-01")).ok)
                self.assertEqual(len(self.requests), 2)

    async def test_strict_business_codes_and_envelopes(self):
        for rid, params, raw in (
            ("03-06", {}, {"code": 200, "data": {"list": []}}),
            ("03-06", {}, {"code": False, "data": {"list": []}}),
            ("02-03", {"item_id": "5_1"}, {"code": 0, "data": {"item": {}}}),
            ("01-04", {"server": "长安城"}, {"status": 200, "detail": {"status": 1}}),
            ("01-05", {"server": "长安城"}, {"status": 200, "detail": [{"status": 1}]}),
            ("06-03", {}, {"code": 200, "data": {"list": [{"title": "无效"}]}}),
            ("06-03", {}, {"code": 1, "data": {}}),
        ):
            with self.subTest(rid=rid):
                client = self.create_client(lambda r, body=raw: httpx.Response(200, json=body))
                self.assertIn((await client.request(rid, params)).status, {"format", "upstream"})
                self.assertEqual(client.stats()["cache_entries"], 0)

    async def test_status_and_load_have_independent_server_keys(self):
        client = self.create_client()
        for server in ("长安城", "乾坤一掷"):
            for rid in ("01-04", "01-05"):
                self.assertTrue((await client.request(rid, server=server)).ok)
                self.assertTrue((await client.request(rid, server=" " + server)).cached)
        client.invalidate_server("长安城")
        for rid in ("01-04", "01-05"):
            self.assertTrue((await client.request(rid, server="乾坤一掷")).cached)
            self.assertFalse((await client.request(rid, server="长安城")).cached)
        self.assertEqual(len(self.requests), 6)
        self.advance(30)
        self.assertFalse((await client.request("01-04", server="长安城")).cached)

    async def test_cache_lifetimes_and_source_snapshot(self):
        client = self.create_client()
        for rid, args, seconds in [
            ("01-06", {}, 300),
            ("01-13", {"server": "长安城"}, 120),
            ("01-03", {"server": "华乾"}, 3600),
            ("04-01", {}, 86400),
            ("06-01", {}, 300),
            ("06-02", {}, 300),
            ("06-03", {}, 300),
        ]:
            first = await client.request(rid, args)
            self.advance(seconds - 1)
            cached = await client.request(rid, args)
            self.assertTrue(cached.cached)
            self.assertEqual(first.fetched_at, cached.fetched_at)
            self.advance(1)
            self.assertFalse((await client.request(rid, args)).cached)
        self.assertEqual(len(self.requests), 14)
        self.assertNotIn("长安城", str(client.stats()))
        self.assertIn("last_success", client.stats()["sources"]["jx3.xoyo.com"])

    async def test_cooldown_seconds_date_fallback_and_source_isolation(self):
        for kind, seconds in (("seconds", 9), ("date", 22), ("invalid", 60), ("missing", 60)):
            with self.subTest(kind=kind):
                self.requests.clear()
                date = format_datetime(self.now + timedelta(seconds=seconds), usegmt=True)
                value = {"seconds": "9", "date": date, "invalid": "later"}.get(kind)
                headers = {"Retry-After": value} if value else {}
                client = self.create_client(
                    lambda r, h=headers: (
                        httpx.Response(429, headers=h) if len(self.requests) == 1 else sample(r)
                    )
                )
                self.assertEqual((await client.request("01-01")).status, "rate_limited")
                self.advance(seconds - 1)
                self.assertEqual((await client.request("01-06")).status, "rate_limited")
                self.assertEqual(len(self.requests), 1)
                self.assertTrue((await client.request("06-01")).ok)
                self.advance(1)
                self.assertTrue((await client.request("01-01")).ok)
                self.assertEqual(len(self.requests), 3)

    async def test_command_budget_shared_across_fallback(self):
        client = self.create_client(timeout=0.05)
        q = client.query("mock", "user")
        self.assertTrue((await q.request("01-01")).ok)
        await asyncio.sleep(0.06)
        self.assertEqual((await q.request("06-01")).status, "timeout")
        self.assertEqual(len(self.requests), 1)

    async def test_timeout_in_slow_mock_does_not_poison_cache(self):
        async def slow(request):
            await asyncio.Event().wait()

        client = self.create_client(slow, timeout=0.02)
        self.assertEqual((await client.request("01-01")).status, "timeout")
        self.assertEqual(client.stats()["cache_entries"], 0)
        self.assertEqual(len(self.requests), 1)

    async def test_user_rate_limit_applies_to_new_outbound_commands(self):
        client = self.create_client()
        q = client.query("mock", "user")
        self.assertTrue((await q.request("01-01")).ok)
        self.assertTrue((await q.request("06-01")).ok)
        self.assertTrue((await client.query("mock", "user").request("01-01")).cached)
        self.assertEqual((await client.query("mock", "user").request("01-06")).status, "rate_limited")
        self.assertTrue((await client.query("other", "user").request("01-06")).ok)
        self.advance(3)
        self.assertTrue((await client.query("mock", "user").request("06-02")).ok)
        self.assertEqual(len(self.requests), 4)

    async def test_inflight_merge_and_cancelled_waiter(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def wait(request):
            started.set()
            await release.wait()
            return sample(request)

        client = self.create_client(wait)
        jobs = [asyncio.create_task(client.query("mock", str(i)).request("01-01")) for i in range(20)]
        await asyncio.wait_for(started.wait(), 1)
        jobs[0].cancel()
        with self.assertRaises(asyncio.CancelledError):
            await jobs[0]
        release.set()
        results = await asyncio.gather(*jobs[1:])
        self.assertTrue(all(res.ok for res in results))
        self.assertEqual(len(self.requests), 1)

    async def test_invalidation_during_fetch_cannot_repopulate_old_status(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def delay(request):
            if len(self.requests) == 1:
                started.set()
                await release.wait()
                return httpx.Response(
                    200, json={"status": 200, "detail": [{"server": "长安城", "status": 0}]}
                )
            return sample(request)

        client = self.create_client(delay)
        first = asyncio.create_task(client.request("01-04", server="长安城"))
        await asyncio.wait_for(started.wait(), 1)
        client.invalidate_server("长安城")
        current = await client.request("01-04", server="长安城")
        release.set()
        await first
        cached = await client.request("01-04", server="长安城")
        self.assertEqual(cached.data, current.data)
        self.assertEqual(cached.data["detail"][0]["status"], 1)
        self.assertEqual(len(self.requests), 2)

    async def test_per_host_concurrency(self):
        active = peak = 0

        async def delay(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.005)
            active -= 1
            return sample(request)

        client = self.create_client(delay)
        await asyncio.gather(*(client.request("01-03", server=f"服{i}") for i in range(10)))
        self.assertEqual(peak, 2)
        self.assertEqual(len(self.requests), 10)

    async def test_feature_gates_before_route_construction_and_random_cache(self):
        config = {"enable_macro": True, "enable_builds": True, "enable_price_history": True}
        client = self.create_client(config=config)
        with patch("jx3_bot.providers.client.build", side_effect=AssertionError):
            for rid in ("07-01", "07-02", "07-03", "08-01"):
                self.assertEqual((await client.request(rid)).status, "disabled")
        self.assertEqual(self.requests, [])
        config["enable_fun"] = True
        for _ in range(2):
            self.assertTrue((await client.request("08-01")).ok)
        config["enable_fun"] = False
        self.assertEqual((await client.request("08-01")).status, "disabled")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(client.stats()["cache_entries"], 0)

    async def test_calendar_cannot_cache_before_reset_data_after_reset(self):
        self.now = datetime(2026, 12, 25, 22, 59, tzinfo=timezone.utc)

        def cross_boundary(request):
            self.advance(60)
            return sample(request)

        client = self.create_client(cross_boundary)
        self.assertIn("换日", (await client.request("01-01")).message)
        self.assertEqual(client.stats()["cache_entries"], 0)
        self.assertTrue((await client.request("01-01")).ok)
        self.assertEqual(len(self.requests), 2)
        self.advance(86400)
        self.assertIn("尚未更新", (await client.request("01-01")).message)
        self.assertEqual(client.stats()["cache_entries"], 0)

    async def test_cold_start_and_shutdown(self):
        client = self.create_client()
        self.assertEqual(self.requests, [])
        await client.aclose()
        await client.aclose()
        self.assertEqual((await client.request("01-01")).status, "closed")
        self.assertEqual(self.requests, [])
