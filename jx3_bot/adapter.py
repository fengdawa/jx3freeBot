"""OneBot v11 消息适配与安全过滤。"""
from __future__ import annotations

from dataclasses import dataclass
import time
from time import monotonic
from typing import Any, Mapping

from .commands import CommandContext, ParsedCommand, parse_command
from .config import Access
from .diagnostics import record
from .onebot import normalize_message_id
from .persistence import platform_id


MESSAGE_WINDOW_SECONDS = 120


def _text_segments(message: Any) -> list[dict[str, Any]]:
    if isinstance(message, str):
        return [{"type": "text", "data": {"text": message}}]
    if not isinstance(message, list):
        return []
    return [item for item in message if isinstance(item, Mapping) and isinstance(item.get("type"), str)]


def _id(value: Any) -> str:
    return str(value) if isinstance(value, (str, int)) else ""


@dataclass(frozen=True, slots=True)
class IncomingMessage:
    event: Mapping[str, Any]
    command: ParsedCommand
    context: CommandContext
    message_id: str


class MessageDeduper:
    """短时消息去重，达到上限后淘汰最旧记录。"""

    def __init__(self, ttl_seconds: float = MESSAGE_WINDOW_SECONDS, max_entries: int = 4096) -> None:
        self.ttl = max(1.0, float(ttl_seconds))
        self.max_entries = max(16, int(max_entries))
        self._seen: dict[str, float] = {}

    def add_if_new(self, key: str) -> bool:
        if not key:
            return True
        now = monotonic()
        for old, timestamp in list(self._seen.items()):
            if now - timestamp >= self.ttl:
                self._seen.pop(old, None)
        if key in self._seen:
            return False
        self._seen[key] = now
        while len(self._seen) > self.max_entries:
            self._seen.pop(next(iter(self._seen)))
        return True


class OneBotAdapter:
    """只把符合白名单和命令格式的 OneBot 事件转换为业务上下文。"""

    def __init__(self, *, self_id: str, instance: str, access: Access,
                 config: Mapping[str, Any] | None = None,
                 deduper: MessageDeduper | None = None) -> None:
        self.self_id = _id(self_id)
        self.instance = instance
        self.access = access
        self.config = dict(config or {})
        self.deduper = deduper or MessageDeduper()

    def adapt(self, event: Mapping[str, Any]) -> IncomingMessage | None:
        if not isinstance(event, Mapping) or not self.access.allows(dict(event), self.self_id):
            return None
        # OneBot 的 time 是 Unix 秒。先过滤历史帧和异常时钟，再登记去重键。
        sent_at = event.get("time")
        if type(sent_at) is not int or abs(int(time.time()) - sent_at) >= MESSAGE_WINDOW_SECONDS:
            return None
        message_id = normalize_message_id(event.get("message_id"))
        if message_id is None:
            return None
        if event.get("message_type") == "group" and self.access.group_require_at:
            text = self._group_text(event)
            if text is None:
                return None
        else:
            text = self._plain_text(event.get("message"))
        command = parse_command(text)
        if command is None:
            return None
        user_id = _id(event.get("user_id"))
        group_id = _id(event.get("group_id")) if event.get("message_type") == "group" else ""
        # 被过滤的聊天和错误 @ 不占用这条指令的去重键。
        dedupe_key = "|".join((self.instance, self.self_id, _id(event.get("message_type")),
                               group_id, user_id, message_id))
        if not self.deduper.add_if_new(dedupe_key):
            record("adapter", "duplicate")
            return None
        sender = event.get("sender") if isinstance(event.get("sender"), Mapping) else {}
        is_group_admin = bool(group_id) and sender.get("role") in ("owner", "admin")
        context = CommandContext(
            raw_text=text,
            platform=platform_id(self.instance, self.self_id),
            session_id=f"{self.instance}:{self.self_id}:group:{group_id}" if group_id
                        else f"{self.instance}:{self.self_id}:private:{user_id}",
            user_id=user_id,
            group_id=group_id,
            is_admin=user_id in self.access.admin_ids,
            is_group_admin=is_group_admin,
            config=self.config,
        )
        return IncomingMessage(event=event, command=command, context=context, message_id=message_id)

    def _group_text(self, event: Mapping[str, Any]) -> str | None:
        segments = _text_segments(event.get("message"))
        if not segments:
            return None
        first = segments[0]
        if first.get("type") != "at":
            return None
        data = first.get("data")
        target = data.get("qq") if isinstance(data, Mapping) else None
        if _id(target) != self.self_id:
            return None
        return self._plain_text(segments[1:])

    @staticmethod
    def _plain_text(message: Any) -> str:
        parts: list[str] = []
        for segment in _text_segments(message):
            if segment.get("type") != "text":
                continue
            data = segment.get("data")
            text = data.get("text") if isinstance(data, Mapping) else ""
            if text is not None:
                parts.append(str(text))
        return "".join(parts)
