"""B6 compendium and instance loot. No per-character data."""

from .a2_fields import name, number, plain, require, rows
from .routes import Route

IDS = {"02-06", "02-07", "02-08", "02-11", "02-12", "03-06", "03-07"}


def extract(route: Route, raw):
    rid = route.rid
    if rid == "02-06":
        pet = rows(raw["list"])[0]
        return {
            "list": [
                {
                    "Name": name(pet["Name"]),
                    "Index": number(pet["Index"]),
                    "OutputDes": plain(pet.get("OutputDes") or pet.get("Desc") or ""),
                }
            ]
        }
    if rid == "02-07":
        task = rows(raw["list"]["byKeyword"])[0]
        return {
            "list": {
                "byKeyword": [
                    {
                        "id": number(task["id"]),
                        "name": name(task["name"]),
                        "map": plain(task.get("map") or ""),
                        "target": plain(task.get("target") or "", 145),
                    }
                ]
            }
        }
    if rid == "02-08":
        faction = rows(raw["list"])[0]
        return {
            "list": [
                {
                    "dwForceID": number(faction["dwForceID"]),
                    "szName": name(faction["szName"]),
                    "szDesc": plain(faction.get("szDesc") or ""),
                }
            ]
        }
    if rid == "02-11":
        # Retain a few examples per boss, even when the first boss has hundreds of rows.
        groups = {}
        map_id = int(route.values["map_id"])
        for row in rows(raw):
            require(number(row["MapID"]) == map_id, "MapID")
            boss, item = name(row["BossName"]), name(row["ItemName"])
            if boss not in groups and len(groups) >= 5:
                continue
            items = groups.setdefault(boss, [])
            if len(items) < 5 and item not in items:
                items.append(item)
        return [
            {"MapID": map_id, "BossName": boss, "ItemName": item}
            for boss, items in groups.items()
            for item in items
        ]
    if rid == "02-12":
        bosses = {}
        for row in rows(raw["data"]):
            if row.get("dwNpcID") == 0 and not row.get("szName"):
                continue
            boss = name(row["szName"])
            bosses.setdefault(boss, {"szName": boss, "dwNpcID": number(row["dwNpcID"])})
            if len(bosses) == 2:
                break
        return {"code": 0, "data": rows(list(bosses.values()))}
    row = rows(raw["data"]["list"])[0]
    if rid == "03-06":
        item = {"ID": number(row["ID"]), "Name": name(row.get("DisplayName") or row["Name"])}
    else:
        aliases = row.get("aliases") or []
        require(isinstance(aliases, list), "aliases")
        item = {
            "id": number(row["id"]),
            "name": name(row["name"]),
            "aliases": [name(alias) for alias in aliases[:3]],
        }
    return {"code": 0, "data": {"list": [item]}}


def render(rid: str, data, limit: int) -> list[str]:
    if rid == "02-06":
        pet = data["list"][0]
        return [f"{pet['Name']} · 宠物 {pet['Index']}", pet["OutputDes"]]
    if rid == "02-07":
        task = data["list"]["byKeyword"][0]
        return [f"{task['name']} · 任务 {task['id']}", task["map"], task["target"]]
    if rid == "02-08":
        faction = data["list"][0]
        return [f"{faction['szName']} · 势力 {faction['dwForceID']}", faction["szDesc"]]
    if rid == "02-11":
        groups = {}
        for row in data:
            groups.setdefault(row["BossName"], []).append(row["ItemName"])
        # One example per boss first. Use remaining slots for other drops.
        bosses = list(groups)[:limit]
        spare = limit - len(bosses)
        lines = []
        for boss in bosses:
            items = groups[boss][: 1 + spare]
            spare -= len(items) - 1
            lines.append(f"{boss}　{'、'.join(items)}")
        return lines
    if rid == "02-12":
        return [f"{r['szName']} · NPC {r['dwNpcID']}" for r in data["data"][:limit]]
    item = data["data"]["list"][0]
    if rid == "03-06":
        return [f"{item['Name']} · 地图 {item['ID']}"]
    aliases = "、".join(item["aliases"])
    return [f"{item['name']} · 外观 {item['id']}", f"别名　{aliases}" if aliases else ""]
