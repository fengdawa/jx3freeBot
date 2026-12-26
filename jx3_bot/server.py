"""区服名称归一和 01-03～05 回包解析。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping


def _clean(value: Any) -> str:
    return re.sub(r"[\s　]+", "", str(value or "")).strip().lower()


# The API accepts both a display name and several short names used by players.
# Unknown values are deliberately rejected instead of silently falling back to
# the plugin default.
DEFAULT_SERVER_ALIASES: dict[str, str] = {
    "华乾": "乾坤一掷",
    "乾坤一掷": "乾坤一掷",
    "乾坤": "乾坤一掷",
    "长安城": "长安城",
    "长安": "长安城",
    "双梦镇": "双梦镇",
    "双梦": "双梦镇",
    "梦江南": "梦江南",
    "唯我独尊": "唯我独尊",
    "唯我": "唯我独尊",
    "剑胆琴心": "剑胆琴心",
    "剑胆": "剑胆琴心",
    "蝶恋花": "蝶恋花",
    "幽月轮": "幽月轮",
    "破阵子": "破阵子",
    "山海心": "山海心",
    "飞龙在天": "飞龙在天",
    "天鹅坪": "天鹅坪",
}


@dataclass(frozen=True, slots=True)
class ServerStatus:
    server: str
    status: int | None = None
    online: bool | None = None
    load: str | int | float | None = None
    recorded_at: str | None = None
    status_type: int | None = None
    raw: Mapping[str, Any] | None = None


class ServerResolver:
    """Normalize server aliases and optionally learn names from 01-03."""

    def __init__(self, aliases: Mapping[str, str] | None = None) -> None:
        self._aliases: dict[str, str] = {
            _clean(key): str(value).strip() for key, value in DEFAULT_SERVER_ALIASES.items()
        }
        if aliases:
            self.update(aliases)

    def update(self, aliases: Mapping[str, str] | Iterable[Mapping[str, Any]]) -> None:
        if isinstance(aliases, Mapping):
            pairs = aliases.items()
        else:
            pairs = []
            for row in aliases:
                canonical = _first(row, "server", "name", "main", "main_server", "zone")
                names = row.get("aliases") or row.get("alias") or row.get("short_name")
                if canonical:
                    pairs.append((canonical, canonical))
                    if isinstance(names, (list, tuple, set)):
                        pairs.extend((name, canonical) for name in names)
                    elif names:
                        pairs.append((names, canonical))
        for key, value in pairs:
            if key is not None and value is not None:
                self._aliases[_clean(key)] = str(value).strip()

    def normalize(self, value: Any) -> str | None:
        if value is None:
            return None
        return self._aliases.get(_clean(value))

    resolve = normalize

    def aliases(self) -> dict[str, str]:
        return dict(self._aliases)


def _first(mapping: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        value = mapping.get(name)
        if value not in (None, ""):
            return value
    return None


def unwrap_detail(payload: Any) -> Any:
    """Extract ``detail`` while tolerating a fixture that is already detail."""
    if isinstance(payload, Mapping):
        if "detail" in payload:
            return payload["detail"]
        if "data" in payload and payload.get("status") in (None, 200, "200"):
            return payload["data"]
    return payload


def parse_server_search(payload: Any) -> list[dict[str, str]]:
    """Parse 01-03 into canonical names and aliases.

    The endpoint has returned a list, a ``data.list`` object and a single
    object in different versions.  The parser accepts all three and only
    returns rows with a usable display name.
    """
    value = unwrap_detail(payload)
    if isinstance(value, Mapping):
        for key in ("list", "servers", "rows", "data", "result"):
            candidate = value.get(key)
            if isinstance(candidate, list):
                value = candidate
                break
        else:
            value = [value]
    if not isinstance(value, list):
        return []
    result: list[dict[str, str]] = []
    for row in value:
        if not isinstance(row, Mapping):
            continue
        canonical = _first(row, "main_server", "main", "server_name", "name", "server", "zone")
        if not isinstance(canonical, str) or not canonical.strip():
            continue
        canonical = str(canonical).strip()
        aliases = row.get("alias") or row.get("aliases") or row.get("short_name")
        alias_values = aliases if isinstance(aliases, list) else [aliases] if aliases else []
        result.append({"server": canonical, "aliases": "|".join(str(v).strip() for v in alias_values if v)})
    return result


def update_resolver_from_search(resolver: ServerResolver, payload: Any) -> list[dict[str, str]]:
    rows = parse_server_search(payload)
    for row in rows:
        resolver.update({row["server"]: row["server"]})
        for alias in filter(None, row.get("aliases", "").split("|")):
            resolver.update({alias: row["server"]})
    return rows


def parse_server_status(payload: Any, status_type: int, server: str | None = None) -> ServerStatus | None:
    """Parse 01-04 (array) and 01-05 (load object) separately."""
    value = unwrap_detail(payload)
    row: Mapping[str, Any] | None = None
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, Mapping):
                continue
            item_server = _first(item, "server", "name", "server_name", "zone")
            if server is None or _clean(item_server) == _clean(server):
                row = item
                break
    elif isinstance(value, Mapping):
        for key in ("data", "result", "server"):
            candidate = value.get(key)
            if isinstance(candidate, Mapping):
                value = candidate
                break
        if isinstance(value, Mapping):
            row = value
    if row is None:
        return None
    item_server = str(_first(row, "server", "name", "server_name", "zone") or server or "").strip()
    raw_status = _first(row, "status", "open", "online")
    status: int | None
    if isinstance(raw_status, bool):
        status = int(raw_status)
    else:
        try:
            status = int(raw_status) if raw_status is not None else None
        except (TypeError, ValueError):
            status = None
    online = status == 1 if status is not None else None
    load = _first(row, "load", "level", "queue", "crowd", "busy") if status_type == 2 else None
    if status_type == 2 and load is None and raw_status not in (None, ""):
        # 01-05 historically returned the crowd label in ``status`` rather
        # than a separate ``load`` key.
        load = raw_status
    recorded_at = _first(row, "time", "timestamp", "date", "updated_at", "lasttime")
    return ServerStatus(
        server=item_server, status=status, online=online, load=load,
        recorded_at=str(recorded_at) if recorded_at is not None else None,
        status_type=status_type, raw=row,
    )

