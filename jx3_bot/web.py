"""只监听回环的 QQ 访问配置页。与 OneBot 独立运行，不接收连接令牌。"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import threading

from .config import (
    ConfigError, access_path, account_id, apply_access, read_settings, validated_config,
)

ASSETS = Path(__file__).with_name("webui")
MAX_BODY = 65536
LISTS = ("admin_ids", "allowed_group_ids", "allowed_private_ids")


class Conflict(Exception):
    pass


def fields(data: dict) -> dict:
    bot = data.get("onebot")
    access = data.get("access", {})
    if not isinstance(bot, dict) or not isinstance(access, dict):
        raise ConfigError("config")
    result = {
        "expected_self_id": bot.get("expected_self_id", ""),
        "private_enabled": access.get("private_enabled", True),
        "group_require_at": access.get("group_require_at", True),
        "admin_ids": access.get("admin_ids", []),
        "allowed_group_ids": access.get("allowed_group_ids", []),
        "allowed_private_ids": access.get("allowed_private_ids"),
    }
    if result["expected_self_id"] == "<机器人账号>":
        result["expected_self_id"] = ""
    if result["admin_ids"] == ["<管理员账号>"]:
        result["admin_ids"] = []
    return result


def normalize(data: dict, values: dict) -> dict:
    if not isinstance(values, dict) or values.keys() != fields(data).keys():
        raise ConfigError("web.access")
    values = values.copy()
    if not isinstance(values["expected_self_id"], str) or not account_id(values["expected_self_id"]):
        raise ConfigError("onebot.expected_self_id")
    for key in LISTS:
        items = values[key]
        if key == "allowed_private_ids" and items is None:
            del values[key]
            continue
        if not isinstance(items, list) or any(type(v) is not str or not account_id(v) for v in items):
            raise ConfigError("access." + key)
        values[key] = list(dict.fromkeys(items))
    if not values["admin_ids"]:
        raise ConfigError("access.admin_ids")
    # 仅验证格式。网页服务不读取机器人的环境文件，实际启动时仍强制校验令牌。
    candidate = apply_access(data, values)
    env_name = candidate["onebot"].get("token_env")
    if not isinstance(env_name, str):
        raise ConfigError("onebot.token_env")
    validated_config(candidate, {env_name: "validation-only"})
    return values


def save(path: Path, revision: str, values: dict) -> None:
    data, current = read_settings(path)
    if current != revision:
        raise Conflict
    clean = normalize(data, values)
    target = access_path(path)
    target.parent.mkdir(mode=0o750, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(json.dumps(clean, indent=2).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.chmod(tmp, 0o640)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def active(unit: str) -> bool:
    try:
        return subprocess.run(
            ["/usr/bin/systemctl", "is-active", "--quiet", unit],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class WebServer(ThreadingHTTPServer):
    def __init__(self, path: Path, key: str, port: int = 8765, *, systemd: bool = False):
        if not re.fullmatch(r"[!-~]{24,128}", key):
            raise ValueError("需要独立的 24–128 位网页管理密钥")
        self.config_path = path
        self.authorization = ("Bearer " + key).encode()
        self.lock = threading.Lock()
        self.systemd = systemd
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    server: WebServer
    timeout = 8

    def log_message(self, *args):
        pass  # 不记录请求路径、凭据、账号或原始请求

    def reply(self, status: int, data, media: str = "application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", media + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            return self.reply(403, {"error": "host"})
        writing = self.command == "POST"
        if self.headers.get("Origin", "" if writing else f"http://{host}") != f"http://{host}":
            return self.reply(403, {"error": "origin"})
        assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        if not writing and self.path in assets:
            name, mime = assets[self.path]
            return self.reply(200, (ASSETS / name).read_bytes(), mime)
        if self.path != "/api/access":
            return self.reply(404, {"error": "path"})
        if not secrets.compare_digest(self.headers.get("Authorization", "").encode(),
                                      self.server.authorization):
            return self.reply(401, {"error": "auth"})
        try:
            if writing:
                if (self.headers.get_content_type() != "application/json"
                        or "Transfer-Encoding" in self.headers):
                    return self.reply(415, {"error": "format"})
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY:
                    return self.reply(413, {"error": "size"})
                request = json.loads(self.rfile.read(size))
                if not isinstance(request, dict) or request.keys() != {"revision", "values"}:
                    raise ValueError
            path = self.server.config_path
            with self.server.lock:
                if writing:
                    save(path, request["revision"], request["values"])
                data, revision = read_settings(path)
                result = fields(data)
            return self.reply(200, {
                "revision": revision, "values": result,
                "apply": self.server.systemd and active("jx3-bot-apply.path"),
                "running": active("jx3-bot.service") if self.server.systemd else None,
            })
        except Conflict:
            return self.reply(409, {"error": "conflict"})
        except ConfigError as exc:
            return self.reply(422, {"error": str(exc)})
        except (ValueError, RecursionError, TypeError):
            return self.reply(400, {"error": "format"})
        except OSError:
            return self.reply(500, {"error": "storage"})

    do_POST = do_GET


def main():
    parser = argparse.ArgumentParser(description="剑三助手 QQ 配置页")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--key-file", required=True, type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--systemd", action="store_true")
    args = parser.parse_args()
    key = args.key_file.read_text(encoding="ascii").strip()
    with WebServer(args.config, key, args.port, systemd=args.systemd) as web:
        web.serve_forever()


if __name__ == "__main__":
    main()
