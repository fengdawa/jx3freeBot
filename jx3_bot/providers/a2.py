"""HTTP body contracts. Preserve the envelope for each provider's own parser."""

from datetime import date

from ..server import parse_server_search
from . import b3, b6
from .a2_fields import PayloadError, name, present, require, rows
from .routes import Route


def _calendar(detail: dict) -> dict:
    war = name(present(detail["war"], str, "war"))
    raids = present(detail["weekly"]["raid"], list, "weekly.raid")
    result = {"war": war, "weekly": {"raid": [name(r) for r in raids[:5]]}}
    if "date" in detail:
        result["date"] = date.fromisoformat(detail["date"]).isoformat()
    return {"status": 200, "detail": result}


def _check_code(raw, key: str, expected: int | None) -> None:
    require(isinstance(raw, dict) and key in raw, key)
    actual = raw[key]
    if actual in (401, 403, "401", "403"):
        raise PayloadError("auth")
    if actual in (429, "429"):
        raise PayloadError("rate_limited")
    require(type(actual) is int, key)
    if actual != expected:
        raise PayloadError("upstream")


def validate(route: Route, raw):
    rid = route.rid
    if rid.startswith(("01-", "08-")):
        _check_code(raw, "status", 200)
        detail = raw["detail"]
        if rid.startswith("08-"):
            present(detail, (str, dict, list), "detail")
        elif rid == "01-03":
            present(detail, (dict, list), "detail")
            require(bool(parse_server_search(raw)), "server")
        elif rid in {"01-01", "01-05", "01-06"}:
            present(detail, dict, "detail")
            if rid == "01-01":
                return _calendar(detail)
            if rid == "01-05":
                require(detail["server"] == route.values["server"], "server")
                load = next((detail[k] for k in ("load", "level", "queue", "crowd", "busy", "status")
                             if detail.get(k) not in (None, "")), None)
                if isinstance(load, str):
                    name(load)
                else:
                    require(type(load) in (int, float), "load")
        elif rid in {"01-02", "01-07", "01-08", "01-09", "01-10", "01-11", "01-12", "01-13", "01-14"}:
            if isinstance(detail, list):
                rows(detail)
            else:
                present(detail, dict, "detail")
        else:
            records = rows(detail)
            if rid == "01-04":
                matched = [r for r in records if r["server"] == route.values["server"]]
                if not matched:
                    raise PayloadError("empty")
                require(all(type(r["status"]) is int and r["status"] in (0, 1) for r in matched), "status")
        return raw

    if rid.startswith("04-"):
        present(raw, list if rid in {"04-01", "04-06"} else dict, "dictionary")
        return raw
    if rid == "05-01":
        for spec in rows(raw["specs"]):
            require(isinstance(spec["rotations"], list), "rotations")
        return raw
    if rid.startswith("06-"):
        _check_code(raw, "code", 1)
        rows(raw["data"]["list"])
        return raw

    if rid.startswith("03-") or rid in {"02-12", "07-01", "07-02"}:
        _check_code(raw, "code", 0)
    elif rid in {"02-01", "02-03", "02-04", "P-01", "P-02"}:
        _check_code(raw, "code", 200)
    elif isinstance(raw, dict) and "code" in raw:
        # A compatibility endpoint that normally returns a bare array or page
        # may instead return an error envelope.
        _check_code(raw, "code", None)

    if rid in b3.IDS:
        return b3.extract(route, raw)
    if rid in b6.IDS:
        return b6.extract(route, raw)
    if rid == "02-04":
        rows(raw["data"]["achievements"])
    elif rid in {"02-05", "02-09"}:
        rows(raw["list"])
    elif rid in {"02-10", "P-03", "07-03"}:
        rows(raw)
    elif rid == "03-02":
        rows(raw["data"])
    elif rid in {"03-03", "03-04"}:
        present(raw["data"], dict, "data")
    elif rid in {"03-05", "07-01", "07-02"}:
        rows(raw["data"]["list"])
    elif rid == "P-01":
        present(raw["data"]["menus"], dict, "menus")
    elif rid == "P-02":
        present(raw["data"]["points"], dict, "points")
    else:
        raise PayloadError("format", "route")
    return raw
