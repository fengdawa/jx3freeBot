"""Fixed HTTPS routes from 指令与接口对照表. Callers supply only named values."""

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote

HOSTS = {
    "01": "www.jx3api.com",
    "02": "node.jx3box.com",
    "03": "node.jx3box.com",
    "04": "data.jx3box.com",
    "05": "calcd.nicemoe.cn",
    "06": "jx3.xoyo.com",
    "07": "cms.jx3box.com",
    "07-03": "next2.jx3box.com",
    "08": "www.jx3api.com",
    "P": "node.jx3box.com",
}

# Curly braces are the entire set of arguments accepted on each route.
ROUTES = {
    "01-01": "/active/calendar?mode=day",
    "01-02": "/active/celebs?name={name}",
    "01-03": "/server/search?server={server}",
    "01-04": "/server/status/check?server={server}&type=1",
    "01-05": "/server/status/check?server={server}&type=2",
    "01-06": "/server/version/check",
    "01-07": "/news/announce?limit=1",
    "01-08": "/news/records?limit=1",
    "01-09": "/skill/rework",
    "01-10": "/exam/search?subject={subject}&limit=1",
    "01-11": "/food/list?name={name}",
    "01-12": "/home/flower?server={server}",
    "01-13": "/battle/records?server={server}",
    "01-14": "/voice/channels?server={server}",
    "02-01": "/item/search?client=std&keyword={keyword}&page={page}&per=2",
    "02-02": "/item_merged/name/{name}?client=std&strict=1&per=2",
    "02-03": "/item/{item_id}?client=std",
    "02-04": "/achievement/search?client=std&keyword={keyword}&per=2",
    "02-05": "/serendipities?client=std&page={page}&per=2",
    "02-06": "/pets?client=std&Name={Name}&per=1",
    "02-07": "/quests?client=std&page={page}&per=1",
    "02-08": "/reputations?keyword={keyword}&per=1",
    "02-09": "/skill/name/{name}?client=std&strict=1&per=1",
    "02-10": "/bps/recipe?client=std&SkillID={SkillID}",
    "02-11": "/fb/drop/v2/{map_id}?client=std",
    "02-12": "/monster/boss?per=2&page={page}",
    "02-13": "/manufactures?client=std&name={name}",
    "02-14": "/manufacture/{type}/{id}?client=std",
    "02-15": "/craft/price?client=std&name={name}",
    "03-01": "/v2/item?client=std&$Name={$Name}&per=2",
    "03-02": "/v2/kungfu/panel?client=std&mount_id={mount_id}",
    "03-03": "/v2/skill/{skill_id}?client=std",
    "03-04": "/v2/icon/{icon_id}?client=std",
    "03-05": "/v2/buff?client=std&per=1",
    "03-06": "/v2/map/list?client=std&per=1",
    "03-07": "/v2/exterior/list?keyword={keyword}&limit=1",
    "04-01": "/data/server/server_cn.json",
    "04-02": "/data/xf/school.json",
    "04-03": "/data/xf/xf.json",
    "04-04": "/data/xf/std/skill_name_id_level.json",
    "04-05": "/data/fb/fb_map.json",
    "04-06": "/data/serendipity/serendipity.json",
    "05-01": "/v1/rotations?spec={spec}",
    "06-01": "/api.php?op=search_api&action=get_customer_article_list&game=jx3&order=auto&num=2&page=1",
    "06-02": "/api.php?op=search_api&action=get_article_list&catid=2458&order_by=inputtime&sort_by=desc&num=2&page=1",
    "06-03": "/api.php?op=search_api&action=get_article_list&catid=2461&order_by=inputtime&sort_by=desc&num=2&page=1",
    "07-01": "/api/cms/posts?type=macro&subtype={subtype}&client=std&per=1&page={page}",
    "07-02": "/api/cms/app/pz?client=std&per=1&page={page}",
    "07-03": "/api/auction/",
    "08-01": "/choice/answer",
    "08-02": "/choice/drink",
    "08-03": "/choice/food",
    "08-04": "/saohua/content",
    "08-05": "/saohua/random",
    "08-06": "/saohua/zhanan",
    "P-01": "/achievement/menus?general=0,1,2,3&client=std",
    "P-02": "/v2/achievement/points?client=std",
    "P-03": "/serendipity/achievements?client=std",
}

RECIPE_TYPES = frozenset({"cooking", "tailoring", "founding", "furniture", "medicine"})
ITEM_ID = re.compile(r"[1-9][0-9]{0,3}_[1-9][0-9]{0,9}")
NUMBERS = {"page", "map_id", "SkillID", "mount_id", "skill_id", "icon_id", "id"}


def host_for(rid: str) -> str:
    return HOSTS[rid] if rid in HOSTS else HOSTS[rid.split("-")[0]]


def ttl(rid: str) -> int:
    if rid in {"01-04", "01-05"}:
        return 30
    if rid in {"01-02", "01-12", "01-13", "01-14"}:
        return 120
    if rid in {"01-06", "01-07", "01-08", "01-09"} or rid.startswith("06-"):
        return 300
    if rid.startswith(("04-", "P-")):
        return 86400
    if rid.startswith(("07-", "08-")):
        return 0
    return 3600  # 01-01 uses next_reset instead.


def normalize(key: str, value: object) -> str:
    if key in NUMBERS and type(value) is int:
        value = str(value)
    if not isinstance(value, str) or any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError(key)
    value = value.strip()
    if key in NUMBERS:
        limit = 10000 if key == "page" else 2_147_483_647
        if not re.fullmatch(r"[1-9][0-9]{0,9}", value) or int(value) > limit:
            raise ValueError(key)
    elif key == "item_id":
        if not ITEM_ID.fullmatch(value):
            raise ValueError(key)
    elif key == "type":
        if value not in RECIPE_TYPES:
            raise ValueError(key)
    elif key == "cursor":
        if not re.fullmatch(r"[A-Za-z0-9_./+=:-]{1,1024}", value):
            raise ValueError(key)
    elif key == "spec":
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value):
            raise ValueError(key)
    else:
        limit = 24 if key == "server" else 100 if key == "subject" else 64
        if not 1 <= len(value) <= limit or value in {".", ".."} or "://" in value:
            raise ValueError(key)
        if key == "$Name" and (value[0] in "~><" or "," in value):
            raise ValueError(key)
    return value


@dataclass(frozen=True)
class Route:
    rid: str
    source: str
    url: str
    values: dict[str, str]
    params: dict[str, str]
    body: dict[str, str] | None = None


def build(rid: str, args: dict) -> Route:
    template = ROUTES[rid]
    if rid == "03-01" and "cursor" in args:
        template += "&cursor={cursor}"
    required = set(re.findall(r"\{([^}]+)\}", template))
    if rid == "07-03":
        required = {"item_id", "server"}
    if rid == "02-01":
        args = {"page": 1, **args}
    if args.keys() != required:
        raise ValueError("parameters")
    values = {k: normalize(k, v) for k, v in args.items()}
    if rid == "02-01" and int(values["page"]) > 5000:
        raise ValueError("page")
    host = host_for(rid)
    base = "https://" + host
    if host == "node.jx3box.com":
        base += "/api/node"
    path, _, query = template.partition("?")
    # Encode path segments and query values independently. No caller-controlled URL.
    path = path.format_map({k: quote(v, safe="") for k, v in values.items()})
    params = {k: v.format_map(values) for k, v in parse_qsl(query)}
    body = {**values, "aggregate_type": "hourly"} if rid == "07-03" else None
    return Route(rid, host, base + path, values, params, body)
