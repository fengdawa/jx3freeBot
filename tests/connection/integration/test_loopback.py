import asyncio
import json
import logging
import time

import httpx
import pytest

from jx3_bot import onebot
from jx3_bot.bot import IndependentBot
from jx3_bot.config import parse_config
from jx3_bot.onebot import ActionTimeout, AuthenticationError, ConnectionUnavailable, OneBotClient
from jx3_bot.providers.client import RequestClient

from .mock_onebot import MockOneBot


@pytest.fixture
def simulate(settings, env):
    def run(scenario, **options):
        async def exercise():
            async with asyncio.timeout(6):
                async with MockOneBot(env["ONEBOT_TEST_TOKEN"], **options) as server:
                    settings["onebot"]["url"] = server.url
                    config = parse_config(settings, env)
                    client = OneBotClient(config)
                    try:
                        await scenario(server, client, config)
                    finally:
                        await client.stop()
            assert not client.connected and not client.pending_count
            assert not (asyncio.all_tasks() - {asyncio.current_task()})
        asyncio.run(exercise(), debug=True)
    return run


def test_handshake_array_and_reversed_replies(simulate, message, caplog, env):
    caplog.set_level(logging.DEBUG)

    async def scenario(server, client, config):
        await client.start()
        await client.start()
        ws, login = await server.logins.get()
        assert login["params"] == {}
        await ws.send(json.dumps(message | {"message_id": 4}))
        await server.reply(ws, login, {"user_id": config.onebot.expected_self_id})
        await client.ready.wait()
        await ws.send(json.dumps(message | {"group_id": 888}))
        await ws.send(json.dumps(message))
        events = client.events()
        event = await anext(events)
        assert event == message
        assert [item["type"] for item in event["message"]] == ["at", "text"]
        private = {**message, "message_type": "private", "message": message["message"][1:]}
        private.pop("group_id")
        await ws.send(json.dumps(private))
        assert await anext(events) == private
        await events.aclose()

        calls = [asyncio.create_task(client.call_action("get_status", {"n": index}))
                 for index in range(3)]
        requests = [await server.actions.get() for _ in calls]
        assert all(peer is ws for peer, _ in requests)
        assert len({req["echo"] for _, req in requests} | {login["echo"]}) == 4
        for _, request in reversed(requests):
            await server.reply(ws, request, request["params"])
        assert [item["data"]["n"] for item in await asyncio.gather(*calls)] == [0, 1, 2]
        assert server.handshakes == 1

    simulate(scenario, auto_login=False)
    for hidden in (env["ONEBOT_TEST_TOKEN"], "Authorization", "7701", "7702",
                   "7703", "mock-body"):
        assert hidden not in caplog.text


def test_wrong_token_is_terminal(simulate, caplog):
    async def scenario(server, client, config):
        server.token += "-different"
        with pytest.raises(AuthenticationError):
            await client.run()
        assert server.handshakes == 1
        assert server.logins.empty() and server.actions.empty()
        assert not client.account_verified

    simulate(scenario)
    assert "authentication_failed" in caplog.text


def test_wrong_account_never_admits_messages(simulate, message):
    async def scenario(server, client, config):
        task = asyncio.create_task(client.run())
        ws, login = await server.logins.get()
        await ws.send(json.dumps(message))
        await server.reply(ws, login, {"user_id": 7707})
        with pytest.raises(AuthenticationError):
            await task
        assert not [item async for item in client.events()]
        assert not client.connected
        assert server.actions.empty() and server.handshakes == 1

    simulate(scenario, auto_login=False)


def test_disconnect_clears_pending_rechecks_identity_and_never_resends(simulate, monkeypatch):
    monkeypatch.setattr(onebot, "retry_delay", lambda *_: 0.01)

    async def scenario(server, client, config):
        await client.start()
        first, login = await server.logins.get()
        await server.reply(first, login, {"user_id": 7701})
        await client.ready.wait()
        call = asyncio.create_task(client.call_action("send_group_msg", {"group_id": 7703}))
        _, old = await server.actions.get()
        await first.close()
        with pytest.raises(ConnectionUnavailable):
            await call
        second, new_login = await server.logins.get()
        assert second is not first and new_login["echo"] != login["echo"]
        assert not client.pending_count and not client.connected
        with pytest.raises(ConnectionUnavailable):
            await client.call_action("send_group_msg")
        await server.reply(second, new_login, {"user_id": 7701})
        await client.ready.wait()
        fresh = asyncio.create_task(client.call_action("get_status"))
        _, new = await server.actions.get()
        assert new["action"] == "get_status"
        await server.reply(second, old, "stale")
        await server.reply(second, new, "fresh")
        assert (await fresh)["data"] == "fresh"
        assert server.handshakes == 2 and server.actions.empty()
        assert len(server.server.connections) == 1

    simulate(scenario, auto_login=False)


def test_bot_resumes_news_after_disconnect_without_replaying(simulate, monkeypatch, message, tmp_path):
    monkeypatch.setattr(onebot, "retry_delay", lambda *_: 0.01)

    async def scenario(server, client, config):
        calls = []

        def respond(request):
            calls.append(request.extensions["jx3_id"])
            return httpx.Response(200, json={"status": 200, "detail": [{"title": "重连后新闻"}]})

        def frame(mid, text, age=0):
            return json.dumps(message | {"message_id": mid, "time": int(time.time()) - age,
                                         "message": [message["message"][0],
                                                     {"type": "text", "data": {"text": text}}]})

        bot = IndependentBot(config, client=client, data_dir=tmp_path,
                             request_client=RequestClient(transport=httpx.MockTransport(respond)))
        await bot.start()
        try:
            first, _ = await server.logins.get()
            await client.ready.wait()
            help_frame = frame(10, "/jx3 帮助")
            await first.send(help_frame)
            _, old = await server.actions.get()
            assert "帮助" in old["params"]["message"][0]["data"]["text"]
            await first.close()  # 业务回复已发出，但没有收到发送回执。
            second, _ = await server.logins.get()
            await client.ready.wait()
            assert first is not second and server.handshakes == 2
            await server.reply(second, old, {"message_id": 100})
            await second.send(help_frame)
            await second.send(frame(11, "/剑三 维护", age=86400))
            await second.send(frame(12, "/ 剑三 维护"))
            await second.send(frame(13, "/剑三 新闻"))
            ws, new = await server.actions.get()
            assert ws is second and new["echo"] != old["echo"]
            assert "重连后新闻" in new["params"]["message"][0]["data"]["text"]
            await server.reply(second, new, {"message_id": 101})
            await asyncio.gather(*bot._workers)
            assert calls == ["01-08"] and server.actions.empty()
        finally:
            await bot.stop()
        records = [json.loads(line) for line in
                   (tmp_path / "logs" / "jx3.jsonl").read_text(encoding="utf-8").splitlines()]
        assert [row["status"] for row in records if row["event"] == "sender"] == [
            "reply_ready", "result_unknown", "reply_ready", "call_success"]

    simulate(scenario)


def test_timeout_does_not_repeat_action(simulate):
    async def scenario(server, client, config):
        await client.start()
        await client.ready.wait()
        with pytest.raises(ActionTimeout):
            await client.call_action("send_private_msg", {}, timeout=0.05)
        ws, request = await server.actions.get()
        assert client.pending_count == 0
        await server.reply(ws, request, {"message_id": 111})
        await ws.pong()
        assert server.actions.empty() and client.connected

    simulate(scenario)


def test_account_change_on_reconnect_is_terminal(simulate, monkeypatch, message):
    monkeypatch.setattr(onebot, "retry_delay", lambda *_: 0.01)

    async def scenario(server, client, config):
        task = asyncio.create_task(client.run())
        ws, first = await server.logins.get()
        await server.reply(ws, first, {"user_id": 7701})
        await client.ready.wait()
        await ws.close()
        new_ws, second = await server.logins.get()
        await new_ws.send(json.dumps(message))
        await server.reply(new_ws, second, {"user_id": 7706})
        with pytest.raises(AuthenticationError):
            await task
        assert server.handshakes == 2 and server.actions.empty()
        assert not client.account_verified
        assert not [event async for event in client.events()]

    simulate(scenario, auto_login=False)


def test_auth_failure_stops_whole_bot(simulate, tmp_path):
    async def scenario(server, client, config):
        bot = IndependentBot(config, client=client, data_dir=tmp_path)
        with pytest.raises(AuthenticationError):
            await bot.run()
        assert server.actions.empty()
        assert not client.connected and not client.pending_count

    simulate(scenario, account=7707)


def test_clean_shutdown_during_normal_session(simulate, tmp_path):
    async def scenario(server, client, config):
        bot = IndependentBot(config, client=client, data_dir=tmp_path)
        await bot.start()
        await client.ready.wait()
        ws, _ = await server.logins.get()
        await bot.stop()
        await bot.stop()
        await ws.wait_closed()
        assert server.handshakes == 1 and server.actions.empty()
        assert not client.connected

    simulate(scenario)
