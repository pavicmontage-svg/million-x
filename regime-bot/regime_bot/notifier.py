"""Telegram obavijesti (opcionalno). Token i chat id čitaju se iz varijabli okoline:
TELEGRAM_BOT_TOKEN i TELEGRAM_CHAT_ID. Slanje ide u pozadinskoj niti da ne koči bota."""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
import urllib.parse
import urllib.request


class Notifier:
    def __init__(self, enabled: bool, log: logging.Logger, prefix: str = ""):
        self.log = log
        self.prefix = prefix
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        self.chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        self.enabled = bool(enabled and self.token and self.chat_id)
        if enabled and not self.enabled:
            log.warning("Telegram je uključen u postavkama, ali nedostaju TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
        self.q: queue.Queue[str] = queue.Queue(maxsize=200)
        if self.enabled:
            threading.Thread(target=self._worker, name="telegram", daemon=True).start()

    def send(self, text: str) -> None:
        if not self.enabled:
            return
        try:
            self.q.put_nowait(f"{self.prefix}{text}")
        except queue.Full:
            pass

    def _worker(self) -> None:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        while True:
            text = self.q.get()
            data = urllib.parse.urlencode({"chat_id": self.chat_id, "text": text[:4000],
                                           "disable_web_page_preview": "true"}).encode()
            try:
                urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=10).read()
            except Exception as e:  # nikad ne ruši bota zbog obavijesti
                self.log.warning("Telegram nije poslan: %s", e)
            time.sleep(1.1)
