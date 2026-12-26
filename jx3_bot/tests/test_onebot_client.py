from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1].parent))

from jx3_bot.config import parse_config
from jx3_bot.onebot import OneBotClient


class FakeSocket:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = []
        self.closed = False

    async def send(self, value):
        packet = json.loads(value)
        self.sent.append(packet)
        if packet["action"] == "get_login_info":
            data = {"user_id": 7721}
        else:
            data = {"message_id": 42}
        await self.incoming.put({"status": "ok", "retcode": 0,
                                "data": data, "echo": packet["echo"]})

    async def recv(self):
        return await self.incoming.get()

    async def close(self):
        self.closed = True
        await self.incoming.put(None)


def onebot_config():
    return parse_config({
        "onebot": {"url": "ws://test/", "token_env": "TOKEN",
                   "instance": "qq-main", "expected_self_id": "7721",
                   "action_timeout_seconds": 1, "queue_size": 8},
        "access": {"admin_ids": ["7721"], "allowed_group_ids": [],
                   "allowed_private_ids": ["7722"], "private_enabled": True,
                   "group_require_at": True},
        "jx3": {},
    }, {"TOKEN": "secret"})


class OneBotClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_and_action_receipts_use_distinct_echo(self):
        socket = FakeSocket()
        value = onebot_config()
        client = OneBotClient(value,
                              connect_factory=lambda url, headers: socket,
                              random_fn=lambda: 0)
        await client.start()
        for _ in range(20):
            if client.connected:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(client.connected)
        result = await client.call_action("send_private_msg", {"user_id": "7722"})
        self.assertEqual(result["data"]["message_id"], 42)
        self.assertEqual(socket.sent[0]["action"], "get_login_info")
        self.assertNotEqual(socket.sent[0]["echo"], socket.sent[1]["echo"])
        await client.stop()

    async def test_event_is_enqueued_and_stop_closes_socket(self):
        socket = FakeSocket()
        value = onebot_config()
        client = OneBotClient(value,
                              connect_factory=lambda url, headers: socket,
                              random_fn=lambda: 0)
        await client.start()
        for _ in range(20):
            if client.connected:
                break
            await asyncio.sleep(0.01)
        await socket.incoming.put({"post_type": "message", "self_id": 7721,
                                   "message_type": "private", "user_id": 7722,
                                   "message_id": 1,
                                   "message": [{"type": "text", "data": {"text": " /jx3 帮助"}}]})
        event = await asyncio.wait_for(client.event_queue.get(), timeout=1)
        self.assertEqual(event["post_type"], "message")
        await client.stop()
        self.assertTrue(socket.closed)


if __name__ == "__main__":
    unittest.main()
