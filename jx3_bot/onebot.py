"""LLBot OneBot v11 正向 WebSocket 客户端。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import inspect
import json
import random
import logging
import re
from typing import Any, AsyncIterator, Callable, Mapping
from uuid import uuid4

try:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
except ImportError:  # 离线单元测试可通过 connect_factory 运行
    connect = None

    class ConnectionClosed(Exception):
        pass

    class InvalidHandshake(Exception):
        pass

    class InvalidStatus(Exception):
        pass

from .config import Access, Config, OneBotConfig, account_id
from .diagnostics import record


class OneBotError(RuntimeError):
    pass


class AuthenticationError(OneBotError):
    pass


class ConnectionUnavailable(OneBotError):
    pass


def normalize_message_id(value: object) -> str | None:
    """OneBot 消息号是有符号整数，也兼容十进制字符串。布尔值不是消息号。"""
    if type(value) is int:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"0|-?[1-9][0-9]*", value):
        return value
    return None


@dataclass(frozen=True, slots=True)
class ActionResult:
    response: Mapping[str, Any]

    @property
    def ok(self) -> bool:
        code = self.response.get("retcode")
        return self.response.get("status") == "ok" and type(code) is int and code == 0

    @property
    def message_id(self) -> str | None:
        value = self.response.get("data")
        if isinstance(value, Mapping):
            return normalize_message_id(value.get("message_id"))
        return None


class ActionTimeout(TimeoutError):
    """动作结果未知，调用方不得自动重发。"""


# websockets 的调试日志会包含握手头和消息正文。禁用协议原文，保留业务诊断。
_wire_log = logging.Logger("jx3_bot.wire")
_wire_log.addHandler(logging.NullHandler())
_wire_log.propagate = False


class _DirectConnect(connect if connect is not None else object):
    def process_redirect(self, exc: Exception) -> Exception:
        # 固定目标，不随重定向转发令牌。
        return exc


def retry_delay(attempt: int, random_fn: Callable[[], float] = random.random) -> float:
    base = 2 ** min(attempt, 6)
    return min(60.0, base + random_fn() * min(base * 0.25, 3.0))


def _frame(raw: Any) -> dict | None:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


class OneBotClient:
    """正向连接。单一读取协程按 echo 分发回执，队列满时不阻塞接收。"""

    def __init__(self, config: Config | OneBotConfig, *, access: Access | None = None,
                 event_queue_size: int | None = None, connect_factory: Callable[..., Any] | None = None,
                 random_fn: Callable[[], float] | None = None) -> None:
        self.config = config.onebot if isinstance(config, Config) else config
        self.access = config.access if isinstance(config, Config) else access
        self._connect_factory = connect_factory
        self._random = random_fn or random.random
        size = event_queue_size if event_queue_size is not None else self.config.queue_size
        if size <= 0:
            raise ValueError("onebot.queue_size")
        self.event_queue: asyncio.Queue[dict | None] = asyncio.Queue(size)
        self._pending: dict[str, asyncio.Future[dict | None]] = {}
        self._send_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._ws: Any = None
        self.ready = asyncio.Event()
        self._closed = False
        self._last_error = ""
        self.dropped_events = 0

    @property
    def connected(self) -> bool:
        return self.ready.is_set()

    @property
    def account_verified(self) -> bool:
        return self.connected

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._closed = False
        self._reset()
        self._task = asyncio.create_task(self._background(), name="jx3-onebot-connection")

    async def _background(self) -> None:
        try:
            await self.run()
        except AuthenticationError:
            # run 已记录告警。后台模式由 last_error 向宿主报告。
            pass

    async def stop(self) -> None:
        task = self._task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._closed = True
        self._reset()
        self.event_queue.put_nowait(None)

    async def events(self) -> AsyncIterator[dict]:
        while not self._closed:
            event = await self.event_queue.get()
            try:
                if event is None:
                    return
                yield event
            finally:
                self.event_queue.task_done()

    async def call_action(self, action: str, params: Mapping[str, Any] | None = None,
                          *, timeout: float | None = None) -> dict:
        """只发送一次。回执代表调用结果，超时和断线不自动重试。"""
        ws = self._ws
        if not self.connected or ws is None:
            raise ConnectionUnavailable("OneBot 尚未完成账号校验")
        echo = uuid4().hex
        payload = json.dumps({"action": action, "params": dict(params or {}), "echo": echo})
        waiter = asyncio.get_running_loop().create_future()
        self._pending[echo] = waiter
        try:
            limit = self.config.action_timeout_seconds if timeout is None else timeout
            async with asyncio.timeout(limit):
                async with self._send_lock:
                    if self._ws is not ws or not self.connected:
                        raise ConnectionUnavailable("连接已断开")
                    await ws.send(payload)
                response = await waiter
                if response is None:
                    raise ConnectionUnavailable("连接已断开")
                return response
        except TimeoutError:
            record("onebot", "action_timeout", level="WARNING")
            raise ActionTimeout() from None
        except (ConnectionClosed, OSError):
            raise ConnectionUnavailable("动作结果未知") from None
        finally:
            self._pending.pop(echo, None)

    def _dispatch(self, packet: dict) -> None:
        if "post_type" not in packet:
            echo = packet.get("echo")
            if isinstance(echo, str) and "status" in packet and "retcode" in packet:
                waiter = self._pending.get(echo)
                if waiter is not None and not waiter.done():
                    waiter.set_result(packet)
            return
        # 仅提供连接参数时允许验证连接和动作，缺少访问策略不能接收业务消息。
        if self.access is None or not self.access.allows(packet, self.config.expected_self_id):
            return
        segments = packet.get("message")
        if not isinstance(segments, list) or not segments or not all(
            isinstance(seg, dict) and isinstance(seg.get("type"), str)
            and isinstance(seg.get("data"), dict) for seg in segments
        ):
            return
        try:
            self.event_queue.put_nowait(packet)
        except asyncio.QueueFull:
            self.dropped_events += 1
            record("onebot", "event_queue_full", level="WARNING")

    async def _session(self, ws: Any) -> None:
        # 登录和常规读帧在同一协程完成。登录回执之前的事件全部丢弃。
        echo = uuid4().hex
        async with asyncio.timeout(self.config.action_timeout_seconds):
            await ws.send(json.dumps({"action": "get_login_info", "params": {}, "echo": echo}))
            while True:
                raw = await ws.recv()
                if raw is None:
                    raise ConnectionUnavailable("连接已断开")
                reply = _frame(raw)
                if not reply or "post_type" in reply or reply.get("echo") != echo:
                    continue
                data = reply.get("data")
                if (reply.get("status") != "ok" or type(reply.get("retcode")) is not int
                        or reply["retcode"] != 0 or not isinstance(data, Mapping)
                        or account_id(data.get("user_id")) != self.config.expected_self_id):
                    raise AuthenticationError("OneBot 账号校验失败")
                break
        self._ws = ws
        self.ready.set()
        self._last_error = ""
        record("onebot", "connected")
        while True:
            raw = await ws.recv()
            if raw is None:
                raise ConnectionUnavailable("连接已断开")
            packet = _frame(raw)
            if packet is not None:
                self._dispatch(packet)

    def _reset(self) -> None:
        self.ready.clear()
        self._ws = None
        for waiter in self._pending.values():
            if not waiter.done():
                waiter.set_result(None)
        self._pending.clear()
        # 旧连接积压的消息不带入新会话。
        while not self.event_queue.empty():
            self.event_queue.get_nowait()
            self.event_queue.task_done()

    async def _connect(self) -> Any:
        headers = {"Authorization": f"Bearer {self.config.token}"}
        if self._connect_factory is not None:
            value = self._connect_factory(self.config.url, headers)
            return await value if inspect.isawaitable(value) else value
        if connect is None:
            raise ConnectionUnavailable("缺少 websockets 依赖")
        return await _DirectConnect(
            self.config.url, additional_headers=headers, proxy=None, logger=_wire_log,
            open_timeout=self.config.action_timeout_seconds, close_timeout=2,
        )

    async def run(self) -> None:
        """前台运行，连接失败退避重试，鉴权失败立即告警并退出。"""
        current = asyncio.current_task()
        if self._task and self._task is not current and not self._task.done():
            raise RuntimeError("OneBot 读取循环已启动")
        self._task = current
        self._closed = False
        attempt = 0
        try:
            while True:
                try:
                    ws = await self._connect()
                    try:
                        await self._session(ws)
                    finally:
                        if self.connected:
                            attempt = 0
                        self._reset()
                        try:
                            result = ws.close()
                            if inspect.isawaitable(result):
                                await result
                        except (OSError, ConnectionClosed):
                            pass
                except InvalidStatus as exc:
                    if 300 <= exc.response.status_code < 500 and exc.response.status_code != 429:
                        raise AuthenticationError("OneBot 握手被拒") from None
                except ConnectionClosed as exc:
                    if exc.rcvd and exc.rcvd.code in (1008, 4001, 4003, 4401, 4403):
                        raise AuthenticationError("OneBot 连接被拒") from None
                except (OSError, InvalidHandshake, ConnectionUnavailable):
                    pass
                self._last_error = "ConnectionUnavailable"
                delay = retry_delay(attempt, self._random)
                record("onebot", "disconnected", level="WARNING", delay_s=round(delay, 2))
                attempt += 1
                await asyncio.sleep(delay)
        except AuthenticationError:
            self._last_error = "AuthenticationError"
            record("onebot", "authentication_failed", level="ERROR")
            raise
        finally:
            self._closed = True
            self._task = None
            self._reset()
            self.event_queue.put_nowait(None)
