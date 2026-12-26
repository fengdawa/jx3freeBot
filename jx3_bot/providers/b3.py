"""B3 item, catalogue and crafting response adapters."""

from .a2_fields import PayloadError, item_id, name, number, plain, present, require, rows
from .routes import RECIPE_TYPES, Route, normalize

IDS = {"02-01", "02-02", "02-03", "02-13", "02-14", "02-15", "03-01"}


def _item(row: dict) -> dict:
    result = {"Name": name(row["Name"]), "id": item_id(row["id"])}
    if row.get("BindType") is not None:
        result["BindType"] = number(row["BindType"], zero=True)
    if row.get("Desc"):
        result["Desc"] = plain(row["Desc"], 120)
    return result


def _recipe(row: dict) -> dict:
    require(row["__TabType"] in RECIPE_TYPES, "__TabType")
    # Validate before caching the list, with exactly the rule used by 02-14.
    try:
        recipe_id = normalize("id", row.get("ID"))
    except ValueError as exc:
        raise PayloadError("format", "recipe_id") from exc
    return {"Name": name(row["Name"]), "ID": int(recipe_id), "__TabType": row["__TabType"]}


def _recipe_detail(row: dict, args: dict) -> dict:
    result = _recipe(row)
    require(result["__TabType"] == args["type"] and str(result["ID"]) == args["id"], "recipe")
    for key in ("CostVigor", "CostStamina"):
        if key in row and row[key] is not None:
            result[key] = 0 if row[key] is False else number(row[key], zero=True)
    require("CostVigor" in result or "CostStamina" in result, "cost")
    for prefix, counts in (("RequireItem", ("Count",)), ("CreateItem", ("Min", "Max"))):
        for i in range(1, 9):
            if not row.get(f"{prefix}Index{i}"):
                continue
            for suffix in ("Type", "Index", *counts):
                key = f"{prefix}{suffix}{i}"
                result[key] = number(row[key], zero=suffix == "Min")
            if prefix == "CreateItem":
                require(result[f"CreateItemMin{i}"] <= result[f"CreateItemMax{i}"], "quantity")
    require("RequireItemIndex1" in row and "CreateItemIndex1" in result, "materials")
    return result


def extract(route: Route, raw):
    rid, args = route.rid, route.values
    if rid == "02-01":
        items = [_item(r) for r in rows(raw["data"]["data"])[:2]]
        return {"code": 200, "data": {"data": items}}
    if rid == "02-02":
        items = [_item(r) for r in rows(raw["list"])[:2]]
        require(all("BindType" in item for item in items), "BindType")
        return {"list": items}
    if rid == "02-03":
        item = _item(present(raw["data"]["item"], dict, "item"))
        require(item["id"] == args["item_id"], "id")
        return {"code": 200, "data": {"item": item}}
    if rid == "02-13":
        return [_recipe(r) for r in rows(raw)[:5]]
    if rid == "02-14":
        return _recipe_detail(raw, args)
    if rid == "02-15":
        prices = []
        for row in rows(raw)[:5]:
            price = row.get("Price")
            prices.append(
                {"Name": name(row["Name"]), "Price": None if price is None else number(price, zero=True)}
            )
        return prices

    data = raw["data"]
    items = [_item(r) for r in rows(data["rows"])[:2]]
    require(type(data["has_more"]) is bool, "has_more")
    cursor = normalize("cursor", data["next_cursor"]) if data["has_more"] else None
    require(not cursor or cursor != args.get("cursor"), "next_cursor")
    return {"code": 0, "data": {"rows": items, "has_more": data["has_more"], "next_cursor": cursor}}


def _quantities(row: dict, prefix: str) -> list[str]:
    entries = []
    for i in range(1, 9):
        if f"{prefix}Index{i}" not in row:
            continue
        key = f"{row[f'{prefix}Type{i}']}_{row[f'{prefix}Index{i}']}"
        if prefix == "CreateItem":
            lo, hi = row[f"CreateItemMin{i}"], row[f"CreateItemMax{i}"]
            amount = str(lo) if lo == hi else f"{lo}–{hi}"
        else:
            amount = str(row[f"RequireItemCount{i}"])
        entries.append(f"{key} × {amount}")
    return entries


def render(rid: str, data, limit: int) -> list[str]:
    if rid == "02-13":
        return [f"{r['Name']}　/jx3 配方详情 {r['__TabType']} {r['ID']}" for r in data[:limit]]
    if rid == "02-14":
        costs = [
            f"{label} {data[key]}"
            for key, label in (("CostVigor", "精力"), ("CostStamina", "体力"))
            if key in data
        ]
        materials = _quantities(data, "RequireItem")
        products = _quantities(data, "CreateItem")

        def summary(items):
            return "、".join(items[:limit]) + (" 等" if len(items) > limit else "")

        return [
            f"{data['Name']} · {data['__TabType']} {data['ID']}",
            "材料　" + (summary(materials) or "无需材料"),
            "消耗　" + "、".join(costs),
            "产出　" + summary(products),
        ]
    if rid == "02-15":
        return [
            r["Name"] + " · " + ("暂无标价" if r["Price"] is None else f"{r['Price']} 铜")
            for r in data[:limit]
        ]
    if rid == "02-01":
        items = data["data"]["data"]
    elif rid == "02-02":
        items = data["list"]
    elif rid == "02-03":
        items = [data["data"]["item"]]
    else:
        items = data["data"]["rows"]
    lines = []
    for item in items[:limit]:
        text = f"{item['Name']} · {item['id']}"
        if "BindType" in item:
            text += f" · 绑定类型 {item['BindType']}"
        if rid in {"02-01", "02-03"} and item.get("Desc"):
            text += "　" + item["Desc"]
        lines.append(text)
    if rid == "03-01" and data["data"]["has_more"]:
        lines.append("继续查询请发 /jx3 物品库 下一页")
    return lines
