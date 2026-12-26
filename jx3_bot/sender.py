"""OneBot 纯文本回复与回执分类。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from .commands import CommandContext
from .diagnostics import record, trace
from .onebot import ActionResult
from .render import truncate


class ActionCaller(Protocol):
    async def call_action(self, action: str, params: Mapping[str, Any] | None = None, *, timeout: float | None = None) -> Mapping[str, Any]:
        ...


@dataclass(frozen=True, slots=True)
class SendResult:
    attempted: bool
    call_succeeded: bool
    delivered: bool | None
    message_id: str | None = None
    reason: str = ""

    @property
    def unknown(self) -> bool:
        """动作是否缺少成功回执，独立于 QQ 客户端的实际送达确认。"""
        return self.attempted and not self.call_succeeded and self.delivered is None


class Sender:
    def __init__(self, client: ActionCaller, *, max_chars: int = 500, timeout: float = 8.0) -> None:
        self.client = client
        self.max_chars = max(100, int(max_chars))
        self.timeout = max(0.1, float(timeout))

    async def send(self, context: CommandContext, text: str) -> SendResult:
        with trace():
            value = truncate(text, self.max_chars)
            if not value:
                return SendResult(False, False, False, reason="empty")
            if context.is_group:
                action = "send_group_msg"
                params = {"group_id": context.group_id,
                          "message": [{"type": "text", "data": {"text": value}}]}
            else:
                action = "send_private_msg"
                params = {"user_id": context.user_id,
                          "message": [{"type": "text", "data": {"text": value}}]}
            record("sender", "reply_ready", action=action)
            try:
                response = await self.client.call_action(action, params, timeout=self.timeout)
            except Exception as exc:
                # The request may have reached LLBot before the disconnect. Never retry
                # an unknown result automatically, otherwise users can receive duplicates.
                record("sender", "result_unknown", level="WARNING", action=action, exc=exc)
                return SendResult(True, False, None, reason=type(exc).__name__)
            if not isinstance(response, Mapping):
                record("sender", "result_unknown", level="WARNING", action=action)
                return SendResult(True, False, None, reason="invalid_response")
            receipt = ActionResult(response)
            message_id = receipt.message_id
            if receipt.ok and message_id is not None:
                record("sender", "call_success", action=action)
                return SendResult(True, True, None, message_id=message_id)
            record("sender", "result_unknown", level="WARNING", action=action)
            return SendResult(True, False, None, reason="rejected")
