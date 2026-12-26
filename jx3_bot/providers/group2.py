"""日历、物品与图鉴。未开放的社区路由不注册为聊天指令。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..cache import SHANGHAI, TTLCache, game_day
from . import b3, b6
from .a2_fields import name
from .client import CURSOR_TTL, RequestClient, Result

if TYPE_CHECKING:
    from ..commands import CommandContext, CommandDispatcher, ParsedCommand


@dataclass(frozen=True)
class Command:
    rid: str
    category: str
    example: str
    param: str = ""


COMMANDS = {
    "日常": Command("01-01", "日历", "日常"),
    "周常": Command("01-01", "日历", "周常"),
    "物品": Command("02-01", "物品", "物品 五行石", "keyword"),
    "精确物品": Command("02-02", "物品", "精确物品 百脉根", "name"),
    "物品详情": Command("02-03", "物品", "物品详情 5_17030", "item_id"),
    "宠物": Command("02-06", "图鉴", "宠物 阿里", "Name"),
    "任务": Command("02-07", "图鉴", "任务 1", "page"),
    "声望": Command("02-08", "图鉴", "声望 万花", "keyword"),
    "掉落": Command("02-11", "副本", "掉落 828", "map_id"),
    "百战首领": Command("02-12", "副本", "百战首领 1", "page"),
    "配方": Command("02-13", "技艺", "配方 大力丸", "name"),
    "配方详情": Command("02-14", "技艺", "配方详情 medicine 344", "type"),
    "商店价": Command("02-15", "技艺", "商店价 旦火油", "name"),
    "物品库": Command("03-01", "物品", "物品库 百脉根", "$Name"),
    "地图列表": Command("03-06", "图鉴", "地图列表"),
    "外观": Command("03-07", "图鉴", "外观 白发", "keyword"),
}


def _args(command: Command, raw: str) -> dict:
    if command.rid == "02-14":
        category, recipe_id = raw.split()
        return {"type": category, "id": recipe_id}
    if command.rid == "02-01":
        parts = raw.rsplit(None, 1)
        if len(parts) == 2 and parts[1].lstrip("+-").isdecimal():
            return {"keyword": parts[0], "page": parts[1]}
    if bool(command.param) != bool(raw):
        raise ValueError("argument count")
    return {command.param: raw} if command.param else {}


def _calendar(command: str, result: Result, limit: int) -> list[str]:
    detail = result.data["detail"]
    raids = "、".join(detail["weekly"]["raid"][:limit])
    lines = [f"游戏日 {game_day(result.fetched_at)}"]
    if command == "日常":
        war = detail["war"]
        lines.append(war if war.startswith("大战") else "大战　" + war)
    lines.append("周常副本　" + raids)
    return lines


class Group2Queries:
    def __init__(
        self, client: RequestClient, *, dungeon_lookup: Callable[[int], tuple[str, str] | None] | None = None
    ):
        self.client = client
        self.dungeon_lookup = dungeon_lookup
        self._pages = TTLCache(client.clock, 1024)
        self._pending = {}

    def register(self, dispatcher: "CommandDispatcher") -> None:
        from ..commands import CommandSpec

        for cmd, info in COMMANDS.items():
            examples = (info.example,)
            if cmd == "物品库":
                examples += ("物品库 下一页",)
            dispatcher.register_query(CommandSpec(cmd, info.category, examples), self.handle)

    def clear(self) -> None:
        self._pages.clear()
        self._pending.clear()

    async def handle(self, context: "CommandContext", command: "ParsedCommand") -> str:
        cmd = command.subcommand
        info = COMMANDS[cmd]
        raw = command.raw_args.strip()
        try:
            params = _args(info, raw)
        except ValueError:
            return f"请检查参数，例如 /jx3 {info.example}"

        if info.rid == "03-01":
            scope = ("group", context.group_id) if context.is_group else ("private", context.user_id)
            q = self.client.query(context.platform, context.user_id, session=(*scope, context.session_id))
            key = (q.cursor_scope, info.rid)
            if raw == "下一页":
                previous = self._pages.get(key)
                if previous is None:
                    return "没有可用的下一页或游标已过期，请重新搜索，例如 /jx3 物品库 百脉根"
                keyword, cursor = previous
                params = {"$Name": keyword, "cursor": cursor}
            else:
                self._pages.discard(key)

            # An older response cannot restore a cursor after a newer search.
            token = self._pending[key] = object()
            try:
                result = await q.request(info.rid, params)
                if self._pending.get(key) is token:
                    if result.next_cursor:
                        self._pages.put(
                            key, (params["$Name"], result.next_cursor), result.fetched_at + CURSOR_TTL
                        )
                    elif result.ok or result.status == "empty":
                        self._pages.discard(key)
            finally:
                if self._pending.get(key) is token:
                    del self._pending[key]
        else:
            q = self.client.query(context.platform, context.user_id)
            result = await q.request(info.rid, params)

        if result.status == "invalid":
            return f"请检查参数，例如 /jx3 {info.example}"
        if result.status == "empty" and info.rid == "01-01":
            return "暂时没有日历数据，请稍后再试。"
        if not result.ok:
            return result.message

        limit = max(1, min(5, int(context.config.get("max_items", 5))))
        if info.rid == "01-01":
            lines = _calendar(cmd, result, limit)
            source = "JX3API"
        else:
            title = "NPC 商店价格" if cmd == "商店价" else cmd
            if "page" in params:
                title += f" · 第 {params['page']} 页"
            if cmd == "掉落":
                map_id = int(params["map_id"])
                label = self.dungeon_lookup(map_id) if self.dungeon_lookup else None
                prefix = f"{name(label[0])} · {name(label[1])} · " if label else ""
                title = f"{prefix}地图 {map_id} · 掉落示例"
            adapter = b3 if info.rid in b3.IDS else b6
            lines = [title, *adapter.render(info.rid, result.data, limit)]
            source = "剑网3魔盒 · 正式服资料"
        footer = f"\n来源　{source} · 查询于 {result.fetched_at.astimezone(SHANGHAI):%m-%d %H:%M}"
        text = "\n".join(line for line in lines if line)
        if len(text) + len(footer) > 500:
            text = text[: 499 - len(footer)] + "…"
        return text + footer
