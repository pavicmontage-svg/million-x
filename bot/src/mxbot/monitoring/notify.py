"""Notifications: Telegram (token + chat id in .env) and console.

A failing notifier never breaks trading: errors are logged (token redacted) and the
call returns False.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Iterable, Optional, Protocol

import httpx

log = logging.getLogger("mxbot.notify")

LEVEL_PREFIX = {"info": "ℹ️", "trade": "📈", "warning": "⚠️", "error": "🛑", "critical": "🚨"}
TELEGRAM_MAX = 4000


class Notifier(Protocol):
    async def send(self, text: str, level: str = "info") -> bool: ...


class ConsoleNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, text: str, level: str = "info") -> bool:
        self.sent.append((level, text))
        log.log(logging.WARNING if level in ("warning", "error", "critical") else logging.INFO,
                "[notify:%s] %s", level, text)
        return True


class TelegramNotifier:
    API = "https://api.telegram.org"

    def __init__(self, token: str, chat_id: str, *, client: Optional[httpx.AsyncClient] = None,
                 min_interval_s: float = 1.0, prefix: str = "MILLION-X"):
        self._token = token
        self.chat_id = chat_id
        self._client = client or httpx.AsyncClient(timeout=10)
        self._own = client is None
        self.min_interval_s = min_interval_s
        self.prefix = prefix
        self._last = 0.0
        self._lock = asyncio.Lock()
        self.last_error = ""

    async def aclose(self) -> None:
        if self._own:
            await self._client.aclose()

    async def send(self, text: str, level: str = "info") -> bool:
        body = f"{LEVEL_PREFIX.get(level, '')} {self.prefix}\n{text}".strip()
        if len(body) > TELEGRAM_MAX:
            body = body[:TELEGRAM_MAX - 20] + "\n…(skraćeno)"
        async with self._lock:
            wait = self.min_interval_s - (time.monotonic() - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                r = await self._client.post(f"{self.API}/bot{self._token}/sendMessage",
                                            json={"chat_id": self.chat_id, "text": body,
                                                  "disable_web_page_preview": True})
                self._last = time.monotonic()
                data = r.json() if r.content else {}
                if r.status_code == 200 and data.get("ok"):
                    return True
                self.last_error = f"HTTP {r.status_code}: {data.get('description', r.text[:200])}"
            except (httpx.HTTPError, ValueError) as e:
                self.last_error = f"{type(e).__name__}: {e}"
            log.error("telegram send failed: %s", self.last_error.replace(self._token, "***"))
            return False

    async def get_updates_chat_ids(self) -> list[tuple[str, str]]:
        """Helper for setup: chat ids that recently wrote to the bot (after /start)."""
        r = await self._client.get(f"{self.API}/bot{self._token}/getUpdates")
        out = []
        for u in (r.json() or {}).get("result", []):
            chat = (u.get("message") or u.get("channel_post") or {}).get("chat") or {}
            if "id" in chat:
                out.append((str(chat["id"]), chat.get("username") or chat.get("title") or chat.get("first_name", "")))
        return out


class MultiNotifier:
    def __init__(self, notifiers: Iterable[Notifier]):
        self.notifiers = list(notifiers)

    async def send(self, text: str, level: str = "info") -> bool:
        results = await asyncio.gather(*(n.send(text, level) for n in self.notifiers), return_exceptions=True)
        return any(r is True for r in results)


def make_notifier(telegram_enabled: bool, token: str, chat_id: str) -> MultiNotifier:
    ns: list[Notifier] = [ConsoleNotifier()]
    if telegram_enabled and token and chat_id:
        ns.append(TelegramNotifier(token, chat_id))
    return MultiNotifier(ns)
