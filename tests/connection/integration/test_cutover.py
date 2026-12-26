"""Q01、Q02、Q04、Q06、Q08。回环 OneBot 与真实文件，不访问 QQ 或游戏接口。"""

import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import secrets
import sqlite3
import time

import httpx
import pytest

from jx3_bot.bot import IndependentBot
from jx3_bot.cache import SHANGHAI
from jx3_bot.config import ConfigError, load_config, parse_config
from jx3_bot.migration import backup, migrate, restore
from jx3_bot.persistence import StateBusy, exclusive_state
from jx3_bot.providers.client import RequestClient
from jx3_bot.storage import SessionContext, StateStore, StorageError

from .mock_onebot import MockOneBot


@pytest.mark.parametrize("feature", ["events", "push", "818", "earthquake"])
def test_stage_b_rejects_event_switches(tmp_path, monkeypatch, feature):
    monkeypatch.setattr("jx3_bot.config.RELEASE_STAGE", "B")
    monkeypatch.setenv("JX3_ONEBOT_TOKEN", secrets.token_hex(16))
    sample = Path(__file__).resolve().parents[3] / "jx3_bot/config.example.toml"
    content = sample.read_text(encoding="utf-8").replace("<机器人账号>", "7701")
    content = content.replace("<管理员账号>", "7702")
    path = tmp_path / "config.toml"
    path.write_text(content.replace(f"enable_{feature} = false", f"enable_{feature} = true"), encoding="utf-8")
    with pytest.raises(ConfigError, match=f"jx3.enable_{feature}"):
        load_config(path)


def test_failed_start_releases_lock_and_closes_sqlite(tmp_path, settings, env):
    async def scenario():
        class FailedClient:
            async def start(self):
                raise ConnectionError

            async def stop(self):
                raise RuntimeError("stop stub")

        config = parse_config(settings, env)
        bot = IndependentBot(config, client=FailedClient(), data_dir=tmp_path)
        with pytest.raises(RuntimeError, match="stop stub"):
            await bot.start()
        assert bot.diagnostics.file is None
        assert (await bot.request_client.request("01-01")).status == "closed"
        with exclusive_state(tmp_path):
            with pytest.raises(StorageError):
                await bot.state.get_personal_server(SessionContext("any", "any"))

    asyncio.run(scenario())


def test_rehearse_cutover_and_recovery(tmp_path):
    token = secrets.token_hex(16)
    config = parse_config({
        "onebot": {"url": "ws://127.0.0.1:3001/", "instance": "blue",
                   "expected_self_id": "7701", "token_env": "TEST_TOKEN"},
        "access": {"admin_ids": ["7702"], "allowed_group_ids": ["7703", "7704"],
                   "allowed_private_ids": ["7702", "7705"]},
        "jx3": {"default_server": "蝶恋花"},
    }, {"TEST_TOKEN": token})
    directory = tmp_path / "cutover"
    source = tmp_path / "original.db"
    previous = tmp_path / "before.db"
    updated = tmp_path / "delta.db"
    mapping = tmp_path / "mapping.toml"
    mapping.write_text('source_platform="legacy"\nsource_self_id="7701"\ntarget_instance="blue"\n'
                       '[groups]\nga="7703"\ngb="7704"\n[users]\nu="7705"\n', encoding="utf-8")
    now = datetime(2026, 12, 26, 10, tzinfo=SHANGHAI)
    message_id = 0
    requests = []

    async def answer(request):
        rid = request.extensions["jx3_id"]
        requests.append(rid)
        detail = {
            "01-08": [{"title": "群内新闻样本", "date": "今天"}],
            "01-03": [{"server": "乾坤一掷", "aliases": ["华乾"]}],
            "01-01": {"date": "2026-12-26", "war": "大战测试", "weekly": {"raid": ["演练"]}},
            "01-04": [{"server": "乾坤一掷", "status": 1}],
        }[rid]
        return httpx.Response(200, json={"status": 200, "detail": detail})

    @asynccontextmanager
    async def running(server, data):
        live = replace(config, onebot=replace(config.onebot, url=server.url))
        cli = RequestClient(clock=lambda: now, transport=httpx.MockTransport(answer))
        bot = IndependentBot(live, request_client=cli, data_dir=data)
        ws = None
        await bot.start()
        try:
            await bot.client.ready.wait()
            ws, _ = await server.logins.get()
            assert len(server.server.connections) == 1
            assert len(bot.dispatcher.specs) == 44 and "订阅" not in bot.dispatcher.specs

            async def send(command, group=7703, user=7705, role="member", repeat=False):
                nonlocal message_id, now
                message_id += 1
                now += timedelta(seconds=4)
                msg = [{"type": "text", "data": {"text": command}}]
                if group:
                    msg.insert(0, {"type": "at", "data": {"qq": "7701"}})
                frame = {"post_type": "message", "message_type": "group" if group else "private",
                         "self_id": 7701, "time": int(time.time()), "user_id": user, "group_id": group,
                         "message_id": message_id, "message": msg, "sender": {"role": role}}
                if repeat:
                    for change in ({"user_id": 7701}, {"message": msg[1:]},
                                   {"message": [{"type": "at", "data": {"qq": "1"}}, *msg[1:]]},
                                   {"message": [{"type": "text", "data": {"text": "普通聊天"}}]}):
                        await ws.send(json.dumps(frame | change))
                    await ws.send(json.dumps(frame))
                await ws.send(json.dumps(frame))
                connection, action = await asyncio.wait_for(server.actions.get(), 3)
                assert connection is ws
                assert action["action"] == ("send_group_msg" if group else "send_private_msg")
                params = action["params"]
                assert str(params["group_id" if group else "user_id"]) == str(group or user)
                segment, = params["message"]
                assert segment["type"] == "text"
                await server.reply(ws, action, {"message_id": message_id})
                return segment["data"]["text"]

            yield send
        finally:
            await bot.stop()
            if ws is not None:
                await ws.wait_closed()
            assert not bot.client.pending_count and not bot._workers
            assert not server.server.connections and server.actions.empty()

    async def exercise():
        # 停写后用旧平台标识构建源数据。先演练，再从最后一次快照导入新目录。
        legacy = SessionContext("legacy", "u", "group", group_id="ga", is_admin=True)
        async with StateStore(source) as state:
            await state.set_group_server(legacy, "长安城")
        snapshot = backup(source, previous)
        await migrate(previous, tmp_path / "rehearsal", config, mapping)
        async with StateStore(source) as state:
            await state.set_group_server(legacy, "剑胆琴心")
        final = tmp_path / "final.db"
        final_stats = backup(source, final)
        report = await migrate(final, directory, config, mapping)
        assert report["group_preferences"]["imported"] == 1
        baseline = backup(directory / "state.db", tmp_path / "baseline.db")

        async with MockOneBot(token) as server:
            async with running(server, directory) as send:
                duplicate = IndependentBot(config, data_dir=directory)
                with pytest.raises(StateBusy):
                    await duplicate.start()
                assert server.handshakes == 1
                assert "帮助" in await send("/jx3 帮助", None)
                assert "帮助" in await send("/剑三 帮助", None)
                assert not requests
                assert "群内新闻样本" in await send("/剑三 新闻", repeat=True)
                assert requests == ["01-08"]
                assert "大战" in await send("/jx3 日常")
                assert "剑胆琴心" in await send("/jx3 我的区服")
                assert "蝶恋花" in await send("/jx3 我的区服", 7704)
                assert "管理员" in await send("/jx3 状态", role="owner")
                assert "管理员" in await send("/jx3 状态")
                assert "管理员" not in await send("/jx3 状态", user=7702)
                before = len(requests)
                assert "管理" in await send("/jx3 设群服 长安")
                assert "管理" in await send("/jx3 清除群服")
                assert "群聊" in await send("/jx3 设群服 长安", None, user=7702)
                assert len(requests) == before
                assert "剑胆琴心" in await send("/jx3 我的区服")
                assert "长安城" in await send("/jx3 设群服 长安", role="owner")
                assert "唯我独尊" in await send("/jx3 设群服 唯我", 7704, role="admin")
                assert "双梦镇" in await send("/jx3 设区服 双梦")
                assert "梦江南" in await send("/jx3 设区服 梦江南", 7704)
                assert "幽月轮" in await send("/jx3 设区服 幽月轮", None)
                assert "乾坤一掷" in await send("/jx3 开服 华乾")
            async with running(server, directory) as send:
                assert "双梦镇" in await send("/jx3 我的区服")
                assert "梦江南" in await send("/jx3 我的区服", 7704)
                assert "幽月轮" in await send("/jx3 我的区服", None)
                assert "长安城" in await send("/jx3 我的区服", user=7702)
                assert "唯我独尊" in await send("/jx3 我的区服", 7704, user=7702)
            backup(directory / "state.db", updated)
            with closing(sqlite3.connect(updated)) as db:
                assert db.execute("SELECT COUNT(*) FROM personal_preferences").fetchone() == (3,)
            rollback = tmp_path / "rollback"
            restore(tmp_path / "baseline.db", baseline["sha256"], rollback)
            async with running(server, rollback) as send:
                assert "剑胆琴心" in await send("/jx3 我的区服")
                assert "帮助" in await send("/jx3 帮助", None)
                assert "群内新闻样本" in await send("/剑三 新闻")
            assert server.handshakes == 3
        for src, info, name, expected in [(previous, snapshot, "trial", "长安城"),
                                          (final, final_stats, "old", "剑胆琴心")]:
            restore(src, info["sha256"], tmp_path / name)
            async with StateStore(tmp_path / name / "state.db") as state:
                assert await state.get_group_server(legacy) == expected
        logs = (directory / "logs" / "jx3.jsonl").read_text(encoding="utf-8")
        assert all(v not in logs for v in (token, "7701", "7703", "7705", "双梦", "群内新闻样本"))
        assert "call_success" in logs

    asyncio.run(asyncio.wait_for(exercise(), 25))
