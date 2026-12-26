"""区服偏好、开服与负载、成就与奇遇。事件指令另需显式启用并注入事件服务。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..events import EventError, EventManager
from ..server import ServerResolver, parse_server_status, update_resolver_from_search
from ..storage import InvalidServer, PermissionDenied, PreferenceStore, SessionContext, StateStore
from .achievements import (
    link_adventure_achievements,
    parse_achievement_menu,
    parse_achievement_points,
    parse_achievement_search,
    parse_serendipity_achievements,
    parse_serendipity_catalog,
    render_achievement_summary,
    search_serendipities,
)

if TYPE_CHECKING:
    from ..commands import CommandContext, CommandDispatcher, ParsedCommand
    from .client import Query, RequestClient


@dataclass(frozen=True, slots=True)
class Command:
    request_id: str | None
    category: str
    example: str
    min_args: int = 0


COMMANDS = {
    "区服": Command("01-03", "区服", "区服 华乾", 1),
    "设区服": Command(None, "区服", "设区服 华乾", 1),
    "清除区服": Command(None, "区服", "清除区服"),
    "我的区服": Command(None, "区服", "我的区服"),
    "设群服": Command(None, "区服", "设群服 长安城", 1),
    "清除群服": Command(None, "区服", "清除群服"),
    "开服": Command("01-04", "区服", "开服 长安城"),
    "负载": Command("01-05", "区服", "负载 长安城"),
    "成就": Command("02-04", "成就与奇遇", "成就 三山四海", 1),
    "奇遇图鉴": Command("02-05", "成就与奇遇", "奇遇图鉴 1"),
    "成就目录": Command("P-01", "成就与奇遇", "成就目录"),
    "成就点数": Command("P-02", "成就与奇遇", "成就点数 4605", 1),
    "奇遇成就": Command("P-03", "成就与奇遇", "奇遇成就 1", 1),
    "订阅": Command(None, "游客事件", "订阅 资讯", 1),
    "取消订阅": Command(None, "游客事件", "取消订阅 资讯", 1),
    "订阅列表": Command(None, "游客事件", "订阅列表"),
    "最近事件": Command(None, "游客事件", "最近事件 资讯"),
}


def _session(context: "CommandContext") -> SessionContext:
    return SessionContext(
        platform_id=str(context.platform), user_id=str(context.user_id),
        conversation_type="group" if context.is_group else "private",
        conversation_id=str(context.group_id or context.user_id), group_id=str(context.group_id) if context.is_group else None,
        is_admin=bool(context.is_admin or context.is_group_admin),
        unified_msg_origin=str(context.session_id or "") or None,
    )


class Group3Queries:
    """A3/B4 handlers with injectable state and request client."""

    def __init__(
        self,
        client: "RequestClient",
        state: StateStore | None = None,
        *,
        resolver: ServerResolver | None = None,
        default_server: str | None = None,
        event_manager: EventManager | None = None,
    ) -> None:
        self.client = client
        self.state = state or StateStore(":memory:")
        self.resolver = resolver or ServerResolver()
        self.preferences = PreferenceStore(self.state, self.resolver, default_server)
        self.events = event_manager
        if self.events is not None and self.events.cache_invalidator is None:
            self.events.cache_invalidator = getattr(client, "invalidate_server", None)
        self._owns_state = state is None

    async def initialize(self) -> None:
        await self.state.initialize()
        if self.events is not None:
            await self.events.initialize()

    async def close(self) -> None:
        if self.events is not None:
            await self.events.stop()
        if self._owns_state:
            await self.state.close()

    def register(self, dispatcher: "CommandDispatcher") -> None:
        from ..commands import CommandSpec

        for name, info in COMMANDS.items():
            is_event = name in {"订阅", "取消订阅", "订阅列表", "最近事件"}
            if is_event and (self.events is None or not self.events.enable_events
                             or dispatcher.config.get("enable_events") is not True):
                continue
            dispatcher.register_query(
                CommandSpec(name, info.category, (info.example,), min_args=info.min_args or None,
                            enabled_key="enable_events" if is_event else None,
                            group_admin_only=name in {"设群服", "清除群服", "订阅", "取消订阅", "订阅列表"}),
                self.handle,
            )

    async def _lookup_server(self, query: "Query", value: str) -> tuple[str | None, str | None]:
        result = await query.request("01-03", server=value)
        if result.ok:
            update_resolver_from_search(self.resolver, result.data)
        elif result.status not in {"empty", "invalid", "network", "timeout"}:
            return None, result.message
        # Do not pick the first fuzzy search result or a session default.
        normalized = self.resolver.normalize(value)
        if normalized and result.status not in {"empty", "invalid"}:
            return normalized, None
        if result.status in {"network", "timeout"}:
            return None, result.message
        return None, f"无法识别区服「{value}」，请换一个名称"

    async def resolve_server(self, query: "Query", context: "CommandContext",
                             raw: str) -> tuple[str | None, str | None]:
        if raw:
            return await self._lookup_server(query, raw)
        selection = await self.preferences.resolve(_session(context))
        if selection.value:
            return selection.value, None
        return None, "请补充区服，例如 /jx3 开服 长安城"

    async def handle(self, context: "CommandContext", command: "ParsedCommand") -> str:
        name = command.subcommand
        raw = command.raw_args.strip()
        info = COMMANDS[name]
        if raw and name in {"清除区服", "清除群服", "我的区服", "成就目录"}:
            return f"此指令无需参数，请发送 /jx3 {name}"
        limit = max(1, min(5, int(context.config.get("max_items", 5))))
        session = _session(context)
        query = self.client.query(context.platform, context.user_id)

        if name == "区服":
            if not raw:
                return "请提供区服，例如 /jx3 区服 华乾"
            normalized, error = await self._lookup_server(query, raw)
            if error:
                return error
            return f"区服别名「{raw}」对应主服「{normalized}」\n来源　JX3API"
        if name == "设区服":
            normalized, error = await self._lookup_server(query, raw)
            if error:
                return error or "请提供有效区服"
            await self.state.set_personal_server(session, normalized or "")
            return f"已将你的区服设为「{normalized}」"
        if name == "清除区服":
            await self.state.clear_personal_server(session)
            return "已清除你的区服偏好"
        if name == "设群服":
            if not context.is_group:
                return "该指令只能在群聊中使用"
            if not (context.is_admin or context.is_group_admin):
                return "仅当前群的授权管理者可以设置群服"
            normalized, error = await self._lookup_server(query, raw)
            if error:
                return error or "请提供有效区服"
            await self.state.set_group_server(session, normalized or "")
            return f"已将本群默认区服设为「{normalized}」"
        if name == "清除群服":
            if not context.is_group:
                return "该指令只能在群聊中使用"
            if not (context.is_admin or context.is_group_admin):
                return "仅当前群的授权管理者可以清除群服"
            await self.state.clear_group_server(session)
            return "已清除本群默认区服"
        if name == "我的区服":
            selection = await self.preferences.resolve(session)
            if not selection.value:
                return "当前没有保存区服，请发 /jx3 设区服 长安城"
            source = {"personal": "个人设置", "group": "本群默认", "default": "全局默认"}
            return f"当前生效区服「{selection.value}」\n来源　{source[selection.source]}"
        if name in {"开服", "负载"}:
            server, error = await self.resolve_server(query, context, raw)
            if not server:
                return error or "请补充区服，例如 /jx3 开服 长安城"
            result = await query.request(info.request_id or "", {"server": server})
            if not result.ok:
                return result.message
            parsed = parse_server_status(result.data, 1 if name == "开服" else 2, server)
            if not parsed:
                return "暂时没有该区服的状态资料"
            if name == "开服":
                state = "开服" if parsed.online else "关服" if parsed.online is False else "状态未知"
                return f"{server}　{state}" + (f"\n记录时间　{parsed.recorded_at}" if parsed.recorded_at else "")
            return f"{server}　当前负载：{parsed.load if parsed.load is not None else '未知'}"

        if name == "成就":
            result = await query.request("02-04", {"keyword": raw})
            if not result.ok:
                return result.message
            records = parse_achievement_search(result.data)
            if not records:
                return "没找到这个成就，请缩短关键词再试"
            achievement = records[0]
            # The relation endpoint is intentionally separate.  A missing
            # relation leaves the achievement result useful by itself.
            relations = await query.request("P-03")
            adventure_ids: list[Any] = []
            if relations.ok:
                adventure_ids = [r["adventure_id"] for r in parse_serendipity_achievements(relations.data)
                                 if str(r.get("achievement_id")) == str(achievement.achievement_id)]
            return render_achievement_summary(achievement, adventure_ids[:limit])
        if name == "奇遇图鉴":
            page = raw if raw.isdigit() else 1
            result = await query.request("02-05", {"page": page})
            if not result.ok:
                return result.message
            records = parse_serendipity_catalog(result.data)
            records = search_serendipities(records, raw) if raw and not raw.isdigit() else records
            if not records:
                return "没找到这个奇遇，请换个关键词再试"
            return "奇遇图鉴\n" + "\n".join(
                f"{item.adventure_id} · {item.name}" + (f" · {item.category}" if item.category else "")
                for item in records[:limit]
            )
        if name == "成就目录":
            result = await query.request("P-01")
            if not result.ok:
                return result.message
            menus = parse_achievement_menu(result.data)
            return "成就目录\n" + "\n".join(
                f"{row.get('id', row.get('ID', ''))} · {row.get('name', row.get('Name', '未命名'))}" for row in menus[:limit]
            )
        if name == "成就点数":
            if not raw.isdigit():
                return "请提供成就编号，例如 /jx3 成就点数 4605"
            result = await query.request("P-02")
            if not result.ok:
                return result.message
            item = parse_achievement_points(result.data, raw)
            if item is None:
                return "没找到这个成就点数"
            return f"成就 {raw} · {item['points']} 点"
        if name == "奇遇成就":
            if not raw.isdigit():
                return "请提供奇遇编号，例如 /jx3 奇遇成就 1"
            relation_result = await query.request("P-03")
            if not relation_result.ok:
                return relation_result.message
            relations = parse_serendipity_achievements(relation_result.data, raw)
            if not relations:
                return "这个奇遇暂无关联成就"
            points_result = await query.request("P-02")
            points: dict[str, dict[str, Any]] = {}
            if points_result.ok and isinstance(points_result.data, dict):
                for relation in relations:
                    entry = parse_achievement_points(points_result.data, relation["achievement_id"])
                    if entry:
                        points[str(relation["achievement_id"])] = entry
            joined = link_adventure_achievements(raw, relations, points=points)
            return f"奇遇 {raw} 关联成就\n" + "\n".join(
                f"成就 {row.achievement_id}" + (f" · {row.points} 点" if row.points is not None else "")
                for row in joined[:limit]
            )

        if self.events is None:
            return "事件服务尚未初始化"
        try:
            if name in {"订阅", "取消订阅"}:
                parts = raw.split()
                if not parts:
                    return "请指定事件类型，例如 /jx3 订阅 开服 长安城"
                action, target = parts[0], " ".join(parts[1:])
                if name == "订阅":
                    subscription = await self.events.subscribe(_session(context), action, target)
                    suffix = f"「{subscription.target}」" if subscription.target else ""
                    return f"已订阅{action}{suffix}"
                removed = await self.events.unsubscribe(_session(context), action, target)
                return "已取消订阅" if removed else "没有找到对应订阅"
            if name == "订阅列表":
                subscriptions = await self.events.list_for_group(_session(context))
                if not subscriptions:
                    return "当前群暂无游客事件订阅"
                return "当前群订阅\n" + "\n".join(
                    item.action + (f" {item.target}" if item.target else "")
                    for item in subscriptions
                )
            if name == "最近事件":
                records = await self.events.recent(_session(context), raw or None)
                if not records:
                    return "当前没有保留的事件记录"
                return "最近事件\n" + "\n".join(item.summary for item in records[:limit])
        except (EventError, PermissionDenied, InvalidServer) as exc:
            return str(exc)

        raise ValueError("未注册指令")
