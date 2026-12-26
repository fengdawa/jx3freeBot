"""纯文本输出工具。

输出层不依赖 旧宿主，这样命令解析和格式化可以在断网环境中单独测试。
所有来自上游的文本都会先经过清理，再限制消息长度。
"""

from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import Any, Iterable, Mapping

from .diagnostics import record


DEFAULT_MAX_CHARS = 500


class _HTMLTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def clean_text(value: Any) -> str:
    """删除 HTML、控制字符和多余空白，返回可发送的文本。"""

    if value is None:
        return ""
    text = str(value)
    parser = _HTMLTextParser()
    try:
        parser.feed(text)
        parser.close()
        text = "".join(parser.parts)
    except Exception as exc:
        record("render", "html_fallback", level="WARNING", exc=exc)
        # HTML 解析失败时也不把原始控制内容发给聊天平台。
        text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def truncate(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """按字符数截断消息，保留一个明确的截断提示。"""

    text = clean_text(text)
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    suffix = "\n……内容过长，已截短"
    if max_chars <= len(suffix):
        return text[:max_chars]
    return text[: max_chars - len(suffix)].rstrip() + suffix


def _first(mapping: Mapping[str, Any], *keys: str, default: Any = "") -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return default


def _as_rows(value: Any) -> list[Mapping[str, Any] | Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, Mapping):
        for key in ("list", "rows", "data", "records", "items", "food", "medicine", "foods", "medicines"):
            candidate = value.get(key)
            if isinstance(candidate, (list, tuple)):
                return list(candidate)
        return [value]
    return [] if value in (None, "") else [value]


def render_help(topic: str | None = None, *, enabled_categories: Iterable[str],
                examples: Mapping[str, Iterable[str]] | None = None,
                max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """渲染动态帮助，只列出当前已经注册且开启的能力。"""

    categories = list(dict.fromkeys(str(item) for item in enabled_categories if item))
    examples = examples or {}
    if topic:
        topic = clean_text(topic)
        if topic not in examples:
            available = "、".join(categories) or "暂无"
            return truncate(f"没有“{topic}”帮助。可用分类：{available}\n请发送 /jx3 帮助", max_chars)
        lines = [f"剑三助手 · {topic}"]
        for item in examples[topic]:
            lines.append(f"/jx3 {clean_text(item)}")
        return truncate("\n".join(lines), max_chars)

    lines = ["剑三助手帮助", "发送 /jx3 帮助 <分类> 查看示例"]
    if categories:
        lines.append("可用分类：" + "、".join(categories))
    for category in categories:
        sample = list(examples.get(category, ()))
        if sample:
            lines.append(f"{category}：" + "、".join(f"/jx3 {clean_text(x)}" for x in sample[:3]))
    return truncate("\n".join(lines), max_chars)


def render_status(snapshot: Mapping[str, Any], *, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """渲染管理员状态摘要，过滤配置原文和身份标识。"""

    sources = snapshot.get("sources", {}) if isinstance(snapshot, Mapping) else {}
    lines = ["剑三助手状态"]
    if isinstance(snapshot, Mapping):
        lines.append("版本：" + clean_text(snapshot.get("version", "未知")))
        lines.append("QQ 连接：" + ("已连接" if snapshot.get("qq_connected") else "未连接"))
        lines.append("游戏事件连接：" + ("已连接" if snapshot.get("event_connected") else "未连接"))
        lines.append("缓存条目：" + str(snapshot.get("cache_entries", 0)))
        lines.append(f"缓存命中：{snapshot.get('cache_hits', 0)}　合并请求：{snapshot.get('coalesced', 0)}")
        switches = snapshot.get("switches")
        if isinstance(switches, Mapping):
            enabled = [clean_text(key) for key, value in switches.items() if value]
            disabled = [clean_text(key) for key, value in switches.items() if not value]
            if enabled:
                lines.append("已开启：" + "、".join(enabled))
            if disabled:
                lines.append("已关闭：" + "、".join(disabled))
    if isinstance(sources, Mapping):
        for name, info in sources.items():
            if not isinstance(info, Mapping):
                continue
            state = "成功" if info.get("ok") else "未成功"
            when = clean_text(info.get("last_success", "暂无记录"))
            lines.append(f"{clean_text(name)}：{state}（{when}）")
    if isinstance(snapshot, Mapping) and snapshot.get("disabled_features"):
        disabled = "、".join(clean_text(x) for x in snapshot["disabled_features"])
        lines.append("关闭能力：" + disabled)
    return truncate("\n".join(lines), max_chars)


def render_query(title: str, *, lines: Iterable[str] = (), source: str = "",
                 fetched_at: str = "", max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """统一查询结果的标题、条目、来源和查询时间。"""

    output = [clean_text(title)]
    output.extend(f"· {clean_text(item)}" for item in lines if clean_text(item))
    if source:
        output.append("来源：" + clean_text(source))
    if fetched_at:
        output.append("查询于：" + clean_text(fetched_at))
    return truncate("\n".join(output), max_chars)


def render_error(message: str, *, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    return truncate(clean_text(message), max_chars)


def render_rows(title: str, rows: Any, *, source: str = "", fetched_at: str = "",
                max_items: int = 5, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """把常见的列表回包压缩成短文本，字段缺失时跳过该条。"""

    lines: list[str] = []
    for row in _as_rows(rows)[: max(1, max_items)]:
        if isinstance(row, Mapping):
            text = _first(row, "title", "name", "question", "content", "text", "desc")
            detail = _first(row, "answer", "date", "time", "location", "server", "ver")
            url = _first(row, "url", "link", "href", "address")
            if text and detail:
                line = f"{clean_text(text)}（{clean_text(detail)}）"
                if url:
                    line += " " + clean_text(url)
                lines.append(line)
            elif text:
                line = clean_text(text)
                if url:
                    line += " " + clean_text(url)
                lines.append(line)
            else:
                pairs = [f"{clean_text(k)}={clean_text(v)}" for k, v in row.items() if v not in (None, "")]
                if pairs:
                    lines.append("，".join(pairs[:3]))
        elif row not in (None, ""):
            lines.append(clean_text(row))
    if not lines:
        lines.append("暂无匹配资料")
    return render_query(title, lines=lines, source=source, fetched_at=fetched_at, max_chars=max_chars)
