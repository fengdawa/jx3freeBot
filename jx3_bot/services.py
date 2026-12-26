"""资讯、循环和官网。所有请求（包括备用栏目）使用同一个 RequestClient。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, TYPE_CHECKING

import httpx

from . import __version__
from .cache import SHANGHAI
from .diagnostics import record, trace
from .providers.client import Query, RequestClient
from .render import clean_text, render_query, render_rows, truncate

if TYPE_CHECKING:
    from .commands import CommandContext
    from .providers.group3 import Group3Queries


@dataclass
class QueryResult:
    ok: bool
    text: str
    source: str = ""
    fetched_at: str = ""
    status_code: int | None = None
    route: str = ""
    payload: Any = None
    cached: bool = False
    # 只有网络失败或超时允许切换到 06-01/06-02 官网栏目。
    fallback_allowed: bool = False
    error: str = ""


@dataclass(frozen=True)
class Route:
    name: str
    source: str = "JX3API 游戏资讯"
    parameter: str = ""
    fallback: str = ""


# Only dynamic arguments live here. Fixed paths, query parameters and limits are
# defined once in providers.routes, including the three separate official feeds.
ROUTES = {
    "活动": Route("01-02", parameter="name"),
    "版本": Route("01-06"),
    "维护": Route("01-07", "JX3API 维护栏目", fallback="官网维护"),
    "新闻": Route("01-08", "JX3API 新闻栏目", fallback="官网新闻"),
    "技改": Route("01-09"),
    "科举": Route("01-10", parameter="subject"),
    "小药": Route("01-11", parameter="name"),
    "鲜花": Route("01-12", parameter="server"),
    "帮战": Route("01-13", parameter="server"),
    "统战": Route("01-14", parameter="server"),
    "循环": Route("05-01", "循环目录", "spec"),
    "官网维护": Route("06-01", "剑网3官网维护栏目"),
    "官网新闻": Route("06-02", "剑网3官网新闻栏目"),
    "官网活动": Route("06-03", "剑网3官网活动栏目"),
}


class _TransportAdapter(httpx.AsyncBaseTransport):
    """Adapt an injected A-stage request stub to the shared HTTP transport."""

    def __init__(self, transport):
        self.transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        params = {k: int(v) if k in {"num", "page", "catid", "limit"} else v
                  for k, v in request.url.params.items()}
        response = await self.transport.request(
            request.method, str(request.url.copy_with(query=None)), params=params,
            timeout=request.extensions["timeout"]["read"],
        )
        if isinstance(response, httpx.Response):
            return response
        if isinstance(response, dict):
            return httpx.Response(200, json=response)
        return httpx.Response(response.status_code, json=response.json())

    async def aclose(self):
        if hasattr(self.transport, "aclose"):
            await self.transport.aclose()


class Jx3QueryService:
    def __init__(self, transport=None, *, client: RequestClient | None = None,
                 timeout: float = 8.0, max_items: int = 5, max_chars: int = 500) -> None:
        if client is not None and transport is not None:
            raise ValueError("不能同时指定 client 和 transport")
        if transport is not None and not isinstance(transport, httpx.AsyncBaseTransport):
            transport = _TransportAdapter(transport)
        self.client = client or RequestClient(transport=transport, timeout=timeout)
        self.servers: Group3Queries | None = None
        self.max_items = max(1, min(int(max_items), 5))
        self.max_chars = max(100, int(max_chars))
        self.qq_connected = False
        self._event_connected = False
        self.event_manager = None

    def set_event_connected(self, connected: bool) -> None:
        self._event_connected = bool(connected)

    def status_snapshot(self) -> dict[str, Any]:
        return {"version": __version__, "qq_connected": self.qq_connected,
                "event_connected": bool(getattr(self.event_manager, "connected", self._event_connected)),
                **self.client.stats()}

    async def aclose(self) -> None:
        await self.client.aclose()

    async def query(self, command: str, args: list[str] | tuple[str, ...] = (), *,
                    context: CommandContext | None = None) -> QueryResult:
        with trace():
            route = ROUTES.get(command)
            if route is None:
                return QueryResult(False, "该指令暂未接入查询服务", error="unregistered")
            q = self.client.query(context.platform, context.user_id) if context else Query(self.client, None)
            raw = " ".join(args).strip()
            if route.parameter == "server" and self.servers and context:
                raw, hint = await self.servers.resolve_server(q, context, raw)
                if not raw:
                    return QueryResult(False, hint or "请补充区服", error="invalid")
            if route.parameter and not raw:
                return QueryResult(False, "请补充参数，查看 /jx3 帮助", error="invalid")
            params = {route.parameter: raw} if route.parameter else {}
            result = await q.request(route.name, params)
            fallback = route.fallback and result.status in {"timeout", "network"}
            if fallback:
                route = ROUTES[route.fallback]
                record("fallback", result.status, route=result.request_id, target_route=route.name)
                result = await q.request(route.name)
            if not result.ok:
                return QueryResult(False, result.message, source=route.source, route=route.name,
                                   status_code=result.http_status, error=result.status)

            if route.name.startswith("06-"):
                data = result.data["data"]["list"]
            elif route.name == "05-01":
                data = result.data
            else:
                data = result.data["detail"]
            fetched_at = result.fetched_at.astimezone(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S %z")
            text = self._render(route.name, data, route.source, fetched_at)
            if fallback:
                note = "\n（主来源不可用，已使用官网备用栏目）"
                text = truncate(text, self.max_chars - len(note)) + note
            return QueryResult(True, text, source=route.source, fetched_at=fetched_at,
                               status_code=result.http_status, route=route.name,
                               payload=data, cached=result.cached)

    def _render(self, route_name: str, data: Any, source: str, fetched_at: str) -> str:
        if route_name == "01-06":
            obj = data if isinstance(data, Mapping) else {}
            ver = obj.get("ver", obj.get("version", "未知"))
            num = obj.get("num", "未知")
            size = obj.get("size", "未知")
            return render_query("剑网3版本", lines=[f"版本 {ver}", f"补丁数量 {num}", f"补丁大小 {size}"],
                                source=source, fetched_at=fetched_at, max_chars=self.max_chars)
        if route_name == "01-10":
            obj = data if isinstance(data, Mapping) else {}
            question = clean_text(obj.get("question", ""))
            answer = clean_text(obj.get("answer", ""))
            if not question and isinstance(data, list) and data:
                obj = data[0] if isinstance(data[0], Mapping) else {}
                question = clean_text(obj.get("question", ""))
                answer = clean_text(obj.get("answer", ""))
            if not question:
                return render_query("科举题目", lines=["暂无匹配题目"], source=source,
                                    fetched_at=fetched_at, max_chars=self.max_chars)
            return render_query("科举题目", lines=[f"题目：{question}", f"答案：{answer or '暂无答案'}"],
                                source=source, fetched_at=fetched_at, max_chars=self.max_chars)
        if route_name == "01-07":
            return render_rows("最新维护", data, source=source, fetched_at=fetched_at,
                               max_items=1, max_chars=self.max_chars)
        if route_name == "01-08":
            return render_rows("最新新闻", data, source=source, fetched_at=fetched_at,
                               max_items=1, max_chars=self.max_chars)
        if route_name == "01-09":
            return render_rows("最近技改", data, source=source, fetched_at=fetched_at,
                               max_items=self.max_items, max_chars=self.max_chars)
        if route_name in {"06-01", "06-02", "06-03"}:
            title = {"06-01": "官网维护", "06-02": "官网新闻", "06-03": "官网活动"}[route_name]
            return render_rows(title, data, source=source, fetched_at=fetched_at,
                               max_items=min(2, self.max_items), max_chars=self.max_chars)
        if route_name == "05-01":
            specs = data.get("specs", []) if isinstance(data, Mapping) else data
            lines: list[str] = []
            for spec in specs if isinstance(specs, list) else []:
                if not isinstance(spec, Mapping):
                    continue
                name = clean_text(spec.get("name", spec.get("spec", "")))
                rotations = spec.get("rotations", [])
                ids = []
                for item in rotations if isinstance(rotations, list) else []:
                    if isinstance(item, Mapping):
                        ids.append(clean_text(item.get("id", item.get("name", ""))))
                    else:
                        ids.append(clean_text(item))
                lines.append(f"{name}：" + "、".join(x for x in ids if x))
            return render_query("循环目录", lines=lines[: self.max_items], source=source,
                                fetched_at=fetched_at, max_chars=self.max_chars)
        if route_name == "01-02":
            return render_rows("地图活动", data, source=source, fetched_at=fetched_at,
                               max_items=self.max_items, max_chars=self.max_chars)
        if route_name == "01-11":
            return render_rows("小药与食品", data, source=source, fetched_at=fetched_at,
                               max_items=self.max_items, max_chars=self.max_chars)
        if route_name == "01-12":
            rows = data if isinstance(data, list) else data.get("list", data.get("rows", []))
            if not rows and isinstance(data, Mapping):
                return render_rows("鲜花信息", data, source=source, fetched_at=fetched_at,
                                   max_items=self.max_items, max_chars=self.max_chars)
            grouped: dict[str, list[str]] = {}
            for row in rows:
                if isinstance(row, Mapping):
                    group = clean_text(row.get("map", row.get("map_name", "未知地图")))
                    name = clean_text(row.get("name", row.get("color", row.get("flower", ""))))
                    if name:
                        grouped.setdefault(group, []).append(name)
            lines = [f"{group}：" + "、".join(names[: self.max_items]) for group, names in grouped.items()]
            return render_query("鲜花信息", lines=lines[: self.max_items], source=source,
                                fetched_at=fetched_at, max_chars=self.max_chars)
        if route_name == "01-13":
            return render_rows("帮战记录", data, source=source, fetched_at=fetched_at,
                               max_items=self.max_items, max_chars=self.max_chars)
        if route_name == "01-14":
            return render_rows("统战频道", data, source=source, fetched_at=fetched_at,
                               max_items=self.max_items, max_chars=self.max_chars)
        return render_rows("查询结果", data, source=source, fetched_at=fetched_at,
                           max_items=self.max_items, max_chars=self.max_chars)
