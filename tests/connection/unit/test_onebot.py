"""只用内存队列，不启动服务、不调用外部接口。"""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import pytest

from jx3_bot import onebot
from jx3_bot.bot import IndependentBot
from jx3_bot.config import parse_config
from jx3_bot.onebot import ActionTimeout, AuthenticationError, ConnectionUnavailable, OneBotClient
from jx3_bot.providers.client import RequestClient


@pytest.fixture(scope="module")
def run():
    # Windows 的 asyncio 先初始化内部唤醒管道，测试本身始终处于网络禁用状态。
    with asyncio.Runner(debug=True) as runner:
        yield runner.run


class MemorySocket:
    def __init__(self):
        self.inbox = asyncio.Queue()
        self.sent = asyncio.Queue()

    async def send(self, payload):
        self.sent.put_nowait(json.loads(payload))

    async def close(self):
        pass

    async def recv(self):
        return await self.inbox.get()

    def emit(self, frame):
        self.inbox.put_nowait(json.dumps(frame))

    def reply(self, request, **overrides):
        self.emit({"echo": request["echo"], "status": "ok", "retcode": 0,
                   "data": {"user_id": 7701}} | overrides)


@pytest.fixture
def client(settings, env):
    settings["onebot"]["queue_size"] = 1
    return OneBotClient(parse_config(settings, env))


@asynccontextmanager
async def connected(client):
    socket = MemorySocket()

    async def open_socket(*args, **kwargs):
        return socket

    async with asyncio.timeout(3):
        with patch.object(onebot, "_DirectConnect", open_socket):
            service = asyncio.create_task(client.run())
            try:
                login = await socket.sent.get()
                assert login["action"] == "get_login_info"
                socket.reply(login)
                await client.ready.wait()
                yield socket
            finally:
                service.cancel()
                await asyncio.gather(service, return_exceptions=True)
    assert not client.ready.is_set()
    assert not client.pending_count


def test_retry_delay_backoff_and_cap():
    assert [onebot.retry_delay(n, lambda: 0) for n in range(8)] == [1, 2, 4, 8, 16, 32, 60, 60]
    assert 1 < onebot.retry_delay(0, lambda: 1) <= 1.25
    assert onebot.retry_delay(200) == 60


def test_transient_connection_failures_back_off_until_auth_rejection(run, settings, env):
    delays = []

    def connect(url, headers):
        if len(delays) == 8:
            raise AuthenticationError()
        raise ConnectionRefusedError()

    async def sleep(delay):
        delays.append(delay)

    async def scenario():
        client = OneBotClient(parse_config(settings, env), connect_factory=connect, random_fn=lambda: 0)
        with patch.object(onebot.asyncio, "sleep", sleep), pytest.raises(AuthenticationError):
            await client.run()
        assert delays == [1, 2, 4, 8, 16, 32, 60, 60]
        assert client.last_error == "AuthenticationError"
        assert not client.connected

    run(scenario())


def test_stopping_during_login_releases_socket_and_reader(run, settings, env):
    async def scenario():
        socket = MemorySocket()
        closed = asyncio.Event()
        socket.close = closed.set
        client = OneBotClient(parse_config(settings, env), connect_factory=lambda *_: socket)
        async with asyncio.timeout(2):
            await client.start()
            await socket.sent.get()
            await client.stop()
        assert closed.is_set()
        assert not client.account_verified and not client.pending_count
        assert not (asyncio.all_tasks() - {asyncio.current_task()})

    run(scenario())


def test_connection_without_access_policy_cannot_forward_messages(settings, env, message):
    client = OneBotClient(parse_config(settings, env).onebot)
    client._dispatch(message)
    assert client.event_queue.empty()


@pytest.mark.parametrize("bad_reply", [
    {"status": "failed"}, {"retcode": 1}, {"retcode": False}, {"data": None},
    {"data": {"user_id": "7706"}}, {"data": {"user_id": True}},
])
def test_login_must_match_before_message_delivery(client, run, message, bad_reply):
    async def scenario():
        socket = MemorySocket()
        async with asyncio.timeout(2):
            task = asyncio.create_task(client._session(socket))
            login = await socket.sent.get()
            socket.emit(message)
            socket.reply(login, echo="old")
            socket.reply(login, **bad_reply)
            with pytest.raises(AuthenticationError):
                await task
        assert not client.ready.is_set()
        assert client.event_queue.empty()
        with pytest.raises(ConnectionUnavailable):
            await client.call_action("send_msg", {})
    run(scenario())


def test_reversed_duplicate_and_unknown_replies(client, run, message):
    async def scenario():
        async with connected(client) as socket:
            tasks = [asyncio.create_task(client.call_action(action, {})) for action in ("a", "b")]
            a, b = await socket.sent.get(), await socket.sent.get()
            assert a["echo"] != b["echo"]
            socket.reply(a, echo=["bad"])
            socket.reply(a, echo="unknown")
            socket.emit(message | {"echo": a["echo"], "status": "ok", "retcode": 0})
            socket.reply(b, data="b")
            socket.reply(b, data="incorrect-duplicate")
            socket.reply(a, status="failed", retcode=42, data="a")
            replies = await asyncio.gather(*tasks)
            assert [r["data"] for r in replies] == ["a", "b"]
            assert replies[0]["retcode"] == 42
            assert client.event_queue.qsize() == 1
            assert client.pending_count == 0
        assert client.event_queue.get_nowait() is None
        client.event_queue.task_done()
    run(scenario())


def test_overload_and_bad_frames_do_not_block_receipts(client, run, message):
    async def scenario():
        async with connected(client) as socket:
            action = asyncio.create_task(client.call_action("get_status", {}))
            request = await socket.sent.get()
            for raw in ("[", "null", "[]", "true", b"\xff"):
                socket.inbox.put_nowait(raw)
            for value in ("text", None, [], [False], [{"type": "text", "data": []}]):
                socket.emit(message | {"message": value})
            socket.emit(message)
            socket.emit(message | {"message_id": 11})
            socket.reply(request)
            assert (await action)["status"] == "ok"
            assert client.dropped_events == 1
            assert client.event_queue.get_nowait() == message
            client.event_queue.task_done()
            await client.event_queue.join()
    run(scenario())


def test_slow_query_keeps_receipts_live_and_limits_workers(run, settings, env, message, tmp_path):
    async def scenario():
        socket = MemorySocket()
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_news(request):
            assert request.extensions["jx3_id"] == "01-08"
            started.set()
            await release.wait()
            return httpx.Response(200, json={"status": 200, "detail": [{"title": "延迟的新闻"}]})

        def emit(mid, command):
            socket.emit(message | {"time": int(time.time()), "message_id": mid,
                                   "message": [message["message"][0],
                                               {"type": "text", "data": {"text": command}}]})

        config = parse_config(settings, env)
        client = OneBotClient(config, connect_factory=lambda *_: socket)
        bot = IndependentBot(config, client=client, max_concurrency=2, data_dir=tmp_path,
                             request_client=RequestClient(transport=httpx.MockTransport(slow_news)))
        await bot.start()
        try:
            async with asyncio.timeout(4):
                socket.reply(await socket.sent.get())
                await client.ready.wait()
                emit(1, "/剑三 新闻")
                await started.wait()
                emit(2, "/jx3 帮助")
                help_action = await socket.sent.get()
                assert "帮助" in help_action["params"]["message"][0]["data"]["text"]
                emit(3, "/jx3 状态")
                # 读到这个回执时，第三帧已过接收循环。前两条业务仍占用所有名额。
                probe = asyncio.create_task(client.call_action("get_status"))
                request = await socket.sent.get()
                assert request["action"] == "get_status"
                socket.reply(request)
                await probe
                assert len(bot._workers) == 2 and client.pending_count == 1
                assert socket.sent.empty()
                socket.reply(help_action, data={"message_id": 20})
                status = await socket.sent.get()
                assert "剑三助手状态" in status["params"]["message"][0]["data"]["text"]
                socket.reply(status, data={"message_id": 30})
                release.set()
                news = await socket.sent.get()
                assert "延迟的新闻" in news["params"]["message"][0]["data"]["text"]
                socket.reply(news, data={"message_id": 10})
                await asyncio.gather(*bot._workers)
                assert socket.sent.empty() and not client.pending_count
        finally:
            release.set()
            await bot.stop()
        assert not bot._workers and not client.connected

    run(scenario())


def test_timeout_cancel_and_late_reply_are_not_replayed(client, run):
    async def scenario():
        async with connected(client) as socket:
            with pytest.raises(ActionTimeout):
                await client.call_action("send_private_msg", {}, timeout=0.02)
            old = await socket.sent.get()
            assert not client.pending_count and socket.sent.empty()
            cancelled = asyncio.create_task(client.call_action("send_group_msg", {}))
            other = await socket.sent.get()
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert not client.pending_count
            query = asyncio.create_task(client.call_action("get_status", {}))
            new = await socket.sent.get()
            socket.reply(old, data="stale")
            socket.reply(other, data="cancelled")
            socket.reply(new, data="fresh")
            assert (await query)["data"] == "fresh"
            assert socket.sent.empty()
    run(scenario())


def test_cancel_service_wakes_all_callers_and_no_second_reader(client, run):
    async def scenario():
        async with connected(client) as socket:
            with pytest.raises(RuntimeError):
                await client.run()
            calls = [asyncio.create_task(client.call_action("send_msg", {})) for _ in range(3)]
            for _ in calls:
                await socket.sent.get()
            assert client.pending_count == 3
        outcomes = await asyncio.gather(*calls, return_exceptions=True)
        assert all(isinstance(exc, ConnectionUnavailable) for exc in outcomes)
        assert not client.pending_count
        assert not (asyncio.all_tasks() - {asyncio.current_task()})
    run(scenario())
