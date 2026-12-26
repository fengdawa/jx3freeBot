"""游客事件订阅、去重、近期摘要和通知降级。

The manager consumes decoded WebSocket frames but never assumes a specific
WebSocket library.  A transport factory is optional and can be supplied by
the host.  Tests and offline replay use :meth:`handle_frame` directly.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import perf_counter
from typing import Any, Awaitable, Callable, Mapping

from .diagnostics import record, trace
from .server import ServerResolver
from .storage import SessionContext, StateStore, StoredEvent, Subscription

SHANGHAI = timezone(timedelta(hours=8))


EVENT_ACTIONS = {"2001", "2002", "2003", "2004", "2007"}
ACTION_ALIASES = {
    "2001": "2001", "开服": "2001", "开服报时": "2001",
    "2002": "2002", "资讯": "2002",
    "2003": "2003", "版本": "2003",
    "2004": "2004", "818": "2004", "贴吧818": "2004",
    "2007": "2007", "地震": "2007",
}
SERVER_TARGET_ACTIONS = {"2001", "2004"}


class EventError(RuntimeError):
    """Base event error."""


class EventValidationError(EventError):
    """Raised for an unsupported action or malformed detail object."""


class EventFeatureDisabled(EventError):
    """Raised when subscriptions are attempted while events are disabled."""


class EventPermissionDenied(EventError):
    """Raised when a non-admin attempts to change a group subscription."""


def canonical_action(value: Any) -> str | None:
    if value is None:
        return None
    return ACTION_ALIASES.get(str(value).strip().casefold())


def _clean_text(value: Any) -> str:
    value = "" if value is None else str(value)
    value = re.sub(r"<[^>]+>", "", value)
    value = re.sub(r"[\x00-\x1f\x7f]", "", value)
    return value.replace("@", "＠").strip()


def _number(value: Any) -> int | float | None:
    try:
        number = float(value)
        if number != number or number in (float("inf"), float("-inf")):
            return None
        return int(number) if number.is_integer() else number
    except (TypeError, ValueError):
        return None


def _timestamp(value: Any) -> datetime | None:
    """Parse a provider timestamp as an aware UTC datetime.

    Event retention and de-duplication use this canonical value.  Invalid or
    missing provider timestamps return ``None`` so required fields can be
    rejected and optional fields can fall back to receive time.
    """
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        seconds = float(value)
        if seconds <= 0 or seconds != seconds or seconds in (float("inf"), float("-inf")):
            return None
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    text = _clean_text(value)
    if not text:
        return None
    candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _time_text(value: Any) -> str:
    parsed = _timestamp(value)
    if parsed is not None:
        return parsed.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")
    return _clean_text(value) or "未知时间"


def _received_at(received_at: datetime | None) -> datetime:
    value = received_at or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _event_time(value: Any, received_at: datetime, *, required: bool = False) -> str:
    parsed = _timestamp(value)
    if parsed is None:
        if required:
            raise EventValidationError("事件时间无效")
        parsed = received_at
    return _iso(parsed)


@dataclass(frozen=True, slots=True)
class NormalizedEvent:
    action: str
    detail: Mapping[str, Any]
    event_id: str
    occurred_at: str
    summary: str
    server: str | None = None
    status: int | None = None


@dataclass(frozen=True, slots=True)
class EventDelivery:
    event: NormalizedEvent
    platform_id: str
    group_id: str
    target: str
    sent: bool
    reason: str | None = None


@dataclass(slots=True)
class EventIngestResult:
    accepted: bool
    action: str | None = None
    event_id: str | None = None
    deliveries: list[EventDelivery] = field(default_factory=list)
    invalidated_server_cache: bool = False
    error: str | None = None

    def __iter__(self):
        return iter(self.deliveries)

    def __len__(self) -> int:
        return len(self.deliveries)


def normalize_event(
    frame: Mapping[str, Any] | str,
    resolver: ServerResolver | None = None,
    received_at: datetime | None = None,
) -> NormalizedEvent:
    if isinstance(frame, str):
        try:
            frame = json.loads(frame)
        except json.JSONDecodeError as exc:
            raise EventValidationError("事件不是有效 JSON") from exc
    if not isinstance(frame, Mapping):
        raise EventValidationError("事件必须是对象")
    action = canonical_action(frame.get("action"))
    if action is None or action not in EVENT_ACTIONS:
        raise EventValidationError("不支持的游客事件")
    detail = frame.get("detail", frame.get("data"))
    if not isinstance(detail, Mapping):
        raise EventValidationError("事件 detail 必须是对象")
    detail = dict(detail)
    received = _received_at(received_at)

    if action == "2001":
        required = ("zone", "server", "status", "time")
        if any(key not in detail for key in required):
            raise EventValidationError("开服事件缺少字段")
        if not isinstance(detail["zone"], str) or not detail["zone"].strip():
            raise EventValidationError("开服事件 zone 类型错误")
        if not isinstance(detail["server"], str) or not detail["server"].strip():
            raise EventValidationError("开服事件 server 类型错误")
        if isinstance(detail["status"], bool) or not isinstance(detail["status"], (int, str)):
            raise EventValidationError("开服事件 status 类型错误")
        try:
            status = int(detail["status"])
        except (TypeError, ValueError) as exc:
            raise EventValidationError("开服事件 status 类型错误") from exc
        if status not in (0, 1):
            raise EventValidationError("开服事件 status 值错误")
        occurred_at = _event_time(detail.get("time"), received, required=True)
        raw_server = _clean_text(detail.get("server"))
        server = (resolver.normalize(raw_server) if resolver else raw_server) or raw_server
        event_id = f"2001:{_clean_text(detail.get('zone'))}:{raw_server}:{status}:{detail.get('time')}"
        summary = f"{raw_server} · {'开服' if status == 1 else '关服'} · {_time_text(detail.get('time'))}"
        return NormalizedEvent(action, detail, event_id, occurred_at, summary, server, status)

    if action == "2002":
        if not isinstance(detail.get("title"), str) or not isinstance(detail.get("url"), str):
            raise EventValidationError("资讯事件标题或地址类型错误")
        if not _clean_text(detail.get("title")) or not _clean_text(detail.get("url")):
            raise EventValidationError("资讯事件缺少标题或地址")
        url = _clean_text(detail.get("url"))
        event_id = f"2002:{url}"
        date = _clean_text(detail.get("date"))
        occurred_at = _event_time(date, received)
        summary = f"资讯 · {_clean_text(detail.get('title'))}" + (f" · {date}" if date else "")
        return NormalizedEvent(action, detail, event_id, occurred_at, summary)

    if action == "2003":
        if not isinstance(detail.get("new_version"), str) or not _clean_text(detail.get("new_version")):
            raise EventValidationError("版本事件缺少新版本号")
        now_version = _clean_text(detail.get("now_version")) or "未知版本"
        new_version = _clean_text(detail.get("new_version"))
        event_id = f"2003:{new_version}"
        package_num = _clean_text(detail.get("package_num"))
        package_size = _clean_text(detail.get("package_size"))
        suffix = ""
        if package_num or package_size:
            suffix = f" · {package_num} 包 {package_size}".rstrip()
        occurred_at = _event_time(detail.get("date"), received)
        return NormalizedEvent(action, detail, event_id, occurred_at,
                               f"版本更新 · {now_version} → {new_version}{suffix}")

    if action == "2004":
        if not isinstance(detail.get("title"), str):
            raise EventValidationError("818 事件标题类型错误")
        if not _clean_text(detail.get("title")):
            raise EventValidationError("818 事件缺少标题")
        if "server" in detail and detail["server"] is not None and not isinstance(detail["server"], str):
            raise EventValidationError("818 事件 server 类型错误")
        server_text = _clean_text(detail.get("server")) or "-"
        url = _clean_text(detail.get("url", detail.get("address", detail.get("id", ""))))
        # Article URL is the stable identity. Providers occasionally edit a
        # title after publishing and that must not create another delivery.
        event_id = (f"2004:{url}" if url
                    else f"2004:{server_text}:{_clean_text(detail.get('title'))}")
        summary = f"贴吧 818 · {_clean_text(detail.get('title'))}"
        occurred_at = _event_time(detail.get("date"), received)
        return NormalizedEvent(action, detail, event_id, occurred_at, summary,
                               ((resolver.normalize(server_text) if resolver else server_text) or server_text))

    # Magnitude is optional, while time and location are required for a useful
    # and de-duplicable event.  An empty object is rejected.
    event_time = detail.get("time")
    occurred_at = _event_time(event_time, received, required=True)
    location = _clean_text(detail.get("location"))
    if not location:
        raise EventValidationError("地震事件缺少时间或地点")
    magnitude = _number(detail.get("magnitude"))
    magnitude_text = str(magnitude) if magnitude is not None else "未知"
    event_id = f"2007:{event_time}:{location}"
    source = _clean_text(detail.get("source"))
    summary = f"地震信息 · {location} · M{magnitude_text} · {_time_text(event_time)}"
    if source:
        summary += f" · 来源 {source}"
    return NormalizedEvent(action, detail, event_id, occurred_at, summary)


def render_event(event: NormalizedEvent, max_length: int = 500) -> str:
    text = _clean_text(event.summary)
    if event.action == "2001":
        return text[:max_length]
    if event.action == "2004":
        source = _clean_text(event.detail.get("source"))
        if source:
            text = f"{text} · 来源 {source}"
        return text[:max_length]
    # Keep the address available to the caller while avoiding an entire raw
    # payload in a group message.
    url = _clean_text(event.detail.get("url", event.detail.get("address")))
    if url and len(text) + len(url) + 1 <= max_length:
        return f"{text}\n{url}"
    return text[:max_length]


class EventManager:
    """Manage one event connection for all subscribed groups."""

    def __init__(
        self,
        state: StateStore,
        *,
        resolver: ServerResolver | None = None,
        enable_events: bool = False,
        enable_push: bool = False,
        enable_818: bool = False,
        enable_earthquake: bool = False,
        push_callback: Callable[[str, str], Awaitable[None]] | None = None,
        transport_factory: Callable[[], Awaitable[Any]] | None = None,
        cache_invalidator: Callable[[str], Awaitable[None] | None] | None = None,
        retention_hours: int = 24,
    ) -> None:
        self.state = state
        self.resolver = resolver or ServerResolver()
        self.enable_events = enable_events
        self.enable_push = enable_push
        self.enable_818 = enable_818
        self.enable_earthquake = enable_earthquake
        self.push_callback = push_callback
        self.transport_factory = transport_factory
        self.cache_invalidator = cache_invalidator
        self.retention_hours = retention_hours
        self._connection_task: asyncio.Task[Any] | None = None
        self._transport: Any = None
        self._connection_count = 0
        self._stop_requested = False
        self._lifecycle_lock = asyncio.Lock()

    @property
    def connection_count(self) -> int:
        return self._connection_count

    @property
    def connected(self) -> bool:
        return self._connection_task is not None and not self._connection_task.done()

    @staticmethod
    def _check_group_admin(context: SessionContext) -> None:
        if context.conversation_type != "group" or not context.group_id:
            raise EventPermissionDenied("订阅只支持群会话")
        if not context.is_admin:
            raise EventPermissionDenied("只有当前群授权管理者可以修改订阅")

    def _normalize_target(self, action: str, target: str) -> str:
        target = target.strip()
        if action in SERVER_TARGET_ACTIONS:
            if not target:
                raise EventValidationError("该事件需要指定区服")
            normalized = self.resolver.normalize(target)
            if normalized is None:
                raise EventValidationError(f"无法识别区服：{target}")
            return normalized
        if target:
            raise EventValidationError("该事件不接受区服参数")
        return ""

    def _feature_allowed(self, action: str) -> bool:
        if not self.enable_events:
            return False
        if action == "2004" and not self.enable_818:
            return False
        if action == "2007" and not self.enable_earthquake:
            return False
        return True

    async def subscribe(self, context: SessionContext, action: str, target: str = "") -> Subscription:
        self._check_group_admin(context)
        canonical = canonical_action(action)
        if canonical is None:
            raise EventValidationError("未知事件类型")
        if not self._feature_allowed(canonical):
            raise EventFeatureDisabled("本实例尚未开放该事件")
        normalized_target = self._normalize_target(canonical, target)
        subscription = await self.state.upsert_subscription(
            context.platform_id, context.group_id or "", canonical, normalized_target, context.unified_msg_origin
        )
        record("subscription", "saved", action=canonical)
        await self.start()
        return subscription

    async def unsubscribe(self, context: SessionContext, action: str, target: str = "") -> bool:
        self._check_group_admin(context)
        canonical = canonical_action(action)
        if canonical is None:
            raise EventValidationError("未知事件类型")
        normalized_target = self._normalize_target(canonical, target)
        removed = await self.state.remove_subscription(context.platform_id, context.group_id or "", canonical, normalized_target)
        record("subscription", "removed" if removed else "absent", action=canonical)
        if not await self.has_subscriptions():
            await self.stop()
        return removed

    async def list_for_group(self, context: SessionContext) -> list[Subscription]:
        if context.conversation_type != "group" or not context.group_id:
            return []
        return await self.state.list_subscriptions(context.platform_id, context.group_id)

    async def has_subscriptions(self) -> bool:
        return bool(await self.state.all_subscriptions())

    async def recent(self, context: SessionContext, action: str | None = None) -> list[StoredEvent]:
        if context.conversation_type != "group" or not context.group_id:
            return []
        canonical = canonical_action(action) if action else None
        if action and canonical is None:
            return []
        since = (datetime.now(timezone.utc) - timedelta(hours=self.retention_hours)).isoformat(timespec="seconds")
        # Prune on reads as well as frame ingestion.  This makes an undated
        # event expire after 24 hours even when the stream is quiet.
        await self.state.prune_events(since)
        subscriptions = await self.state.list_subscriptions(context.platform_id, context.group_id)
        allowed = {(sub.action, sub.target) for sub in subscriptions if not canonical or sub.action == canonical}
        return [event for event in await self.state.list_recent_events(context.platform_id, context.group_id, canonical, since)
                if (event.action, event.target) in allowed]

    recent_events = recent

    async def handle_frame(self, frame: Mapping[str, Any] | str) -> EventIngestResult:
        with trace(fresh=True):
            started = perf_counter()
            try:
                result = await self._process_frame(frame)
            except Exception as exc:
                record("frame", "internal", level="ERROR", started=started, exc=exc)
                raise
            if result.accepted:
                record("frame", "accepted", action=result.action, started=started,
                       deliveries=len(result.deliveries), sent=sum(d.sent for d in result.deliveries),
                       invalidated=result.invalidated_server_cache)
            elif result.action:
                record("frame", "disabled", action=result.action, started=started)
            return result

    async def _process_frame(self, frame: Mapping[str, Any] | str) -> EventIngestResult:
        received_at = datetime.now(timezone.utc)
        try:
            event = normalize_event(frame, self.resolver, received_at)
        except EventError as exc:
            record("frame", "invalid", level="WARNING", exc=exc)
            return EventIngestResult(False, error=str(exc))
        if not self.enable_events:
            return EventIngestResult(False, event.action, event.event_id, error="事件功能已关闭")

        invalidated = False
        if event.action == "2001" and event.server and event.server != "-":
            invalidated = True
            if self.cache_invalidator:
                result = self.cache_invalidator(event.server)
                if asyncio.iscoroutine(result):
                    await result
        if event.action == "2001" and event.status != 1:
            return EventIngestResult(True, event.action, event.event_id, invalidated_server_cache=invalidated)
        if event.action == "2004" and not self.enable_818:
            return EventIngestResult(False, event.action, event.event_id, invalidated_server_cache=invalidated,
                                     error="818 事件功能已关闭")
        if event.action == "2007" and not self.enable_earthquake:
            return EventIngestResult(False, event.action, event.event_id, invalidated_server_cache=invalidated,
                                     error="地震事件功能已关闭")

        cutoff = (datetime.now(timezone.utc) - timedelta(hours=self.retention_hours)).isoformat(timespec="seconds")
        pruned = await self.state.prune_events(cutoff)
        if pruned:
            record("storage", "pruned", count=pruned)
        deliveries: list[EventDelivery] = []
        duplicates = 0
        for subscription in await self.state.all_subscriptions():
            if not subscription.enabled or subscription.action != event.action:
                continue
            if not self._matches(subscription, event):
                continue
            stored = StoredEvent(
                platform_id=subscription.platform_id, group_id=subscription.group_id,
                action=subscription.action, target=subscription.target, event_id=event.event_id,
                occurred_at=event.occurred_at, summary=event.summary, payload=event.detail,
                delivered=False, push_error=None,
            )
            if not await self.state.insert_event(stored):
                duplicates += 1
                continue  # same event for this subscription was already handled
            sent, reason = await self._push(subscription, event)
            await self.state.mark_event_delivery(
                subscription.platform_id, subscription.group_id, subscription.action, subscription.target,
                event.event_id, sent, reason,
            )
            deliveries.append(EventDelivery(event, subscription.platform_id, subscription.group_id,
                                            subscription.target, sent, reason))
        if duplicates:
            record("frame", "duplicate", action=event.action, count=duplicates)
        return EventIngestResult(True, event.action, event.event_id, deliveries, invalidated)

    async def ingest(self, frame: Mapping[str, Any] | str) -> EventIngestResult:
        """Alias used by replay tools and host adapters."""
        return await self.handle_frame(frame)

    @staticmethod
    def _matches(subscription: Subscription, event: NormalizedEvent) -> bool:
        if event.action not in SERVER_TARGET_ACTIONS:
            return not subscription.target
        if not subscription.target or event.server in (None, "", "-"):
            return False
        return subscription.target.casefold() == event.server.casefold()

    async def _push(self, subscription: Subscription, event: NormalizedEvent) -> tuple[bool, str | None]:
        if not self.enable_push:
            record("push", "disabled", action=event.action)
            return False, "主动通知未开启"
        if not subscription.push_enabled:
            record("push", "paused", action=event.action)
            return False, subscription.push_error or "该目标主动通知已暂停"
        if not self.push_callback or not subscription.msg_origin:
            record("push", "missing_target", action=event.action, level="WARNING")
            return False, "缺少可用的通知目标"
        started = perf_counter()
        try:
            await self.push_callback(subscription.msg_origin, render_event(event))
            record("push", "callback_ok", action=event.action, started=started)
            return True, None
        except Exception as exc:  # adapter errors must not stop the event stream
            record("push", "failed", action=event.action, level="ERROR", exc=exc, started=started)
            reason = f"通知失败：{type(exc).__name__}"
            await self.state.disable_push(subscription.platform_id, subscription.group_id,
                                          subscription.action, subscription.target, reason)
            return False, reason

    async def start(self) -> None:
        async with self._lifecycle_lock:
            if not self.enable_events or not await self.has_subscriptions() or not self.transport_factory:
                return
            if self._connection_task and not self._connection_task.done():
                return
            self._stop_requested = False
            # The long-lived listener inherits the log file, not the subscribing command's ID.
            with trace(fresh=True):
                self._connection_task = asyncio.create_task(self._run_connection())

    async def initialize(self) -> None:
        """Resume a persisted subscription stream after service startup."""
        await self.state.initialize()
        await self.start()

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            self._stop_requested = True
            task = self._connection_task
            self._connection_task = None
            if self._transport is not None and hasattr(self._transport, "close"):
                await self._close_transport()
            self._transport = None
            if task and task is not asyncio.current_task() and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            if task:
                record("connection", "stopped")

    async def _close_transport(self) -> None:
        try:
            result = self._transport.close()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            record("connection", "close_failed", level="WARNING", exc=exc)

    async def _run_connection(self) -> None:
        delay = 1.0
        while not self._stop_requested:
            try:
                self._connection_count += 1
                record("connection", "connecting", attempt=self._connection_count)
                created = self.transport_factory()  # type: ignore[misc]
                self._transport = await created if inspect.isawaitable(created) else created
                await self._consume_transport(self._transport)
                if not self._stop_requested:
                    record("connection", "eof", level="WARNING")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                record("connection", "failed", level="WARNING", exc=exc)
            finally:
                if self._transport is not None and hasattr(self._transport, "close"):
                    await self._close_transport()
                self._transport = None
            # A clean EOF is still a disconnect.  Waiting here prevents a
            # finite test stream or a server that closes immediately from
            # creating a hot reconnect loop.
            if not self._stop_requested:
                wait = min(delay + random.random(), 60.0)
                record("connection", "retry", delay_s=round(wait, 2))
                await asyncio.sleep(wait)
                delay = min(delay * 2, 60.0)

    async def _consume_transport(self, transport: Any) -> None:
        if hasattr(transport, "__aenter__"):
            async with transport as stream:
                await self._consume_stream(stream)
        else:
            await self._consume_stream(transport)

    async def _consume_stream(self, stream: Any) -> None:
        if hasattr(stream, "__aiter__"):
            record("connection", "connected")
            async for frame in stream:
                await self.handle_frame(frame)
        else:
            raise EventError("事件传输不支持异步迭代")

    async def terminate(self) -> None:
        await self.stop()
        # Keep summaries for inspection until their normal 24-hour retention
        # expires.  A subsequent subscription can still inspect the replay.


