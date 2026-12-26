"""成就、奇遇和点数资料的解析。

The functions in this module accept raw JSON-like values and return small,
stable dictionaries.  They intentionally do not infer a player's completion
state.  This makes the adapter useful with both the 02-04/02-05 endpoints and
the public P-01～P-03 endpoints while keeping output safe for a group chat.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


def _unwrap(payload: Any, *keys: str) -> Any:
    if not isinstance(payload, Mapping):
        return payload
    value: Any = payload.get("detail", payload)
    if isinstance(value, Mapping):
        for key in keys:
            if key in value:
                return value[key]
        if "data" in value:
            data = value["data"]
            if isinstance(data, Mapping):
                for key in keys:
                    if key in data:
                        return data[key]
            return data
    return value


def _text(value: Any) -> str:
    if value is None:
        return ""
    value = html.unescape(re.sub(r"<[^>]+>", "", str(value)))
    return re.sub(r"[\x00-\x1f\x7f]", "", value).strip()


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _rows(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        for key in ("achievements", "list", "rows", "data", "items"):
            if isinstance(value.get(key), list):
                value = value[key]
                break
        else:
            value = [value]
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


@dataclass(frozen=True, slots=True)
class Achievement:
    achievement_id: int | str | None
    name: str
    points: int | None
    conditions: tuple[str, ...]
    raw: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Serendipity:
    adventure_id: int | str | None
    name: str
    category: str
    description: str
    raw: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class AchievementRelation:
    adventure_id: int | str
    achievement_id: int | str
    achievement_name: str
    points: int | None
    category: int | str | None = None
    visible: bool | None = None


def parse_achievement_search(payload: Any) -> list[Achievement]:
    """Parse 02-04 ``data.achievements`` rows."""
    rows = _rows(_unwrap(payload, "achievements"))
    result: list[Achievement] = []
    for row in rows:
        aid = row.get("id", row.get("ID", row.get("achievement_id", row.get("AchievementID"))))
        name = _text(row.get("name", row.get("Name", row.get("title"))))
        points = _int(row.get("points", row.get("Point", row.get("point"))))
        raw_conditions = row.get("conditions", row.get("condition", row.get("desc", row.get("description"))))
        if isinstance(raw_conditions, list):
            conditions = tuple(_text(item) for item in raw_conditions if _text(item))
        elif raw_conditions:
            conditions = (_text(raw_conditions),)
        else:
            conditions = ()
        if name or aid is not None:
            result.append(Achievement(aid, name, points, conditions, row))
    return result


def parse_serendipity_catalog(payload: Any) -> list[Serendipity]:
    """Parse 02-05 and the 04-06 dictionary into adventure records."""
    value = _unwrap(payload, "serendipities", "list", "rows", "editions")
    rows = _rows(value)
    result: list[Serendipity] = []
    for row in rows:
        adventure_id = row.get("id", row.get("ID", row.get("adventure_id", row.get("serendipity_id"))))
        name = _text(row.get("name", row.get("Name", row.get("title"))))
        category = _text(row.get("category", row.get("type", row.get("kind"))))
        description = _text(row.get("description", row.get("desc")))
        if name or adventure_id is not None:
            result.append(Serendipity(adventure_id, name, category, description, row))
    return result


def search_serendipities(records: Sequence[Serendipity], keyword: str) -> list[Serendipity]:
    needle = _text(keyword).casefold()
    return [record for record in records if needle in record.name.casefold() or needle in str(record.adventure_id)]


def parse_achievement_menu(payload: Any) -> list[dict[str, Any]]:
    """Parse P-01 while preserving nested subcategories."""
    value = _unwrap(payload, "menus")
    if isinstance(value, Mapping) and not any(isinstance(value.get(key), list) for key in ("menus", "list", "rows")):
        # P-01 commonly uses the category ID as an object key.
        rows = []
        for key, item in value.items():
            if isinstance(item, Mapping):
                row = dict(item)
                row.setdefault("id", key)
                rows.append(row)
    else:
        rows = _rows(value)
    output: list[dict[str, Any]] = []
    for row in rows:
        copied = dict(row)
        if "children" in copied and isinstance(copied["children"], list):
            copied["children"] = [dict(child) for child in copied["children"] if isinstance(child, Mapping)]
        output.append(copied)
    return output


def parse_achievement_points(payload: Any, achievement_id: int | str) -> dict[str, Any] | None:
    """Parse P-02, keeping a legitimate zero-point entry."""
    value = _unwrap(payload, "points")
    if isinstance(value, Mapping) and "points" in value and isinstance(value["points"], Mapping):
        value = value["points"]
    if not isinstance(value, Mapping):
        return None
    entry = value.get(str(achievement_id))
    if entry is None and achievement_id in value:
        entry = value[achievement_id]  # type: ignore[index]
    if isinstance(entry, Mapping):
        point = entry.get("points", entry.get("point", entry.get("value")))
        category = entry.get("category", entry.get("menu"))
        visible = entry.get("visible")
    elif isinstance(entry, (list, tuple)):
        point = entry[0] if len(entry) > 0 else None
        category = entry[1] if len(entry) > 1 else None
        visible = entry[2] if len(entry) > 2 else None
    else:
        return None
    parsed_point = _int(point)
    # ``0`` is meaningful, whereas a missing value is not.
    if parsed_point is None:
        return None
    return {"achievement_id": str(achievement_id), "points": parsed_point, "category": category, "visible": visible}


def parse_serendipity_achievements(payload: Any, adventure_id: int | str | None = None) -> list[dict[str, Any]]:
    """Parse P-03 and retain every unique adventure/achievement pair."""
    value = _unwrap(payload, "achievements", "list", "rows")
    rows = _rows(value)
    output: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        aid = row.get("adventure_id", row.get("serendipity_id", row.get("adventureId", row.get("id"))))
        if adventure_id is not None and str(aid) != str(adventure_id):
            continue
        achievement_id = row.get("achievement_id", row.get("achievementId", row.get("id2", row.get("achievement"))))
        if isinstance(achievement_id, Mapping):
            achievement_id = achievement_id.get("id", achievement_id.get("ID"))
        if aid is None or achievement_id is None:
            continue
        pair = (str(aid), str(achievement_id))
        if pair in seen:
            continue
        seen.add(pair)
        output.append({
            "adventure_id": aid,
            "achievement_id": achievement_id,
            "name": _text(row.get("name", row.get("achievement_name", row.get("title")))),
            "raw": dict(row),
        })
    return output


def link_adventure_achievements(
    adventure_id: int | str,
    relations: Sequence[Mapping[str, Any]],
    achievements: Sequence[Achievement] = (),
    points: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[AchievementRelation]:
    """Join P-03 relations with 02-04 data and optional P-02 points."""
    by_id = {str(item.achievement_id): item for item in achievements if item.achievement_id is not None}
    output: list[AchievementRelation] = []
    seen: set[tuple[str, str]] = set()
    for relation in relations:
        if str(relation.get("adventure_id")) != str(adventure_id):
            continue
        achievement_id = relation.get("achievement_id")
        if achievement_id is None:
            continue
        key = (str(adventure_id), str(achievement_id))
        if key in seen:
            continue
        seen.add(key)
        achievement = by_id.get(str(achievement_id))
        point_entry = (points or {}).get(str(achievement_id), {})
        point = point_entry.get("points") if isinstance(point_entry, Mapping) else None
        if point is None and achievement:
            point = achievement.points
        output.append(AchievementRelation(
            adventure_id=adventure_id,
            achievement_id=achievement_id,
            achievement_name=_text(relation.get("name")) or (achievement.name if achievement else ""),
            points=_int(point),
            category=point_entry.get("category") if isinstance(point_entry, Mapping) else None,
            visible=point_entry.get("visible") if isinstance(point_entry, Mapping) else None,
        ))
    return output


def render_achievement_summary(
    achievement: Achievement,
    adventure_ids: Sequence[int | str] = (),
    source: str = "剑网3魔盒 · 正式服资料",
) -> str:
    """Render the short, player-state-free B4 response."""
    title = achievement.name or f"成就 {achievement.achievement_id}"
    points = f"{achievement.points} 点" if achievement.points is not None else "点数未知"
    first_line = f"{title} · {points}"
    if achievement.achievement_id is not None:
        first_line += f" · 成就 {achievement.achievement_id}"
    lines = [first_line]
    if achievement.conditions:
        lines.append("条件　" + "、".join(achievement.conditions[:5]))
    if adventure_ids:
        lines.append("关联奇遇编号 " + "、".join(str(value) for value in adventure_ids))
    lines.append(f"来源　{source}")
    return "\n".join(lines)
