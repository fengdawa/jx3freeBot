"""仅监听回环随机端口。模拟 LLBot 鉴权、登录和可控回执。"""

import asyncio
from http import HTTPStatus
import json
import logging

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

_wire = logging.Logger("mock_onebot.wire")
_wire.addHandler(logging.NullHandler())
_wire.propagate = False


class MockOneBot:
    def __init__(self, token: str, *, account=7701, auto_login=True):
        self.token = token
        self.account = account
        self.auto_login = auto_login
        self.handshakes = 0
        self.logins = asyncio.Queue()
        self.actions = asyncio.Queue()

    async def __aenter__(self):
        self.server = await serve(self._handle, "127.0.0.1", 0, process_request=self._check,
                                  close_timeout=1, logger=_wire)
        port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/"
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    def _check(self, connection, request):
        self.handshakes += 1
        if request.path != "/" or request.headers.get("Authorization") != f"Bearer {self.token}":
            return connection.respond(HTTPStatus.UNAUTHORIZED, "unauthorized")
        return None

    async def _handle(self, socket):
        try:
            async for raw in socket:
                request = json.loads(raw)
                if request["action"] == "get_login_info":
                    self.logins.put_nowait((socket, request))
                    if self.auto_login:
                        await self.reply(socket, request, {"user_id": self.account})
                else:
                    self.actions.put_nowait((socket, request))
        except ConnectionClosed:
            pass

    @staticmethod
    async def reply(socket, request, data):
        await socket.send(json.dumps({"echo": request["echo"], "status": "ok",
                                      "retcode": 0, "data": data}))
