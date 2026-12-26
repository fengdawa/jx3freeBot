"""Community features require both a site-specific grant and an instance flag."""

SWITCHES = {
    "07-01": ("enable_macro", "宏"),
    "07-02": ("enable_builds", "公开配装"),
    "07-03": ("enable_price_history", "历史价"),
}

# Only add a route after documenting the applicable grant in the D3 review.
# No WebUI/config field can grant permission.
APPROVED: frozenset[str] = frozenset()


def disabled_reason(rid: str, config) -> str:
    if rid in SWITCHES:
        flag, name = SWITCHES[rid]
        if config.get(flag) is not True:
            return f"本实例尚未开放{name}查询。"
        if rid not in APPROVED:
            return f"魔盒的{name}接口调用及转发许可尚未确认，无法启用。"
    if rid.startswith("08-") and config.get("enable_fun") is not True:
        return "本实例尚未开放趣味指令。"
    return ""
