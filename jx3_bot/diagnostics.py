"""Plugin-local JSON lines. Never pass messages, parameters, URLs or payloads here."""

from __future__ import annotations

import json
import logging
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from . import __version__


PLUGIN = "jx3_bot"
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 3
_ROOT = Path(__file__).absolute().parent
_logger = logging.getLogger(__name__)
if not _logger.handlers:
    _logger.addHandler(logging.NullHandler())
_sink: ContextVar[Diagnostics | None] = ContextVar("jx3_sink", default=None)
_trace: ContextVar[str] = ContextVar("jx3_trace", default="")

# Keep the schema explicit so an accidental extra keyword cannot export a
# command body, user identifier, raw exception or the complete plugin config.
_FIELDS = {
    "command", "getter", "has_reply", "route", "target_route", "source",
    "http_status", "cached", "field", "action", "count", "deliveries", "sent",
    "invalidated", "attempt", "delay_s", "python", "httpx", "system", "message_type",
    "file_logging", "timeout_s", "max_items",
}


class _LogFile(RotatingFileHandler):
    def handleError(self, record):
        # logging's default prints a raw traceback and discards the failed line.
        # Let Diagnostics fall back to the host for this and subsequent lines.
        raise OSError("JX3 log write failed")


class Diagnostics:
    """One file handle per plugin instance. Never change the host's log level."""

    def __init__(self, host):
        self.host = host
        self.file: _LogFile | None = None

    def open(self, data_dir: Path) -> None:
        directory = data_dir / "logs"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = _LogFile(directory / "jx3.jsonl", encoding="utf-8",
                             maxBytes=MAX_BYTES, backupCount=BACKUPS)

    def close(self) -> None:
        handler, self.file = self.file, None
        if handler is not None:
            try:
                handler.close()
            except OSError as exc:
                self.host.warning(f"[{PLUGIN}] log_close_failed {type(exc).__name__}")

    def write(self, entry: dict) -> None:
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        level = entry["level"]
        if self.file is not None:
            try:
                self.file.handle(logging.LogRecord(PLUGIN, getattr(logging, level), "", 0, line, (), None))
            except (OSError, ValueError) as exc:
                self.close()
                self.host.warning(f"[{PLUGIN}] log_write_failed {type(exc).__name__}")
        if self.file is None or level != "INFO" or entry["event"] == "plugin":
            getattr(self.host, level.lower())(f"[{PLUGIN}] {line}")


_default = Diagnostics(_logger)


@contextmanager
def trace(sink: Diagnostics | None = None, *, fresh: bool = False):
    """Nested requests share a command ID. Independent frames always get a new one."""
    sink_token = _sink.set(sink or _sink.get())
    trace_id = uuid4().hex[:12] if fresh or not _trace.get() else _trace.get()
    token = _trace.set(trace_id)
    try:
        yield trace_id
    finally:
        _trace.reset(token)
        _sink.reset(sink_token)


def error_reply(text: str, limit: int = 500) -> str:
    trace_id = _trace.get()
    if not trace_id:
        return text
    suffix = f"\n排查码 {trace_id}"
    return text[:limit - len(suffix)] + suffix


def record(event: str, status: str, *, level: str = "INFO", started: float | None = None,
           exc: BaseException | None = None, **fields) -> None:
    """Callers supply only fixed labels, registered names, flags and counters."""
    try:
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "version": __version__, "level": level, "event": event, "status": status,
            "trace_id": _trace.get() or uuid4().hex[:12],
        }
        if started is not None:
            entry["elapsed_ms"] = round((perf_counter() - started) * 1000, 2)
        if exc is not None:
            entry["exception"] = type(exc).__name__
            # Never format the exception, its arguments, local variables or source lines.
            frames = []
            for frame, line in traceback.walk_tb(exc.__traceback__):
                code = frame.f_code
                path = Path(code.co_filename)
                if path.is_relative_to(_ROOT):
                    frames.append(f"{path.relative_to(_ROOT).as_posix()}:{line}:{code.co_name}")
            entry["stack"] = frames[-10:]
        entry.update({key: value for key, value in fields.items()
                      if key in _FIELDS and type(value) in (str, bool, int, float)})
        (_sink.get() or _default).write(entry)
    except Exception as error:
        # Even a broken host logging backend must not take down command handling.
        _logger.warning("jx3 diagnostic output failed (%s)", type(error).__name__)


# httpx logs the full URL at INFO, httpcore may log headers at DEBUG. Suppress
# these records only inside this request, without muting concurrent host traffic.
_request: ContextVar[object | None] = ContextVar("jx3_http", default=None)
_http_loggers = tuple(logging.getLogger(name) for name in (
    "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
    "httpcore.proxy", "httpcore.socks", "httpcore.connection_pool",
))


@contextmanager
def private_http():
    marker = object()
    token = _request.set(marker)

    def keep_other_requests(_record):
        return _request.get() is not marker

    try:
        for logger in _http_loggers:
            logger.addFilter(keep_other_requests)
        yield
    finally:
        for logger in _http_loggers:
            logger.removeFilter(keep_other_requests)
        _request.reset(token)

