from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from jx3_bot.adapter import MessageDeduper, OneBotAdapter
from jx3_bot.commands import CommandContext, CommandDispatcher, CommandSpec, parse_command
from jx3_bot.config import ConfigError, parse_config
from jx3_bot.sender import Sender


def config():
    return parse_config({
        "onebot": {"url": "ws://127.0.0.1:3001/", "token_env": "JX3_TEST_TOKEN",
                   "instance": "qq-main", "expected_self_id": "7721"},
        "access": {"admin_ids": ["7723"], "allowed_group_ids": ["7731", "7732"],
                   "allowed_private_ids": ["7722"], "private_enabled": True,
                   "group_require_at": True},
        "jx3": {"default_server": "", "query_timeout_seconds": 8, "max_items": 5,
                "enable_file_logging": False, "enable_events": False,
                "enable_push": False, "enable_818": False,
                "enable_earthquake": False, "enable_fun": False,
                "enable_macro": False, "enable_builds": False,
                "enable_price_history": False},
    }, {"JX3_TEST_TOKEN": "secret-token"})


class Task2CoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        value = config()
        self.adapter = OneBotAdapter(self_id="7721", instance="qq-main",
                                     access=value.access, config=value.jx3)

    def event(self, **updates):
        value = {"post_type": "message", "self_id": 7721,
                 "message_type": "group", "group_id": 7731, "user_id": 7722,
                 "message_id": 1, "time": int(time.time()), "sender": {"role": "admin"},
                 "message": [{"type": "at", "data": {"qq": "7721"}},
                             {"type": "text", "data": {"text": " /剑三 新闻"}}]}
        value.update(updates)
        return value

    def test_replay_and_invalid_time_do_not_reserve_a_message_id(self):
        now = 1_800_000_000
        with patch("time.time", return_value=now):
            for timestamp in (now - 86400, now - 120, now + 121, now * 1000, None, True, str(now)):
                with self.subTest(timestamp=timestamp):
                    self.assertIsNone(self.adapter.adapt(self.event(time=timestamp)))
            missing = self.event()
            del missing["time"]
            self.assertIsNone(self.adapter.adapt(missing))
            self.assertIsNotNone(self.adapter.adapt(self.event(time=now - 119)))
            self.assertIsNone(self.adapter.adapt(self.event(time=now)))

    def test_prefix_must_be_one_complete_token(self):
        for text in ("/ jx3 新闻", "/\t剑三 新闻", "/\njx3 新闻", "jx3 新闻",
                     "/jx3新闻", "/剑三助手 新闻", "//jx3 新闻", "/", "普通聊天"):
            with self.subTest(text=text):
                self.assertIsNone(parse_command(text))
                group = self.event()
                group["message"][1]["data"]["text"] = text
                self.assertIsNone(self.adapter.adapt(group))
                self.assertIsNone(self.adapter.adapt(self.event(
                    message_type="private", message=group["message"][1:])))
        self.assertEqual(parse_command("  /JX3  ").subcommand, "帮助")
        self.assertEqual(parse_command(" /剑三   新闻").subcommand, "新闻")

    async def test_send_requires_ok_integer_zero_and_valid_message_id(self):
        client = AsyncMock()
        sender = Sender(client)
        ctx = CommandContext(user_id="7722")
        ok = {"status": "ok", "retcode": 0, "data": {"message_id": 7}}
        cases = [None, {}, ok | {"status": "failed"}, ok | {"retcode": 1},
                 ok | {"retcode": False}, ok | {"retcode": "0"}, ok | {"data": None},
                 ok | {"data": {}}]
        cases.extend(ok | {"data": {"message_id": value}}
                     for value in (False, True, " ", "", None, [], {}, 1.5, "invalid"))
        for response in cases:
            with self.subTest(response=response):
                client.call_action.return_value = response
                result = await sender.send(ctx, "测试")
                self.assertFalse(result.call_succeeded)
                self.assertIsNone(result.message_id)
        self.assertEqual(client.call_action.await_count, len(cases))
        for value in (-7, 7, "42", "-42"):
            with self.subTest(valid_id=value):
                client.call_action.return_value = ok | {"data": {"message_id": value}}
                result = await sender.send(ctx, "测试")
                self.assertTrue(result.call_succeeded)
                self.assertEqual(result.message_id, str(value))
                self.assertFalse(result.unknown)
                self.assertIsNone(result.delivered)

    def test_filters_chat_wrong_at_and_duplicate(self):
        self.assertIsNone(self.adapter.adapt(self.event(
            message=[{"type": "text", "data": {"text": "普通聊天"}}], message_id=2)))
        first = self.adapter.adapt(self.event(message_id=3))
        self.assertIsNotNone(first)
        self.assertEqual(first.command.subcommand, "新闻")
        self.assertTrue(first.context.is_group_admin)
        self.assertIsNone(self.adapter.adapt(self.event(message_id=3)))
        wrong = [{"type": "at", "data": {"qq": "999"}},
                 {"type": "text", "data": {"text": " /jx3 新闻"}}]
        self.assertIsNone(self.adapter.adapt(self.event(message=wrong, message_id=4)))

    def test_deduplication_is_scoped_to_identity_session_and_sender(self):
        def adapt(instance="qq-main", account=7721, **updates):
            adapter = OneBotAdapter(self_id=str(account), instance=instance,
                                    access=self.adapter.access, deduper=self.adapter.deduper)
            frame = self.event(self_id=account, **updates)
            frame["message"][0]["data"]["qq"] = str(account)
            if frame["message_type"] == "private":
                frame["message"] = frame["message"][1:]
            return adapter.adapt(frame)

        for invalid in (False, True, None, "", " ", [], "bad"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(adapt(message_id=invalid))
        self.assertIsNotNone(adapt())
        self.assertIsNone(adapt(message_id="1"))
        for change in ({"instance": "other"}, {"account": 7724}, {"group_id": 7732},
                       {"user_id": 7723}, {"message_type": "private"}, {"message_id": 2}):
            with self.subTest(change=change):
                self.assertIsNotNone(adapt(**change))
                self.assertIsNone(adapt(**change))

    def test_deduper_expires_from_first_observation_and_evicts_oldest(self):
        deduper = MessageDeduper(ttl_seconds=10, max_entries=16)
        with patch("jx3_bot.adapter.monotonic") as clock:
            clock.return_value = 0
            self.assertTrue(deduper.add_if_new("first"))
            clock.return_value = 9.99
            self.assertFalse(deduper.add_if_new("first"))
            clock.return_value = 10
            self.assertTrue(deduper.add_if_new("first"))
            for i in range(16):
                self.assertTrue(deduper.add_if_new(str(i)))
            self.assertFalse(deduper.add_if_new("0"))
            self.assertTrue(deduper.add_if_new("first"))
            self.assertTrue(deduper.add_if_new("0"))

    async def test_split_text_preserves_argument_spaces_and_requires_leading_at(self):
        frame = self.event()
        at = frame["message"][0]
        parts = [{"type": "text", "data": {"text": part}}
                 for part in (" /剑", "三 科举  天策 ", "  府 ")]
        self.assertIsNone(self.adapter.adapt(frame | {"message": [parts[0], at, *parts[1:]]}))
        incoming = self.adapter.adapt(frame | {"message": [at, *parts]})
        self.assertEqual(incoming.command.args, ("天策", "府"))
        self.assertEqual(incoming.command.raw_args, "天策   府")
        service = AsyncMock()
        service.query.return_value = "结果"
        reply = await CommandDispatcher(service).dispatch(incoming.command, incoming.context)
        self.assertEqual(reply, "结果")
        service.query.assert_awaited_once_with("科举", ["天策   府"], context=incoming.context)

    async def test_group_roles_never_grant_status_or_private_group_writes(self):
        service = Mock()
        service.status_snapshot.return_value = {}
        dispatcher = CommandDispatcher(service)
        write = AsyncMock(return_value="已修改")
        dispatcher.register(CommandSpec("改群设置", "测试", group_admin_only=True), write)
        cases = [({}, False), (None, False), ({"nickname": "owner", "card": "admin"}, False),
                 ({"role": "member"}, False), ({"role": "admin"}, True), ({"role": "owner"}, True)]
        for i, (sender, allowed) in enumerate(cases):
            with self.subTest(sender=sender):
                ctx = self.adapter.adapt(self.event(message_id=i + 1, sender=sender)).context
                self.assertEqual(ctx.is_group_admin, allowed)
                self.assertIn("仅机器人管理员", await dispatcher.status(ctx))
                write.reset_mock()
                await dispatcher.handle("/jx3 改群设置", ctx)
                self.assertEqual(write.await_count, int(allowed))
        service.status_snapshot.assert_not_called()
        admin = self.adapter.adapt(self.event(user_id=7723, sender={})).context
        self.assertIn("剑三助手状态", await dispatcher.status(admin))
        service.status_snapshot.assert_called_once()
        private = self.adapter.adapt(self.event(message_type="private", sender={"role": "owner"},
                                                message=self.event()["message"][1:])).context
        self.assertFalse(private.is_group_admin)
        write.reset_mock()
        self.assertIn("群聊", await dispatcher.handle("/jx3 改群设置 7731", private))
        write.assert_not_awaited()

    async def test_sender_limits_and_unknown_result_never_retried(self):
        ctx = CommandContext(user_id="7722", group_id="7731")
        client = AsyncMock()
        client.call_action.return_value = {"status": "ok", "retcode": 0, "data": {"message_id": 7}}
        sender = Sender(client)
        self.assertFalse((await sender.send(ctx, "  ")).attempted)
        client.call_action.assert_not_awaited()
        for size in (499, 500, 501):
            with self.subTest(size=size):
                result = await sender.send(ctx, "文" * size)
                self.assertTrue(result.call_succeeded)
                action, params = client.call_action.await_args.args
                self.assertEqual((action, params["group_id"]), ("send_group_msg", "7731"))
                segment, = params["message"]
                self.assertEqual(segment["type"], "text")
                text = segment["data"]["text"]
                self.assertEqual(len(text), min(size, 500))
                self.assertEqual(text.endswith("已截短"), size > 500)
        for error in (TimeoutError(), ConnectionError()):
            client.call_action.side_effect = error
            self.assertTrue((await sender.send(ctx, "测试")).unknown)
        self.assertEqual(client.call_action.await_count, 5)

    def test_config_does_not_expose_token(self):
        self.assertNotIn("secret-token", repr(config()))
        with self.assertRaises(ConfigError):
            parse_config({"onebot": {"url": "ws://127.0.0.1:3001/",
                                      "token_env": "JX3_TEST_TOKEN",
                                      "instance": "qq-main",
                                      "expected_self_id": "7721"},
                          "access": {"admin_ids": [], "allowed_group_ids": []},
                          "jx3": {}}, {})

    async def test_help_and_receipt(self):
        reply = await CommandDispatcher().handle("/jx3 帮助")
        self.assertIn("剑三助手帮助", reply)

        class Client:
            async def call_action(self, action, params, *, timeout=None):
                self.action = action
                return {"status": "ok", "retcode": 0,
                        "data": {"message_id": 7}}

        client = Client()
        result = await Sender(client).send(CommandContext(user_id="7722"), "hello")
        self.assertTrue(result.call_succeeded)
        self.assertEqual(client.action, "send_private_msg")


if __name__ == "__main__":
    unittest.main()
