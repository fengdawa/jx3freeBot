"""单元测试不对外建连，不依赖回环服务器。"""

import socket
import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("单元测试不得使用 DNS 或网络连接")

    monkeypatch.setattr(socket, "getaddrinfo", reject)
    for method in ("connect", "connect_ex", "bind", "sendto"):
        monkeypatch.setattr(socket.socket, method, reject)
