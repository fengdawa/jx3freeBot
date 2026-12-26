"""独立版机器人生命周期和消息处理。"""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, ExitStack
import os
from pathlib import Path
from typing import Any, Mapping

from .adapter import OneBotAdapter
from .commands import CommandContext, CommandDispatcher
from .config import Config, load_config
from .diagnostics import Diagnostics, record, trace
from .events import EventManager
from .onebot import AuthenticationError, OneBotClient
from .persistence import exclusive_state, platform_id
from .providers.client import RequestClient
from .providers.group2 import Group2Queries
from .providers.group3 import Group3Queries
from .storage import StateStore
from .sender import Sender
from .services import Jx3QueryService


class IndependentBot:
    def __init__(self, config: Config, *, client: OneBotClient | None = None,
                 service: Jx3QueryService | None = None,
                 request_client: RequestClient | None = None,
                 state: StateStore | None = None,
                 data_dir: Path | None = None,
                 diagnostics: Diagnostics | None = None,
                 event_manager: EventManager | None = None,
                 event_transport_factory: Any | None = None,
                 max_concurrency: int = 4) -> None:
        self.config = config
        self.diagnostics = diagnostics or Diagnostics(__import__("logging").getLogger("jx3_bot"))
        self.client = client or OneBotClient(config)
        if service is not None and request_client is not None:
            raise ValueError("请通过 service 或 request_client 提供一个客户端")
        self.request_client = service.client if service is not None else request_client or RequestClient(
            timeout=config.jx3.get("query_timeout_seconds", 8), config=config.jx3)
        self.service = service or Jx3QueryService(
            client=self.request_client,
            max_items=config.jx3.get("max_items", 5), max_chars=500)
        # Task 03 runs without an event source. Configuration alone must not
        # expose subscription commands when no C-stage integration is supplied.
        options = dict(config.jx3)
        if event_manager is None and event_transport_factory is None:
            for key in ("enable_events", "enable_push", "enable_818", "enable_earthquake"):
                options[key] = False
        self.dispatcher = CommandDispatcher(self.service, config=options, max_chars=500)
        self.data_dir = Path(data_dir or os.environ.get("JX3_DATA_DIR", "data")).resolve()
        self.state = state or StateStore(self.data_dir / "state.db")
        self._resources = AsyncExitStack()
        self.sender = Sender(self.client, max_chars=500,
                             timeout=config.onebot.action_timeout_seconds)

        async def push_event(origin: str, text: str) -> None:
            platform = platform_id(config.onebot.instance, config.onebot.expected_self_id)
            prefix = f"{platform}:group:"
            group_id = origin.removeprefix(prefix)
            if (not origin.startswith(prefix) or group_id not in config.access.allowed_group_ids
                    or not self.client.connected):
                raise RuntimeError("目标并非当前账号已授权的群会话")
            context = CommandContext(platform=platform, session_id=origin,
                                     user_id="", group_id=group_id)
            result = await self.sender.send(context, text)
            if not result.call_succeeded:
                raise RuntimeError(result.reason or "OneBot 群消息发送失败")

        self.events = event_manager or EventManager(
            self.state,
            enable_events=options.get("enable_events", False),
            enable_push=options.get("enable_push", False),
            enable_818=options.get("enable_818", False),
            enable_earthquake=options.get("enable_earthquake", False),
            push_callback=push_event,
            transport_factory=event_transport_factory,
        )
        self.service.event_manager = self.events
        self.group2 = Group2Queries(self.request_client)
        self.group3 = Group3Queries(self.request_client, self.state,
                                    default_server=config.jx3.get("default_server"),
                                    event_manager=self.events)
        self.service.servers = self.group3
        self.group2.register(self.dispatcher)
        self.group3.register(self.dispatcher)
        self.adapter = OneBotAdapter(self_id=config.onebot.expected_self_id,
                                     instance=config.onebot.instance,
                                     access=config.access, config=options)
        self._processor: asyncio.Task[None] | None = None
        self._workers: set[asyncio.Task[None]] = set()
        self._concurrency = max(1, int(max_concurrency))
        self._semaphore = asyncio.Semaphore(self._concurrency)
        self._stopping = False
        # 后注册的资源先关闭。初始化或关闭中途失败也要释放数据库、日志和目录锁。
        self._locks = ExitStack()
        self._resources.callback(self._locks.close)
        self._resources.callback(self.diagnostics.close)
        self._resources.push_async_callback(self.state.close)
        self._resources.push_async_callback(self.service.aclose)
        self._resources.push_async_callback(self.client.stop)
        self._resources.push_async_callback(self.group3.close)
        self._resources.callback(self.group2.clear)

    @classmethod
    def from_file(cls, path: str | Path) -> "IndependentBot":
        return cls(load_config(Path(path)))

    async def start(self) -> None:
        if self._processor and not self._processor.done():
            return
        if self._stopping:
            raise RuntimeError("重启请创建新服务实例")
        try:
            if self.state.path != ":memory:":
                directory = Path(self.state.path).parent
                self._locks.enter_context(exclusive_state(directory))
                if self.config.jx3.get("enable_file_logging", True) and self.diagnostics.file is None:
                    self.diagnostics.open(directory)
            await self.group3.initialize()
            await self.client.start()
        except BaseException:
            self._stopping = True
            await self._resources.aclose()
            raise
        self._processor = asyncio.create_task(self._process_events(), name="jx3-bot-events")
        record("bot", "started")

    async def stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        processor, self._processor = self._processor, None
        if processor and not processor.done():
            processor.cancel()
            await asyncio.gather(processor, return_exceptions=True)
        try:
            # 先停止消费，保留回执通道供在途指令完成。超时后取消，绝不重发。
            if self._workers:
                _, pending = await asyncio.wait(self._workers, timeout=5)
                for worker in pending:
                    worker.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            record("bot", "stopped")
        finally:
            await self._resources.aclose()

    async def run(self) -> None:
        await self.start()
        try:
            # 连接校验失败时事件流会终止，不能留下一个永远等待的服务。
            await self._processor
            if self.client.last_error == "AuthenticationError":
                raise AuthenticationError("OneBot 鉴权失败或账号不匹配")
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        finally:
            await self.stop()

    async def process_event(self, event: Mapping[str, Any]) -> None:
        incoming = self.adapter.adapt(event)
        if incoming is None:
            return
        self.service.qq_connected = self.client.connected
        self.service.set_event_connected(self.events.connected)
        async with self._semaphore:
            with trace(self.diagnostics, fresh=True):
                reply = await self.dispatcher.dispatch(incoming.command, incoming.context)
                if reply:
                    await self.sender.send(incoming.context, reply)

    async def _process_events(self) -> None:
        try:
            async for event in self.client.events():
                if len(self._workers) >= self._concurrency:
                    await asyncio.wait(self._workers, return_when=asyncio.FIRST_COMPLETED)
                if self._stopping:
                    break
                task = asyncio.create_task(self.process_event(event), name="jx3-bot-command")
                self._workers.add(task)
                task.add_done_callback(self._workers.discard)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            record("bot", "event_loop_failed", level="ERROR", exc=exc)


def run_from_config(path: str | Path) -> None:
    bot = IndependentBot.from_file(path)
    asyncio.run(bot.run())
