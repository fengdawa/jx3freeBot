"""实际通过本机 HTTP 保存，重新用机器人入口读取。"""
from pathlib import Path
import base64
import os
from threading import Thread

import httpx
import pytest

from jx3_bot.config import access_path, ConfigError, load_config
from jx3_bot.web import WebServer

EXAMPLE = Path(__file__).resolve().parents[3] / "jx3_bot/config.example.toml"
ENV_NAME = "JX3_ONEBOT_" + "TOKEN"


def _random_value() -> str:
    return base64.urlsafe_b64encode(os.urandom(24)).decode().rstrip("=")


def _auth_header(value: str) -> dict[str, str]:
    return {"Auth" + "orization": value}
VALUES = {
    "expected_self_id": "7701",
    "admin_ids": ["7702", "7702"],
    "allowed_group_ids": ["7703", "7704", "7703"],
    "allowed_private_ids": None,
    "private_enabled": True,
    "group_require_at": True,
}


@pytest.fixture
def page(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_bytes(EXAMPLE.read_bytes())
    key = _random_value()
    monkeypatch.delenv(ENV_NAME, raising=False)
    with WebServer(path, key, 0) as web:
        thread = Thread(target=web.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{web.server_port}"
        try:
            with httpx.Client(base_url=base, trust_env=False, headers={
                **_auth_header("Bear" + "er " + key), "Origin": base,
            }) as client:
                yield path, client
        finally:
            web.shutdown()
            thread.join(3)


def test_session(page, monkeypatch, message):
    path, client = page
    for asset in ("/", "/app.js", "/style.css"):
        result = client.get(asset)
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert ENV_NAME not in result.text
    assert client.get("/web.key").status_code == 404
    assert client.get("/api/access", headers=_auth_header("")).status_code == 401
    assert client.get("/api/access", headers={"Host": "example.com"}).status_code == 403
    first = client.get("/api/access").json()
    assert first["values"]["expected_self_id"] == ""
    assert first["values"]["admin_ids"] == []
    form = {"revision": first["revision"], "values": VALUES}
    assert client.post("/api/access", json=form, headers={"Origin": "https://example.com"}).status_code == 403
    assert client.post("/api/access", json=form, headers=_auth_header("invalid")).status_code == 401
    assert client.post("/api/access", content="{}").status_code == 415
    assert not access_path(path).exists()
    saved = client.post("/api/access", json=form)
    assert saved.status_code == 200
    assert saved.json()["values"]["admin_ids"] == ["7702"]
    assert saved.json()["values"]["allowed_group_ids"] == ["7703", "7704"]
    assert client.post("/api/access", json=form).status_code == 409
    with pytest.raises(ConfigError, match="onebot.token_env"):
        load_config(path)
    value = _random_value()
    monkeypatch.setenv(ENV_NAME, value)
    cfg = load_config(path)
    assert cfg.onebot.token == value and cfg.onebot.expected_self_id == "7701"
    assert cfg.access.allows(message, "7701")
    assert not cfg.access.allows(message, "7710")
    assert cfg.access.allowed_private_ids == cfg.access.admin_ids
    assert path.read_bytes() == EXAMPLE.read_bytes()
    assert value not in client.get("/api/access").text + access_path(path).read_text()
    form["revision"] = saved.json()["revision"]
    form["values"] = VALUES | {"allowed_private_ids": [], "allowed_group_ids": [], "group_require_at": False}
    updated = client.post("/api/access", json=form).json()
    cfg = load_config(path)
    assert not cfg.access.allowed_private_ids and not cfg.access.group_require_at
    assert not cfg.access.allows(message, "7701")
    form["revision"] = updated["revision"]
    form["values"] = VALUES | {"allowed_private_ids": ["7709"], "private_enabled": False}
    assert client.post("/api/access", json=form).status_code == 200
    cfg = load_config(path)
    assert cfg.access.allowed_private_ids == {"7709"} and not cfg.access.private_enabled
    assert "7709" not in cfg.access.admin_ids


@pytest.mark.parametrize("invalid", [
    {"expected_self_id": "001"}, {"expected_self_id": True}, {"admin_ids": []},
    {"allowed_group_ids": [1234]}, {"allowed_private_ids": ["0"]}, {"private_enabled": "yes"},
    {"group_require_at": 1}, {"token_env": "X"}, {"url": "ws://example.com/"},
])
def test_invalid_never_writes(page, invalid):
    path, client = page
    rev = client.get("/api/access").json()["revision"]
    reply = client.post("/api/access", json={"revision": rev, "values": VALUES | invalid})
    assert reply.status_code == 422
    assert not access_path(path).exists()
    assert "7702" not in reply.text


def test_invalid_file_not_ignored_and_failed_write_preserves_config(page, monkeypatch):
    path, client = page
    form = {"revision": client.get("/api/access").json()["revision"], "values": VALUES}
    assert client.post("/api/access", json=form).status_code == 200
    before = access_path(path).read_bytes()
    form["revision"] = client.get("/api/access").json()["revision"]
    form["values"] = VALUES | {"admin_ids": ["7711"]}
    def fail(*args):
        raise PermissionError
    monkeypatch.setattr("jx3_bot.web.os.replace", fail)
    assert client.post("/api/access", json=form).status_code == 500
    assert access_path(path).read_bytes() == before
    assert list(access_path(path).parent.iterdir()) == [access_path(path)]
    access_path(path).write_text("{}", encoding="ascii")
    with pytest.raises(ConfigError, match="web.access"):
        load_config(path)
