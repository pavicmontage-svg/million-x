"""Pokretanje bota unutar Android aplikacije (Chaquopy).

Kotlin servis zove start(...) jednom; bot i dashboard rade u pozadinskim nitima.
Na mobitelu su dopušteni samo paper i demo mod.
"""
from __future__ import annotations

import json
import ssl
import threading
import time
import traceback
from pathlib import Path

_lock = threading.Lock()
_state = {"engine": None, "dash": None, "thread": None, "error": "", "url": "", "mode": ""}


def _fix_ssl() -> None:
    """Androidov Python ne zna gdje su CA certifikati — koristi certifi."""
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
        ssl._create_default_https_context = lambda: ctx  # noqa: SLF001
    except Exception:
        pass


def start(files_dir: str, mode: str, api_key: str = "", api_secret: str = "",
          tg_token: str = "", tg_chat: str = "", max_notional: float = 15.0) -> str:
    """Pokreni bota; vrati URL dashboarda (s tokenom)."""
    import os

    from .binance_client import BASE_URLS, BinanceFutures
    from .brokers import BinanceBroker, PaperBroker
    from .config import Config, validate
    from .dashboard import Dashboard
    from .engine import Engine
    from .notifier import Notifier
    from .state import Store
    from .util import setup_logging

    with _lock:
        if _state["engine"] is not None and _state["mode"] == mode:
            return _state["url"]
        stop()
        _fix_ssl()
        if mode not in ("paper", "demo"):
            mode = "paper"
        cfg = Config()
        cfg.bot.mode = mode
        cfg.bot.state_dir = str(Path(files_dir) / "state")
        cfg.risk.max_notional_usd = float(max_notional)
        cfg.telegram.enabled = bool(tg_token and tg_chat)
        validate(cfg)
        if tg_token and tg_chat:
            os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"] = tg_token, tg_chat
        state_dir = cfg.state_path / mode
        log = setup_logging(state_dir)
        client = BinanceFutures(BASE_URLS[mode], api_key or None, api_secret or None) if mode == "demo" \
            else BinanceFutures(BASE_URLS["paper"])
        broker = PaperBroker(client, cfg, log) if mode == "paper" else BinanceBroker(client, cfg, log)
        notifier = Notifier(cfg.telegram.enabled, log, prefix="📝 " if mode == "paper" else "🧪 ")
        engine = Engine(cfg, mode, client, broker, Store(state_dir), notifier, log)
        dash = Dashboard(engine, "127.0.0.1", cfg.dashboard.port, state_dir, log)
        dash.start()
        _state.update(engine=engine, dash=dash, error="", url=dash.url, mode=mode)

        def runner():
            while engine.running:
                try:
                    engine.run_forever()
                    return
                except BaseException as e:  # noqa: BLE001 — pokaži grešku na dashboardu i probaj ponovno
                    msg = getattr(e, "code", None) if isinstance(e, SystemExit) else None
                    _state["error"] = str(msg or e)
                    engine.snapshot = {"error": _state["error"], "mode": mode}
                    log.error("Bot se nije pokrenuo: %s\n%s", e, traceback.format_exc())
                    for _ in range(60):
                        if not engine.running:
                            return
                        time.sleep(1)

        t = threading.Thread(target=runner, name="regime-bot", daemon=True)
        t.start()
        _state["thread"] = t
        return dash.url


def stop() -> None:
    eng, dash = _state.get("engine"), _state.get("dash")
    if eng is not None:
        try:
            eng.stop()
            eng.save()
        except Exception:
            pass
    if dash is not None:
        try:
            dash.stop()
            dash.server.server_close()
        except Exception:
            pass
    _state.update(engine=None, dash=None, thread=None, url="", mode="")


def status() -> str:
    eng = _state.get("engine")
    return json.dumps({"running": eng is not None and eng.running, "url": _state.get("url", ""),
                       "error": _state.get("error", ""), "mode": _state.get("mode", "")})
