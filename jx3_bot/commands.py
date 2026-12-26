"""LLBot 插件 worker 使用的命令解析、权限检查和分发。

命令层不依赖机器人宿主事件对象，其它查询模块可以复用同一输入结构。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import difflib
import inspect
from time import perf_counter
from typing import Any, Awaitable, Callable, Mapping

from .diagnostics import error_reply, record, trace
from .render import render_help, render_status, truncate
from .services import Jx3QueryService, QueryResult


ROOT_NAMES = {"jx3", "剑三"}


@dataclass(frozen=True)
class ParsedCommand:
    root: str
    subcommand: str
    args: tuple[str, ...] = ()
    raw_args: str = ""


def parse_command(text: str | None) -> ParsedCommand | None:
    """解析 ``/jx3`` 或 ``/剑三``，只拆分一次根命令并保留参数文本。"""

    if text is None:
        return None
    value = str(text).strip()
    if not value.startswith("/"):
        return None
    # 先按空白分词，斜杠和根命令必须在同一个词内。
    parts = value.split(None, 1)
    root = parts[0][1:]
    if root.lower() not in ROOT_NAMES:
        return None
    raw_args = parts[1].strip() if len(parts) > 1 else ""
    if not raw_args:
        return ParsedCommand(root=root, subcommand="帮助", args=(), raw_args="")
    subparts = raw_args.split(None, 1)
    subcommand = subparts[0]
    rest = subparts[1].strip() if len(subparts) > 1 else ""
    args = tuple(rest.split()) if rest else ()
    return ParsedCommand(root=root, subcommand=subcommand, args=args, raw_args=rest)


@dataclass
class CommandContext:
    """入口交给分发器的标准输入。"""

    raw_text: str = ""
    platform: str = "unknown"
    session_id: str = "local"
    user_id: str = "unknown"
    group_id: str = ""
    is_admin: bool = False
    is_group_admin: bool = False
    config: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_group(self) -> bool:
        return bool(self.group_id)


@dataclass(frozen=True)
class CommandSpec:
    name: str
    category: str
    examples: tuple[str, ...] = ()
    enabled_key: str | None = None
    admin_only: bool = False
    group_admin_only: bool = False
    min_args: int | None = None


DEFAULT_SPECS: dict[str, CommandSpec] = {
    "活动": CommandSpec("活动", "资讯", ("活动 披风会",), min_args=1),
    "版本": CommandSpec("版本", "资讯", ("版本",)),
    "维护": CommandSpec("维护", "资讯", ("维护",)),
    "新闻": CommandSpec("新闻", "资讯", ("新闻",)),
    "技改": CommandSpec("技改", "资讯", ("技改",)),
    "科举": CommandSpec("科举", "资讯", ("科举 天策",), min_args=1),
    "小药": CommandSpec("小药", "资讯", ("小药 花间游",), min_args=1),
    "鲜花": CommandSpec("鲜花", "资讯", ("鲜花 长安城",)),
    "帮战": CommandSpec("帮战", "资讯", ("帮战 长安城",)),
    "统战": CommandSpec("统战", "资讯", ("统战 长安城",)),
    "循环": CommandSpec("循环", "官网与循环", ("循环 shxj",), min_args=1),
    "官网维护": CommandSpec("官网维护", "官网与循环", ("官网维护",)),
    "官网新闻": CommandSpec("官网新闻", "官网与循环", ("官网新闻",)),
    "官网活动": CommandSpec("官网活动", "官网与循环", ("官网活动",)),
    "状态": CommandSpec("状态", "管理", ("状态",), admin_only=True),
}


FEATURE_CATEGORIES = {
    "资讯": "游戏资讯",
    "官网与循环": "官网与循环",
}


Handler = Callable[[CommandContext, ParsedCommand], Awaitable[str | QueryResult | None] | str | QueryResult | None]


def _bool(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.lower() in {"1", "true", "yes", "on"})


class CommandDispatcher:
    """统一处理帮助、状态、权限和查询。"""

    def __init__(self, service: Jx3QueryService | None = None, *, config: Mapping[str, Any] | None = None,
                 max_chars: int = 500) -> None:
        self.service = service or Jx3QueryService()
        self.config: dict[str, Any] = dict(config or {})
        self.max_chars = max(100, int(max_chars))
        self.specs: dict[str, CommandSpec] = dict(DEFAULT_SPECS)
        self.handlers: dict[str, Handler] = {}

    def update_config(self, config: Mapping[str, Any] | None) -> None:
        if config:
            self.config.update(config)

    def register(self, spec: CommandSpec, handler: Handler | None = None) -> None:
        if spec.name in self.specs or spec.name in {"帮助", "help", "?"}:
            raise ValueError(f"指令重复注册：{spec.name}")
        self.specs[spec.name] = spec
        if handler:
            self.handlers[spec.name] = handler

    def register_query(self, spec: CommandSpec | str, handler: Handler | None = None) -> None:
        """其它任务组的交接入口，handler 的输入为标准 CommandContext 和 ParsedCommand。"""

        if isinstance(spec, str):
            spec = CommandSpec(spec, "查询", (spec,))
        self.register(spec, handler)

    def _enabled(self, spec: CommandSpec) -> bool:
        return not spec.enabled_key or _bool(self.config.get(spec.enabled_key, False))

    def enabled_categories(self) -> list[str]:
        categories: list[str] = []
        for spec in self.specs.values():
            if spec.name in {"状态"}:
                continue
            if self._enabled(spec) and spec.category not in categories:
                categories.append(spec.category)
        return categories

    def help_examples(self, context: CommandContext | None = None) -> dict[str, tuple[str, ...]]:
        output: dict[str, list[str]] = {}
        for spec in self.specs.values():
            if not self._enabled(spec):
                continue
            if spec.admin_only and not (context and context.is_admin):
                continue
            if spec.group_admin_only and not (context and context.is_group and
                                              (context.is_group_admin or context.is_admin)):
                continue
            output.setdefault(spec.category, []).extend(spec.examples)
        return {key: tuple(dict.fromkeys(value)) for key, value in output.items()}

    async def dispatch(self, command: ParsedCommand | str | None, context: CommandContext | None = None) -> str:
        if isinstance(command, str):
            command = parse_command(command)
        if command is None:
            return ""
        context = context or CommandContext(config=self.config)
        # Unknown commands may contain arbitrary chat text. Only use names
        # from the registry (including the canonical name for help aliases).
        spec = self.specs.get(command.subcommand)
        label = spec.name if spec else "unknown"
        if command.subcommand in {"帮助", "help", "?"}:
            label = "帮助"
        with trace():
            started = perf_counter()
            record("command", "start", command=label)
            try:
                reply, status = await self._dispatch(command, context)
            except asyncio.CancelledError:
                record("command", "cancelled", command=label, started=started)
                raise
            except Exception as exc:
                record("command", "internal", command=label, started=started, level="ERROR", exc=exc)
                return error_reply("指令处理失败，请稍后再试", self.max_chars)
            record("command", status, command=label, started=started, has_reply=bool(reply))
            return reply

    async def _dispatch(self, command: ParsedCommand, context: CommandContext) -> tuple[str, str]:
        if context.config:
            merged = dict(self.config)
            merged.update(context.config)
            context.config = merged
        else:
            context.config = self.config
        name = command.subcommand
        if name in {"帮助", "help", "?"}:
            topic = command.args[0] if command.args else None
            examples = self.help_examples(context)
            return render_help(topic, enabled_categories=examples, examples=examples,
                               max_chars=self.max_chars), "ok"
        spec = self.specs.get(name)
        if spec is None:
            choices = [key for key in self.specs if self._enabled(self.specs[key])]
            close = difflib.get_close_matches(name, choices, n=2, cutoff=0.45)
            hint = "、".join(f"/jx3 {item}" for item in close)
            suffix = f"。你是不是想查：{hint}" if hint else ""
            return truncate(f"未知指令“{name}”{suffix}\n请发送 /jx3 帮助", self.max_chars), "unknown"
        if not self._enabled(spec):
            return "该功能已关闭，当前帮助中未列出此指令", "disabled"
        if spec.admin_only and not context.is_admin:
            return "仅机器人管理员可以查看此状态", "denied"
        if spec.group_admin_only:
            if not context.is_group:
                return "该指令只能在群聊中使用", "group_only"
            if not (context.is_admin or context.is_group_admin):
                return "仅当前群的授权管理者可以使用此指令", "denied"
        if spec.min_args is not None and len(command.args) < spec.min_args:
            example = spec.examples[0] if spec.examples else f"{name} <参数>"
            return f"请补充参数，例如 /jx3 {example}", "invalid"
        if name == "状态":
            snapshot = self.service.status_snapshot()
            switch_keys = (
                "enable_fun", "enable_macro", "enable_builds", "enable_price_history",
                "enable_events", "enable_push", "enable_818", "enable_earthquake",
            )
            switches = {key: _bool(context.config.get(key, False)) for key in switch_keys}
            snapshot["switches"] = switches
            return render_status(snapshot, max_chars=self.max_chars), "ok"
        handler = self.handlers.get(name)
        if handler is not None:
            value = handler(context, command)
            value = await value if inspect.isawaitable(value) else value
            return self._result_text(value)
        result = await self.service.query(name, [command.raw_args] if command.raw_args else [], context=context)
        return self._result_text(result)

    async def handle(self, text: str | None, context: CommandContext | None = None) -> str:
        return await self.dispatch(parse_command(text), context)

    def _result_text(self, value: Any) -> tuple[str, str]:
        if isinstance(value, QueryResult):
            reply = truncate(value.text, self.max_chars)
            if value.ok:
                return reply, "ok"
            if value.error == "invalid":
                return reply, "invalid"
            # The request layer already tagged transport and schema failures.
            return (reply if "\n排查码 " in reply else error_reply(reply, self.max_chars)), "failed"
        if value is None:
            return "", "no_reply"
        return truncate(str(value), self.max_chars), "handled"

    async def status(self, context: CommandContext) -> str:
        return await self.dispatch(ParsedCommand("jx3", "状态"), context)




