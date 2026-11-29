"""Bridge for the Android app (Chaquopy). Kotlin calls `run_job` on a background thread.

* secrets come from the app's encrypted storage as JSON (never written to disk here)
* progress is written line by line to <home>/logs/job.log, which the UI tails
* a file <home>/cancel.flag asks a running job to stop (cleanup still runs)
"""
from __future__ import annotations

import asyncio
import json
import logging
import platform
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import Secrets, load_settings
from .monitoring.logs import setup_logging

log = logging.getLogger("mxbot.android")


def _settings(home: Path, overrides: dict[str, Any]):
    d = str(home / "data")
    base = {"general": {"data_dir": d, "db_path": f"{d}/mxbot.sqlite", "log_dir": str(home / "logs"),
                        "report_dir": f"{d}/reports", "lock_path": f"{d}/mxbot.lock"}}
    from .config.loader import deep_merge
    return load_settings("packaged", deep_merge(base, overrides or {}))


class _JobLogHandler(logging.Handler):
    def __init__(self, path: Path):
        super().__init__(logging.INFO)
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(self.format(record) + "\n")
        except Exception:
            pass


def run_job(job: str, args_json: str, secrets_json: str, home_dir: str) -> str:
    home = Path(home_dir)
    args = json.loads(args_json or "{}")
    secrets = Secrets.from_mapping(json.loads(secrets_json or "{}"))
    cancel_flag = home / "cancel.flag"
    cancel_flag.unlink(missing_ok=True)
    job_log = _JobLogHandler(home / "logs" / "job.log")
    try:
        settings = _settings(home, args.get("overrides") or {})
        setup_logging(settings.general.log_dir, secrets=secrets.secret_values(), console=False,
                      extra_handlers=[job_log])
        fn = JOBS.get(job)
        if fn is None:
            return json.dumps({"ok": False, "error": f"unknown job {job}"})
        log.info("job %s started (mxbot %s)", job, __version__)
        result = asyncio.run(fn(settings, secrets, args, lambda: cancel_flag.exists()))
        log.info("job %s finished", job)
        return json.dumps({"ok": True, **result}, ensure_ascii=False, default=str)
    except Exception as e:
        log.error("job %s failed: %s", job, e)
        return json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}",
                           "trace": traceback.format_exc()[-2000:]}, ensure_ascii=False)


# ---- jobs -----------------------------------------------------------------------

async def job_selftest(settings, secrets, args, cancelled) -> dict[str, Any]:
    """Proves the embedded Python has everything the bot needs."""
    from .data.store import has_parquet
    from .exchange.binance.signing import hmac_sha256_hex
    from .runtime.clock import fmt_dual
    import httpx
    import numpy
    import pandas
    import pydantic
    import websockets
    checks = {
        "python": sys.version.split()[0], "platform": platform.platform(),
        "mxbot": __version__, "pydantic": pydantic.VERSION, "httpx": httpx.__version__,
        "websockets": websockets.__version__, "numpy": numpy.__version__, "pandas": pandas.__version__,
        "parquet": has_parquet(),
        "signature_ok": hmac_sha256_hex("NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j",
                                        "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1"
                                        "&recvWindow=5000&timestamp=1499827319559")
        == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71",
        "timezone_ok": fmt_dual(1782907200000).endswith("(14:00:00 Europe/Zagreb)"),
        "has_demo_keys": secrets.has_demo_keys(), "has_telegram": secrets.has_telegram(),
    }
    for k, v in checks.items():
        log.info("%s: %s", k, v)
    return {"checks": checks}


async def job_config(settings, secrets, args, cancelled) -> dict[str, Any]:
    return {"config": json.loads(settings.json()), "secrets": secrets.describe()}


async def job_preflight(settings, secrets, args, cancelled) -> dict[str, Any]:
    from .exchange.binance import make_clients
    from .monitoring.notify import make_notifier
    from .runtime.preflight import startup_gate
    from .storage import Store
    if not secrets.has_demo_keys():
        raise ValueError("upiši Binance demo API ključ u Postavkama")
    c = make_clients(settings, secrets)
    try:
        await c.futures.sync_time()
        await c.spot.sync_time()
        bal = await c.futures.balances()
        usdt = next((b for b in bal if b.asset == "USDT"), None)
        notifier = make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token,
                                 secrets.telegram_chat_id)
        fa = await startup_gate(c.futures, c.spot, Store(settings.general.db_path), notifier)
        log.info(fa.summary())
        return {"clean": fa.clean, "summary": fa.summary(), "items": fa.lines(),
                "usdt_margin_balance": str(usdt.margin_balance) if usdt else None}
    finally:
        await c.aclose()


async def job_integration(settings, secrets, args, cancelled) -> dict[str, Any]:
    from .integration.demo_suite import SuiteOptions, run_demo_suite
    from .monitoring.notify import make_notifier
    from .runtime.lock import InstanceLock
    known = SuiteOptions.__dataclass_fields__
    opts = SuiteOptions(**{k: v for k, v in (args.get("options") or {}).items() if k in known})
    with InstanceLock(settings.general.lock_path):
        report = await run_demo_suite(settings, secrets, opts, cancel=cancelled)
    j, m = report.save(settings.general.report_dir)
    n = make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token, secrets.telegram_chat_id)
    await n.send(report.short_summary(), "info" if report.ok else "warning")
    return {"report": report.to_dict(), "markdown": report.to_markdown(), "json_path": str(j), "md_path": str(m)}


async def job_telegram_test(settings, secrets, args, cancelled) -> dict[str, Any]:
    from .monitoring.notify import TelegramNotifier
    if not secrets.telegram_bot_token:
        raise ValueError("upiši Telegram token u Postavkama")
    tg = TelegramNotifier(secrets.telegram_bot_token, secrets.telegram_chat_id or "0")
    try:
        if args.get("find_chat_id"):
            ids = await tg.get_updates_chat_ids()
            for cid, name in ids:
                log.info("chat id %s (%s)", cid, name)
            return {"chat_ids": [{"id": cid, "name": name} for cid, name in ids]}
        ok = await tg.send("Test poruka iz Android aplikacije: Telegram obavijesti rade. ✅")
        if not ok:
            raise RuntimeError(tg.last_error)
        return {"sent": True}
    finally:
        await tg.aclose()


async def job_download_sample(settings, secrets, args, cancelled) -> dict[str, Any]:
    """Small real download (proves data.binance.vision + storage work on the phone)."""
    from .data.vision import Dataset, VisionDownloader
    months = int(args.get("months", 3))
    symbol = args.get("symbol", "BTCUSDT")
    dl = VisionDownloader(settings.general.data_dir)
    try:
        start = (date.today().replace(day=1) - timedelta(days=31 * months)).replace(day=1)
        reports = []
        for ds in (Dataset("um", "klines", symbol, "4h"), Dataset("um", "markPriceKlines", symbol, "4h"),
                   Dataset("um", "fundingRate", symbol)):
            if cancelled():
                break
            rep = await dl.download(ds, start)
            log.info("%s: %s rows, %s gaps, output %s", rep.dataset, rep.rows, len(rep.gaps), rep.output)
            reports.append(rep.to_dict())
        return {"datasets": reports}
    finally:
        await dl.aclose()


async def job_status(settings, secrets, args, cancelled) -> dict[str, Any]:
    from .storage import Store
    from .storage.db import LiveState
    from .runtime.clock import now_ms
    out: dict[str, Any] = {}
    data = Path(settings.general.data_dir)
    for mode in ("paper", "demo"):
        st = data / f"status-{mode}.json"
        hb = data / f"heartbeat-{mode}"
        db = settings.general.db_path if mode == "demo" else str(data / "paper.sqlite")
        store = Store(db) if Path(db).exists() else None
        trades = LiveState(store).trades() if store else []
        signals = [{"ts": r["ts_ms"], **r["data"]} for r in store.audit_rows("signal", limit=15)] if store else []
        out[mode] = {"status": json.loads(st.read_text()) if st.exists() else None,
                     "heartbeat_age_s": (now_ms() - int(hb.read_text())) / 1000 if hb.exists() else None,
                     "trades": trades[-20:], "n_trades": len(trades), "signals": signals,
                     "avg_r": sum(t["r"] for t in trades) / len(trades) if trades else None,
                     "pnl": sum(t["pnl_net"] for t in trades)}
    return out


async def job_kill(settings, secrets, args, cancelled) -> dict[str, Any]:
    from .exchange.binance import make_clients
    from .live.kill import kill_all
    from .monitoring.notify import make_notifier
    from .storage import Store
    Path(settings.general.data_dir).mkdir(parents=True, exist_ok=True)
    (Path(settings.general.data_dir) / "KILL").write_text("android")
    if not secrets.has_demo_keys():
        return {"report": {"clean": True, "note": "paper only (no keys)"}}
    c = make_clients(settings, secrets)
    try:
        await c.futures.sync_time()
        n = make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token, secrets.telegram_chat_id)
        return {"report": await kill_all(c.futures, Store(settings.general.db_path), n, "owner (Android app)")}
    finally:
        await c.aclose()


def run_bot(mode: str, secrets_json: str, home_dir: str) -> str:
    """Long-running: the trading bot inside the Android foreground service. Returns when the
    STOP-<mode> file appears (button 'Zaustavi'), the kill switch fires, or on a fatal error."""
    home = Path(home_dir)
    secrets = Secrets.from_mapping(json.loads(secrets_json or "{}"))
    job_log = _JobLogHandler(home / "logs" / f"bot-{mode}.log")
    try:
        settings = _settings(home, {})
        setup_logging(settings.general.log_dir, secrets=secrets.secret_values(), console=False,
                      extra_handlers=[job_log])
        from .live.runtime import BotRuntime
        (Path(settings.general.data_dir) / f"STOP-{mode}").unlink(missing_ok=True)
        asyncio.run(BotRuntime(settings, secrets, mode).run())
        return json.dumps({"ok": True})
    except Exception as e:
        log.exception("bot %s stopped with an error", mode)
        return json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"})


def request_stop(mode: str, home_dir: str) -> None:
    d = Path(home_dir) / "data"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"STOP-{mode}").write_text("stop")


JOBS: dict[str, Callable[..., Any]] = {
    "status": job_status,
    "kill": job_kill,
    "selftest": job_selftest,
    "config": job_config,
    "preflight": job_preflight,
    "integration": job_integration,
    "telegram_test": job_telegram_test,
    "download_sample": job_download_sample,
}
