"""LLBot 插件使用的 Python 查询 worker。

消息和生命周期由 LLBot 原生插件处理。这个进程只保留已经验证过的查询、
区服偏好和渲染逻辑，使用 JSON Lines 与 Node 插件通信，不连接 OneBot。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import sys

from jx3_bot.commands import CommandContext, CommandDispatcher
from jx3_bot.providers.client import RequestClient
from jx3_bot.providers.group2 import Group2Queries
from jx3_bot.providers.group3 import Group3Queries
from jx3_bot.services import Jx3QueryService
from jx3_bot.storage import StateStore


async def serve() -> None:
    logger = logging.getLogger("jx3_plugin_worker")
    state_path = Path(os.environ.get("JX3_DATA_DIR", "data/jx3")) / "state.db"
    state = StateStore(state_path)
    client = RequestClient(timeout=8)
    service = Jx3QueryService(client=client, max_items=5, max_chars=500)
    group2 = Group2Queries(client)
    group3 = Group3Queries(client, state)
    dispatcher = CommandDispatcher(service, config={"max_items": 5}, max_chars=500)
    group2.register(dispatcher)
    group3.register(dispatcher)
    await group3.initialize()
    service.servers = group3
    service.qq_connected = True

    try:
        for line in sys.stdin:
            if not line.strip():
                continue
            request = None
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError("request must be an object")
                request_id = request.get("id")
                context_data = request.get("context")
                options = request.get("config")
                if not isinstance(request_id, int) or not isinstance(context_data, dict) or not isinstance(options, dict):
                    raise ValueError("invalid request")
                text = str(request.get("text", ""))
                context = CommandContext(
                    raw_text=text,
                    platform=str(context_data.get("platform", "ntqq")),
                    session_id=str(context_data.get("sessionId", "")),
                    user_id=str(context_data.get("userId", "")),
                    group_id=str(context_data.get("groupId", "")),
                    is_admin=bool(context_data.get("isAdmin", False)),
                    is_group_admin=bool(context_data.get("isGroupAdmin", False)),
                    config={
                        "default_server": str(options.get("defaultServer", "")),
                        "query_timeout_seconds": int(options.get("queryTimeoutSeconds", 8)),
                        "max_items": int(options.get("maxItems", 5)),
                    },
                )
                service.max_items = max(1, min(5, context.config["max_items"]))
                client.timeout = min(8.0, max(0.001, float(context.config["query_timeout_seconds"])))
                group3.preferences.default_server = context.config.get("default_server") or None
                dispatcher.update_config(context.config)
                reply = await dispatcher.handle(text, context)
                output = {"id": request_id, "ok": True, "reply": reply}
            except Exception as exc:
                logger.exception("worker request failed")
                output = {"id": request.get("id") if isinstance(request, dict) else -1,
                          "ok": False, "error": "查询处理失败，请检查插件日志"}
            sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            await asyncio.sleep(0)
    finally:
        await group3.close()
        await service.aclose()
        await state.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    asyncio.run(serve())
