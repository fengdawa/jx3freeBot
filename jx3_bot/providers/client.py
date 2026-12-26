"""Shared, asynchronous and credential-free request client (A2)."""

import asyncio
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from time import perf_counter
from typing import Any

import httpx

from ..cache import Clock, TTLCache, game_day, next_reset, shanghai_now
from ..diagnostics import error_reply, private_http, record, trace
from .a2 import validate
from .a2_fields import PayloadError
from .c2 import disabled_reason
from .routes import ROUTES, Route, build, host_for, ttl

CURSOR_TTL = timedelta(minutes=5)
MESSAGES = {
    "ok": "",
    "empty": "没有找到匹配的资料，请换个关键词再试。",
    "invalid": "查询参数不正确，请查看 /jx3 帮助。",
    "auth": "该来源当前需要授权，已停止查询。",
    "rate_limited": "来源繁忙，请稍后再试。",
    "timeout": "查询超时，请稍后再试。",
    "network": "暂时无法连接资料来源，请稍后再试。",
    "internal": "查询处理失败，请稍后再试。",
    "format": "资料格式有变化，暂时无法解析。",
    "upstream": "资料来源暂时不可用，请稍后再试。",
    "closed": "服务已停止，请稍后再试。",
    "disabled": "本实例尚未开放该查询。",
}


@dataclass(frozen=True, slots=True)
class Result:
    request_id: str
    status: str
    source: str
    fetched_at: datetime
    data: Any = None
    message: str = ""
    upstream_time: str | None = None
    next_cursor: str | None = None
    cached: bool = False
    http_status: int | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass(frozen=True)
class _Key:
    rid: str
    params: tuple[tuple[str, str], ...]
    day: date | None = None
    cursor_scope: tuple[str, ...] | None = None


def _retry_until(value: str | None, now: datetime) -> datetime:
    if value:
        try:
            if value.strip().isascii() and value.strip().isdigit():
                return now + timedelta(seconds=int(value))
            when = parsedate_to_datetime(value)
            if when.tzinfo is not None and when >= now:
                return when
        except (TypeError, ValueError, OverflowError):
            pass
    return now + timedelta(seconds=60)


class Query:
    """One user command, including dictionary lookups and any fallback."""

    def __init__(self, client: "RequestClient", user: tuple[str, str] | None,
                 session: tuple[str, ...] = ()):
        self.client = client
        self.user = user
        self.cursor_scope = (*user, *session) if user else None
        self.deadline = asyncio.get_running_loop().time() + client.timeout
        self.admitted = False

    async def request(self, request_id: str, params: Mapping | None = None, **kwargs) -> Result:
        with trace():
            started = perf_counter()
            rid = request_id if request_id in ROUTES else "unknown"
            try:
                result = await self.client._request(self, request_id, params, kwargs)
            except asyncio.CancelledError:
                record("request", "cancelled", route=rid, started=started)
                raise
            failure = result.status not in {"ok", "invalid", "empty", "disabled"}
            record("request", result.status, level="WARNING" if failure else "INFO", route=rid,
                   source=result.source, cached=result.cached, started=started,
                   http_status=None if result.cached else result.http_status)
            # A shared task may serve several commands. Attach the caller's ID
            # only after waiting, never to the shared result or the cache.
            return replace(result, message=error_reply(result.message)) if failure else result


class RequestClient:
    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Clock | None = None,
        timeout: float = 8,
        config: Mapping | None = None,
    ):
        self.clock = clock or shanghai_now
        self.timeout = min(8.0, max(0.001, float(timeout)))
        self.config = config if config is not None else {}
        self._http = httpx.AsyncClient(
            transport=transport, timeout=self.timeout, follow_redirects=False, trust_env=False
        )
        self._cache: TTLCache[_Key, Result] = TTLCache(self.clock)
        self._users: TTLCache[tuple[str, str], bool] = TTLCache(self.clock, 4096)
        self._cooldown: dict[str, datetime] = {}
        self._limits = defaultdict(lambda: asyncio.Semaphore(2))
        self._inflight: dict[_Key, asyncio.Task] = {}
        self._tasks: set[asyncio.Task] = set()
        self._sources = {}
        self._hits = 0
        self._coalesced = 0
        self._closed = False

    def query(self, platform_id: str, user_id: str, *, session: tuple[str, ...] = ()) -> Query:
        return Query(self, (str(platform_id), str(user_id)), session)

    async def request(self, request_id: str, params: Mapping | None = None, **kwargs) -> Result:
        """For internal lookups. User commands must use query() once per command."""
        return await Query(self, None).request(request_id, params, **kwargs)

    def stats(self) -> dict:
        return {"cache_entries": len(self._cache), "cache_hits": self._hits,
                "coalesced": self._coalesced, "sources": {k: dict(v) for k, v in self._sources.items()}}

    def invalidate(self, request_id: str, **params) -> None:
        route = build(request_id, params)
        key = self._key(route)
        self._cache.discard(key)
        # A pre-event fetch may still have waiters. Detach it so it cannot
        # repopulate the cache or serve a new request after the event.
        self._inflight.pop(key, None)
        record("cache", "invalidated", route=route.rid)

    def invalidate_server(self, server: str) -> None:
        for rid in ("01-04", "01-05"):
            self.invalidate(rid, server=server)

    def _key(self, route: Route, query: Query | None = None) -> _Key:
        day = game_day(self.clock()) if route.rid == "01-01" else None
        # Even a first-page result can contain a cursor. Scope its HTTP cache
        # and in-flight request, keeping other public data shared across users.
        scope = query.cursor_scope if route.rid == "03-01" and query else None
        return _Key(route.rid, tuple(sorted(route.values.items())), day, scope)

    def _error(self, rid: str, status: str, message: str = "") -> Result:
        source = host_for(rid) if rid in ROUTES else ""
        return Result(rid, status, source, self.clock(), message=message or MESSAGES[status])

    def _cooling(self, host: str) -> bool:
        until = self._cooldown.get(host)
        return until is not None and self.clock() < until

    async def _request(self, q: Query, rid: str, params: Mapping | None, kwargs: dict) -> Result:
        if self._closed:
            return self._error(rid, "closed")
        if rid not in ROUTES:
            return self._error(rid, "invalid")
        reason = disabled_reason(rid, self.config)
        if reason:
            return self._error(rid, "disabled", reason)
        try:
            if params is not None and (not isinstance(params, Mapping) or params.keys() & kwargs.keys()):
                return self._error(rid, "invalid")
            route = build(rid, {**(params or {}), **kwargs})
        except (TypeError, ValueError, KeyError):
            return self._error(rid, "invalid")
        if asyncio.get_running_loop().time() >= q.deadline:
            return self._error(rid, "timeout")

        key = self._key(route, q)
        cached = self._cache.get(key)
        if cached is not None:
            self._hits += 1
            return replace(cached, cached=True)
        if self._cooling(route.source):
            record("limit", "cooldown", route=rid)
            return self._error(rid, "rate_limited")
        task = self._inflight.get(key)
        if task is None:
            if q.user is not None and not q.admitted:
                if self._users.get(q.user):
                    record("limit", "user", route=rid)
                    return self._error(rid, "rate_limited", "查询太频繁，请间隔 3 秒再试。")
                self._users.put(q.user, True, self.clock() + timedelta(seconds=3))
                q.admitted = True
            deadline = q.deadline
            if rid in {"01-07", "01-08"}:
                # Reserve one quarter of the original budget for the official feed.
                deadline -= self.timeout / 4
            task = asyncio.create_task(self._fetch(route, key, deadline))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            if ttl(rid):
                self._inflight[key] = task
        else:
            self._coalesced += 1
            record("cache", "coalesced", route=rid)
        try:
            async with asyncio.timeout_at(q.deadline):
                # One cancelled waiter must not cancel another user's shared query.
                return await asyncio.shield(task)
        except TimeoutError:
            return self._error(rid, "timeout")

    async def _fetch(self, route: Route, key: _Key, deadline: float) -> Result:
        rid, host = route.rid, route.source
        try:
            try:
                async with asyncio.timeout_at(deadline):
                    async with self._limits[host]:
                        if self._cooling(host):
                            return self._error(rid, "rate_limited")
                        remaining = deadline - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            raise TimeoutError
                        result = await self._send(route, remaining)
            except (httpx.TimeoutException, TimeoutError):
                result = self._error(rid, "timeout")
            except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError, ConnectionError):
                result = self._error(rid, "network")
            except Exception as exc:
                record("transport", "internal", route=rid, level="ERROR", exc=exc)
                result = self._error(rid, "internal")

            if result.ok and key.day is not None:
                if key.day != game_day(result.fetched_at):
                    result = self._error(rid, "upstream", "已到游戏换日时间，请重新查询。")
                elif result.upstream_time and result.upstream_time != key.day.isoformat():
                    result = self._error(rid, "upstream", "游戏日历尚未更新，请稍后再试。")
            state = self._sources.setdefault(host, {})
            state["ok"] = result.ok
            state["status"] = result.status
            if result.ok:
                state["last_success"] = result.fetched_at.isoformat(timespec="seconds")
                if self._inflight.get(key) is asyncio.current_task():
                    if key.day is not None:
                        expires = next_reset(result.fetched_at)
                    elif result.next_cursor or "cursor" in route.values:
                        expires = result.fetched_at + CURSOR_TTL
                    else:
                        expires = result.fetched_at + timedelta(seconds=ttl(rid))
                    self._cache.put(key, result, expires)
            return result
        finally:
            if self._inflight.get(key) is asyncio.current_task():
                del self._inflight[key]

    async def _send(self, route: Route, remaining: float) -> Result:
        rid = route.rid
        record("request", "start", route=rid, source=route.source)
        with private_http():
            response = await self._http.request(
                "POST" if route.body else "GET",
                route.url,
                params=route.params,
                json=route.body,
                timeout=remaining,
                extensions={"jx3_id": rid},
            )
        try:
            if response.status_code == 429:
                raise PayloadError("rate_limited")
            if response.status_code in (401, 403):
                raise PayloadError("auth")
            if not response.is_success:
                raise PayloadError("upstream")
            data = validate(route, response.json())
        except PayloadError as exc:
            if exc.status == "rate_limited":
                now = self.clock()
                until = _retry_until(response.headers.get("Retry-After"), now)
                self._cooldown[route.source] = max(until, self._cooldown.get(route.source, now))
            elif exc.status == "format":
                record("schema", "format", route=rid, field=exc.field, exc=exc)
            message = "配方编号异常，请稍后再试（资料格式有变化）。" if exc.field == "recipe_id" else ""
            return replace(self._error(rid, exc.status, message), http_status=response.status_code)
        except (KeyError, ValueError, TypeError, IndexError, OverflowError, RecursionError) as exc:
            record("schema", "format", route=rid, exc=exc)
            return replace(self._error(rid, "format"), http_status=response.status_code)
        return Result(
            rid,
            "ok",
            route.source,
            self.clock(),
            data=data,
            http_status=response.status_code,
            upstream_time=data["detail"].get("date") if rid == "01-01" else None,
            next_cursor=data["data"]["next_cursor"] if rid == "03-01" else None,
        )

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()
        self._cache.clear()
        self._users.clear()
        await self._http.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()
