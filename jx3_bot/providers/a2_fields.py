"""Validation and plain text extraction for the calendar and encyclopaedia."""

import re
import unicodedata
from html import unescape
from html.parser import HTMLParser

from .routes import ITEM_ID


class PayloadError(ValueError):
    def __init__(self, status: str, field: str = ""):
        self.status = status
        self.field = field
        super().__init__(status)


def require(condition, field: str) -> None:
    if not condition:
        raise PayloadError("format", field)


def present(value, expected: type | tuple[type, ...], field: str):
    if value is None or (isinstance(value, expected) and not value):
        raise PayloadError("empty")
    require(isinstance(value, expected), field)
    return value


def rows(data) -> list[dict]:
    items = present(data, list, "list")
    require(all(isinstance(row, dict) for row in items), "row")
    return items


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hidden = False
        self.game_text = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        elif tag == "text":
            self.game_text = True
            self.parts.extend(value for key, value in attrs if key == "text" and value)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        elif tag == "text":
            self.game_text = False

    def handle_data(self, data):
        if self.hidden:
            return
        if self.game_text:
            # The game also stores fields in the body: <Text>text="..." font=100</Text>.
            fields = re.findall(r'(?:^|\s)text\s*=\s*"([^"]*)"', data, re.IGNORECASE)
            if fields:
                data = " ".join(fields)
        self.parts.append(data)


def plain(value: str, limit: int = 80) -> str:
    require(isinstance(value, str), "text")
    text = value[:8192]
    # Some descriptions arrive fully escaped. In actual markup, let HTMLParser
    # decode entities after parsing quotes so an attribute cannot become body text.
    if "<" not in text:
        text = unescape(text)
    if "<" in text:
        parser = _VisibleTextParser()
        try:
            parser.feed(text)
            parser.close()
        except AssertionError as exc:
            # HTMLParser rejects malformed declarations with AssertionError.
            raise PayloadError("format", "text") from exc
        text = " ".join(parser.parts)
    text = re.sub(r"\[CQ:[^\]]*\]|\\+n|\\+", " ", text, flags=re.IGNORECASE)
    text = text.replace("@", "＠").replace("<", "〈").replace(">", "〉")
    text = "".join(" " if unicodedata.category(c).startswith("C") else c for c in text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def name(value: str) -> str:
    text = plain(value, 44)
    require(text, "name")
    return text


def number(value, *, zero: bool = False) -> int:
    require(type(value) in (str, int) and re.fullmatch(r"[0-9]{1,18}", str(value)), "number")
    n = int(value)
    require(zero or n > 0, "number")
    return n


def item_id(value) -> str:
    require(isinstance(value, str) and ITEM_ID.fullmatch(value), "item_id")
    return value
