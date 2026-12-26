"""独立版配置。校验失败仅暴露固定字段名，不回显输入。"""

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import tomllib
from typing import Any, Mapping
from urllib.parse import urlsplit

from . import RELEASE_STAGE


class ConfigError(ValueError):
    """异常文本为固定字段路径。"""


def account_id(value: object) -> str | None:
    if type(value) not in (int, str):
        return None
    text = str(value)
    return text if re.fullmatch(r"[1-9][0-9]{0,19}", text) else None


@dataclass(frozen=True, slots=True, repr=False)
class OneBotConfig:
    url: str
    instance: str
    expected_self_id: str
    token: str = field(repr=False)
    action_timeout_seconds: int = 8
    queue_size: int = 128


@dataclass(frozen=True, slots=True, repr=False)
class Access:
    admin_ids: frozenset[str]
    allowed_group_ids: frozenset[str]
    allowed_private_ids: frozenset[str]
    private_enabled: bool
    group_require_at: bool

    def allows(self, event: dict, self_id: str) -> bool:
        """入队前按本机身份及会话过滤。指令权限由后续业务层判定。"""
        if event.get("post_type") != "message" or account_id(event.get("self_id")) != self_id:
            return False
        user = account_id(event.get("user_id"))
        if not user or user == self_id:
            return False
        match event.get("message_type"):
            case "group":
                return account_id(event.get("group_id")) in self.allowed_group_ids
            case "private":
                return self.private_enabled and user in self.allowed_private_ids
            case _:
                return False


@dataclass(frozen=True, slots=True, repr=False)
class Config:
    onebot: OneBotConfig
    access: Access
    jx3: dict[str, Any]


# C 阶段开关可由部署端显式开启。社区查询和其它未交付能力仍保持关闭，
# 防止误配置把未验收功能带入生产环境。
_EVENT_SWITCHES = {"enable_events", "enable_push", "enable_818", "enable_earthquake"}
_DISABLED = {"enable_fun", "enable_macro", "enable_builds", "enable_price_history"}
_FIELDS = {
    "onebot": {"url", "token_env", "instance", "expected_self_id",
               "action_timeout_seconds", "queue_size"},
    "access": {"admin_ids", "allowed_group_ids", "allowed_private_ids",
               "private_enabled", "group_require_at"},
    "jx3": _DISABLED | _EVENT_SWITCHES | {"default_server", "query_timeout_seconds", "max_items",
                         "enable_file_logging"},
}


def _url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if (parsed.scheme in {"ws", "wss"} and parsed.hostname and parsed.port != 0
                and not parsed.netloc.endswith(":")
                and parsed.path in ("", "/") and parsed.username is None
                and not re.search(r"[\x00-\x20\\?#\x7f]", value)):
            return value
    except ValueError:
        pass
    raise ConfigError("onebot.url")


def parse_config(data: dict, environ: Mapping[str, str]) -> Config:
    if data.keys() - _FIELDS.keys():
        raise ConfigError("config")
    for section, keys in _FIELDS.items():
        table = data.get(section, {})
        if not isinstance(table, dict) or table.keys() - keys:
            raise ConfigError(section)

    def read(key: str, kind: type, default=None):
        section, name = key.split(".")
        value = data.get(section, {}).get(name, default)
        if type(value) is not kind:
            raise ConfigError(key)
        return value

    def number(key: str, default: int, upper: int) -> int:
        value = read(key, int, default)
        if not 1 <= value <= upper:
            raise ConfigError(key)
        return value

    def ids(key: str, default: list | None = None) -> frozenset[str]:
        values = read(key, list, default)
        if any(not isinstance(item, str) or not account_id(item) for item in values):
            raise ConfigError(key)
        return frozenset(values)

    url = _url(read("onebot.url", str))
    instance = read("onebot.instance", str)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", instance):
        raise ConfigError("onebot.instance")
    self_id = account_id(read("onebot.expected_self_id", str))
    if not self_id:
        raise ConfigError("onebot.expected_self_id")
    token_env = read("onebot.token_env", str)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
        raise ConfigError("onebot.token_env")
    token = environ.get(token_env, "")
    if not re.fullmatch(r"[!-~]+", token):
        raise ConfigError("onebot.token_env")

    connection = OneBotConfig(
        url=url, instance=instance, expected_self_id=self_id, token=token,
        action_timeout_seconds=number("onebot.action_timeout_seconds", 8, 60),
        queue_size=number("onebot.queue_size", 128, 4096),
    )
    admins = ids("access.admin_ids")
    access = Access(
        admin_ids=admins,
        allowed_group_ids=ids("access.allowed_group_ids"),
        allowed_private_ids=ids("access.allowed_private_ids", list(admins)),
        private_enabled=read("access.private_enabled", bool, True),
        group_require_at=read("access.group_require_at", bool, True),
    )
    jx3 = {
        "default_server": read("jx3.default_server", str, "").strip(),
        "query_timeout_seconds": number("jx3.query_timeout_seconds", 8, 30),
        "max_items": number("jx3.max_items", 5, 20),
        "enable_file_logging": read("jx3.enable_file_logging", bool, True),
    }
    for key in sorted(_EVENT_SWITCHES):
        value = read(f"jx3.{key}", bool, False)
        jx3[key] = value
    for key in sorted(_DISABLED):
        if read(f"jx3.{key}", bool, False):
            raise ConfigError(f"jx3.{key}")
        jx3[key] = False
    return Config(connection, access, jx3)


def access_path(path: Path) -> Path:
    return path.parent / "web" / (path.stem + ".access.json")


def apply_access(data: dict, values: dict) -> dict:
    """网页只可更改账号与访问控制。缺少私聊名单表示继承管理员。"""
    allowed = _FIELDS["access"] | {"expected_self_id"}
    required = allowed - {"allowed_private_ids"}
    if (not isinstance(values, dict)
            or values.keys() - allowed or required - values.keys()
            or not isinstance(data.get("onebot"), dict)
            or not isinstance(data.get("access", {}), dict)
            or data.get("access", {}).keys() - _FIELDS["access"]):
        raise ConfigError("web.access")
    return {
        **data,
        "onebot": {**data["onebot"], "expected_self_id": values["expected_self_id"]},
        "access": {k: v for k, v in values.items() if k in _FIELDS["access"]},
    }


def read_settings(path: Path) -> tuple[dict, str]:
    """读取一致的文件快照，版本摘要供网页防止多个标签页互相覆盖。"""
    try:
        source = path.read_bytes()
        data = tomllib.loads(source.decode("utf-8-sig"))
    except (UnicodeError, tomllib.TOMLDecodeError):
        raise ConfigError("config.toml") from None
    except (OSError, ValueError):
        raise ConfigError("config.path") from None
    try:
        override = access_path(path).read_bytes()
    except FileNotFoundError:
        override = b""
    except OSError:
        raise ConfigError("web.access") from None
    else:
        try:
            data = apply_access(data, json.loads(override))
        except (ValueError, RecursionError):
            raise ConfigError("web.access") from None
    return data, hashlib.sha256(source + b"\0" + override).hexdigest()


def validated_config(data: dict, environ: Mapping[str, str]) -> Config:
    cfg = parse_config(data, environ)
    if RELEASE_STAGE == "B":
        for key in sorted(_EVENT_SWITCHES):
            if cfg.jx3[key]:
                raise ConfigError(f"jx3.{key}")
    return cfg


def load_config(path: str | Path) -> Config:
    data, _ = read_settings(Path(path))
    directory = os.environ.get("JX3_DATA_DIR", "data")
    try:
        location = Path(directory).resolve()
        if not directory.strip() or any(
            parent.exists() and not parent.is_dir() for parent in (location, *location.parents)
        ):
            raise ConfigError("JX3_DATA_DIR")
    except (OSError, RuntimeError, ValueError):
        raise ConfigError("JX3_DATA_DIR") from None
    return validated_config(data, os.environ)
