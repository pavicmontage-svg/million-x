"""Structured JSON logs with secret redaction (spec 0.8: keys never in logs)."""
from __future__ import annotations

import json
import logging
import logging.handlers
import re
import sys
import time
from pathlib import Path
from typing import Iterable, Optional

_SIG_RE = re.compile(r"(signature=)[0-9a-fA-F]{16,}")
_LISTEN_RE = re.compile(r"(listenKey=)[A-Za-z0-9]{16,}")
_TG_RE = re.compile(r"(api\.telegram\.org/bot)[^/\s]+")


class Redactor(logging.Filter):
    """Replaces known secret values and signature/listenKey/bot-token patterns."""

    def __init__(self, secrets: Iterable[str] = ()):
        super().__init__()
        self.secrets = sorted({s for s in secrets if s and len(s) >= 6}, key=len, reverse=True)

    def add(self, *values: str) -> None:
        self.secrets = sorted(set(self.secrets) | {v for v in values if v and len(v) >= 6}, key=len, reverse=True)

    def scrub(self, text: str) -> str:
        for s in self.secrets:
            if s in text:
                text = text.replace(s, "***")
        text = _SIG_RE.sub(r"\1***", text)
        text = _LISTEN_RE.sub(r"\1***", text)
        return _TG_RE.sub(r"\1***", text)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        record.msg = self.scrub(msg)
        record.args = ()
        extra = getattr(record, "data", None)
        if extra is not None:
            record.data = json.loads(self.scrub(json.dumps(extra, default=str)))
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S") + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        data = getattr(record, "data", None)
        if data is not None:
            out["data"] = data
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


class _UtcFormatterMixin:
    converter = staticmethod(time.gmtime)


class UtcJsonFormatter(_UtcFormatterMixin, JsonFormatter):
    pass


class UtcTextFormatter(_UtcFormatterMixin, logging.Formatter):
    pass


_REDACTOR = Redactor()


def redactor() -> Redactor:
    return _REDACTOR


def setup_logging(log_dir: Optional[str | Path] = None, level: int = logging.INFO,
                  secrets: Iterable[str] = (), console: bool = True,
                  extra_handlers: Iterable[logging.Handler] = ()) -> logging.Logger:
    _REDACTOR.add(*secrets)
    root = logging.getLogger("mxbot")
    root.setLevel(level)
    root.propagate = False
    for h in list(root.handlers):
        root.removeHandler(h)
    handlers: list[logging.Handler] = list(extra_handlers)
    if console:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(UtcTextFormatter("%(asctime)sZ %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
        handlers.append(h)
    if log_dir:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(Path(log_dir) / "mxbot.jsonl", maxBytes=20_000_000,
                                                  backupCount=10, encoding="utf-8")
        fh.setFormatter(UtcJsonFormatter())
        handlers.append(fh)
    for h in handlers:
        h.addFilter(_REDACTOR)
        root.addHandler(h)
    # httpx logs full URLs at INFO (query strings incl. signatures, Telegram bot token).
    for noisy in ("httpx", "httpcore", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return root
