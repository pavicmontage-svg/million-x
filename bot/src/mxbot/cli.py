"""Command line interface (spec 4).

Phase 1 implements: config-check, download-data, preflight, integration-test, telegram-test.
Trading commands exist but refuse to run until their phase is built.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import date
from pathlib import Path
from typing import Any, Optional, Sequence

from . import __version__
from .config import Secrets, Settings, load_settings
from .monitoring.logs import setup_logging
from .runtime.clock import now_ms

log = logging.getLogger("mxbot.cli")

NOT_YET: dict[str, str] = {}


def _default_config() -> Optional[str]:
    if Path("config/settings.json").exists():
        return "config/settings.json"
    if Path("config/settings.yaml").exists():
        try:
            import yaml  # noqa: F401
            return "config/settings.yaml"
        except ImportError:
            pass
    # no file / no PyYAML: the packaged copy of config/settings.yaml (kept equal by a test)
    return "packaged"


def load(args: argparse.Namespace) -> tuple[Settings, Secrets]:
    cfg = args.config or _default_config()
    overrides: dict[str, Any] = {}
    if getattr(args, "data_dir", None):
        d = args.data_dir
        overrides["general"] = {"data_dir": d, "db_path": f"{d}/mxbot.sqlite", "log_dir": f"{d}/logs",
                                "report_dir": f"{d}/reports", "lock_path": f"{d}/mxbot.lock"}
    settings = load_settings(cfg, overrides)
    secrets = Secrets.load(args.env)
    setup_logging(settings.general.log_dir, level=logging.DEBUG if args.verbose else logging.INFO,
                  secrets=secrets.secret_values())
    return settings, secrets


# ---- commands -------------------------------------------------------------------

def cmd_config_check(args: argparse.Namespace) -> int:
    settings, secrets = load(args)
    print(json.dumps({"config": json.loads(settings.json()), "secrets": secrets.describe()}, indent=2,
                     ensure_ascii=False))
    return 0


def cmd_download_data(args: argparse.Namespace) -> int:
    from .data.vision import PRESETS, VisionDownloader, datasets_for
    settings, _ = load(args)
    if args.preset:
        p = PRESETS[args.preset]
        market, symbols, kinds, intervals, start = p["market"], p["symbols"], p["kinds"], p["intervals"], p["start"]
    else:
        market = args.market
        symbols, kinds, intervals = args.symbols.split(","), args.kinds.split(","), args.intervals.split(",")
        start = args.start
    symbols = args.symbols.split(",") if (args.preset and args.symbols) else symbols
    start_d = date.fromisoformat(args.start or start)
    end_d = date.fromisoformat(args.end) if args.end else None
    sets = datasets_for(symbols, kinds, intervals, market)

    async def run() -> list[dict[str, Any]]:
        dl = VisionDownloader(settings.general.data_dir)
        try:
            out = []
            for ds in sets:
                rep = await dl.download(ds, start_d, end_d)
                d = rep.to_dict()
                out.append(d)
                print(f"{rep.dataset:45s} rows={rep.rows:>9} gaps={d['gap_count']:>3} missing_bars={d['missing_bars']:>6}"
                      f" files={rep.files_ok:>4} missing_files={len(rep.files_missing):>3}"
                      f" checksum_fail={len(rep.checksum_failures)}"
                      + (f" funding_intervals_h={rep.funding_intervals_h}" if rep.funding_intervals_h else ""))
            return out
        finally:
            await dl.aclose()

    reports = asyncio.run(run())
    rd = Path(settings.general.report_dir)
    rd.mkdir(parents=True, exist_ok=True)
    path = rd / f"data-quality-{now_ms()}.json"
    path.write_text(json.dumps(reports, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nIzvještaj o kvaliteti podataka: {path}")
    return 0 if all(not r["checksum_failures"] for r in reports) else 1


def cmd_preflight(args: argparse.Namespace) -> int:
    from .exchange.binance import make_clients
    from .monitoring.notify import make_notifier
    from .runtime.preflight import startup_gate
    from .storage import Store
    settings, secrets = load(args)
    if not secrets.has_demo_keys():
        print("Nedostaju BINANCE_DEMO_API_KEY / BINANCE_DEMO_API_SECRET u .env")
        return 2

    async def run() -> int:
        c = make_clients(settings, secrets)
        notifier = make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token,
                                 secrets.telegram_chat_id)
        try:
            await c.futures.sync_time()
            await c.spot.sync_time()
            fa = await startup_gate(c.futures, c.spot, Store(settings.general.db_path), notifier)
            print(fa.summary())
            return 0 if fa.clean else 3
        finally:
            await c.aclose()
    return asyncio.run(run())


def cmd_integration_test(args: argparse.Namespace) -> int:
    from .integration.demo_suite import SuiteOptions, run_demo_suite
    from .monitoring.notify import make_notifier
    from .runtime.lock import AlreadyRunning, InstanceLock
    settings, secrets = load(args)
    opts = SuiteOptions(orders=args.orders, spot_orders=args.spot_orders, transfer=args.transfer,
                        apply_settings=args.apply_settings, symbol=args.symbol, spot_symbol=args.spot_symbol,
                        compare_live_exchange_info=not args.no_live_compare)
    if (opts.orders or opts.spot_orders or opts.transfer or opts.apply_settings) and not args.yes:
        print("Test će na DEMO računu otvoriti i zatvoriti male pozicije/naloge"
              f" ({opts.symbol}, oko 115 USDT nominale, poluga 3x).")
        if input("Upiši DEMO za potvrdu: ").strip() != "DEMO":
            print("Prekinuto.")
            return 2
    try:
        lock = InstanceLock(settings.general.lock_path).acquire()
    except AlreadyRunning as e:
        print(f"Bot ili drugi test već radi: {e}")
        return 2
    try:
        report = asyncio.run(run_demo_suite(settings, secrets, opts))
    finally:
        lock.release()
    j, m = report.save(settings.general.report_dir)
    print("\n" + report.to_markdown())
    print(f"Izvještaj: {m}\nJSON: {j}")

    async def notify() -> None:
        n = make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token, secrets.telegram_chat_id)
        await n.send(report.short_summary(), "info" if report.ok else "warning")
    asyncio.run(notify())
    return 0 if report.ok else 1


def cmd_telegram_test(args: argparse.Namespace) -> int:
    from .monitoring.notify import TelegramNotifier
    settings, secrets = load(args)
    if not secrets.telegram_bot_token:
        print("TELEGRAM_BOT_TOKEN nije postavljen u .env (vidi docs/TELEGRAM.md)")
        return 2

    async def run() -> int:
        tg = TelegramNotifier(secrets.telegram_bot_token, secrets.telegram_chat_id or "0")
        try:
            if args.find_chat_id or not secrets.telegram_chat_id:
                ids = await tg.get_updates_chat_ids()
                if not ids:
                    print("Nema poruka botu. Pošalji botu /start u Telegramu pa pokreni ponovno.")
                    return 2
                for cid, name in ids:
                    print(f"TELEGRAM_CHAT_ID={cid}   ({name})")
                return 0
            ok = await tg.send("Test poruka: Telegram obavijesti rade. ✅", "info")
            print("Poslano." if ok else f"Nije poslano: {tg.last_error}")
            return 0 if ok else 1
        finally:
            await tg.aclose()
    return asyncio.run(run())


def cmd_backtest(args: argparse.Namespace) -> int:
    settings, _ = load(args)
    data_dir = settings.general.data_dir
    out_root = Path(args.out)
    if args.strategy in ("A", "all"):
        from .research import strategy_a
        r = strategy_a.run(settings, data_dir, str(out_root / "strategy_a"))
        print("A:", "PROLAZI" if r["acceptance"]["passed"] else "NE PROLAZI", r["acceptance"]["reasons"])
    if args.strategy in ("C", "all"):
        from .research import strategy_c
        r = strategy_c.run(settings, data_dir, str(out_root / "strategy_c"))
        for sub, part in r["parts"].items():
            print(f"{sub}:", "PROLAZI" if part["acceptance"]["passed"] else "NE PROLAZI", part["acceptance"]["reasons"])
    if args.strategy in ("B", "all"):
        from .research import strategy_b
        r = strategy_b.run(settings, data_dir, str(out_root / "strategy_b"))
        print("B:", "PROLAZI" if r["acceptance"]["passed"] else "NE PROLAZI", r["acceptance"]["reasons"])
    if args.strategy in ("portfolio", "all"):
        from .research import portfolio
        r = portfolio.run(settings, data_dir, str(out_root / "portfolio"))
        print("Portfelj MC p95 max DD:", r.get("mc_p95_dd"))
    from .research import compare
    cmp = compare.build(str(out_root))
    print("Najuspješnija:", cmp["best"] or "nijedna ne prolazi kriterije")
    print(f"Izvještaji: {out_root} (usporedba: COMPARISON.md)")
    return 0


def cmd_run_bot(args: argparse.Namespace) -> int:
    from .live.runtime import BotRuntime
    settings, secrets = load(args)
    mode = args.command
    if mode == "demo" and not secrets.has_demo_keys():
        print("Nedostaju BINANCE_DEMO_API_KEY / BINANCE_DEMO_API_SECRET u .env")
        return 2
    bot = BotRuntime(settings, secrets, mode)
    try:
        asyncio.run(bot.run())
    except KeyboardInterrupt:
        pass
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from .storage import Store
    from .storage.db import LiveState
    settings, _ = load(args)
    for mode in ("demo", "paper"):
        p = Path(settings.general.data_dir) / f"status-{mode}.json"
        hb = Path(settings.general.data_dir) / f"heartbeat-{mode}"
        if not p.exists():
            continue
        st = json.loads(p.read_text())
        age = (now_ms() - int(hb.read_text())) / 1000 if hb.exists() else None
        print(f"=== {mode}: heartbeat prije {age:.0f} s" if age is not None else f"=== {mode}: nema heartbeata")
        print(f"podaci OK: {st.get('data_ok')}, user stream: {st.get('user_stream_ok')}, blokirano: {st.get('blocked')}")
        g = st.get("governor") or {}
        print(f"vrh kapitala {g.get('peak')}, dnevni limit {g.get('daily_blocked')}, pola rizika "
              f"{g.get('half_risk') or g.get('restart_half_until') is not None}, kill {g.get('killed')}")
        for pos in st.get("positions", []):
            print(f"  {pos['strategy']} {pos['symbol']} {'LONG' if pos['side'] > 0 else 'SHORT'} {pos['qty']} @ "
                  f"{pos['entry_price']} stop {pos['stop']} (cilj {pos.get('target')})")
        db = settings.general.db_path if mode == "demo" else str(Path(settings.general.data_dir) / "paper.sqlite")
        tr = LiveState(Store(db)).trades()
        if tr:
            print(f"  zatvorenih tradeova: {len(tr)}, prosj. R {sum(t['r'] for t in tr) / len(tr):+.3f}, "
                  f"PnL {sum(t['pnl_net'] for t in tr):+.2f} USDT")
    return 0


def cmd_kill(args: argparse.Namespace) -> int:
    from .exchange.binance import make_clients
    from .live.kill import kill_all
    from .monitoring.notify import make_notifier
    from .storage import Store
    settings, secrets = load(args)
    Path(settings.general.data_dir, "KILL").write_text(str(now_ms()))     # a running bot stops too

    async def run() -> int:
        c = make_clients(settings, secrets)
        n = make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token, secrets.telegram_chat_id)
        try:
            await c.futures.sync_time()
            rep = await kill_all(c.futures, Store(settings.general.db_path), n, "owner command `kill`")
            print(json.dumps(rep, indent=1, ensure_ascii=False))
            return 0 if rep["clean"] else 1
        finally:
            await c.aclose()
    return asyncio.run(run())


def cmd_restart(args: argparse.Namespace) -> int:
    from .live.kill import KILLED_KEY
    from .risk import GovernorConfig, RiskGovernor
    from .storage import Store
    from .storage.db import LiveState
    settings, secrets = load(args)
    if not args.reset_peak:
        print("Ponovno pokretanje nakon kill switcha ide samo s --reset-peak (vlasnikova izričita komanda).")
        return 2
    eq = args.equity
    if eq is None:
        from .exchange.binance import make_clients

        async def read() -> float:
            c = make_clients(settings, secrets)
            try:
                await c.futures.sync_time()
                acc = await c.futures.account()
                return float(acc.get("totalMarginBalance", 0))
            finally:
                await c.aclose()
        eq = asyncio.run(read())
    for db in (settings.general.db_path, str(Path(settings.general.data_dir) / "paper.sqlite")):
        store = Store(db)
        live = LiveState(store)
        g = RiskGovernor(GovernorConfig.from_settings(settings), eq, now_ms())
        g.reset_peak(eq, now_ms())
        live.set_json("governor", g.to_dict())
        store.set_meta(KILLED_KEY, "")
        store.audit("restart_reset_peak", {"equity": eq})
    Path(settings.general.data_dir, "KILL").unlink(missing_ok=True)
    print(f"Vrh kapitala resetiran na {eq:.2f} USDT; kill switch očišćen; pola rizika dok kapital ne naraste "
          f"{settings.risk.restart_half_risk_until_gain_pct} % (do {eq * (1 + settings.risk.restart_half_risk_until_gain_pct / 100):.2f}).")
    return 0


def cmd_cashflow(args: argparse.Namespace) -> int:
    from .storage import Store
    from .storage.db import LiveState
    settings, _ = load(args)
    LiveState(Store(settings.general.db_path)).add_cashflow(args.amount, args.note or "")
    print(f"Zabilježeno: {args.amount:+.2f} USDT ({args.note or '-'}). Bot ga primjenjuje pri sljedećem pokretanju "
          "(korekcija početka dana i vrha kapitala - nije dobit ni gubitak).")
    return 0


def cmd_watchdog(args: argparse.Namespace) -> int:
    """External heartbeat watchdog (run as a separate process / container)."""
    import time
    from .monitoring.notify import make_notifier
    settings, secrets = load(args)
    n = make_notifier(settings.monitoring.telegram_enabled, secrets.telegram_bot_token, secrets.telegram_chat_id)
    hb = Path(settings.general.data_dir) / f"heartbeat-{args.mode}"
    limit = settings.monitoring.heartbeat_timeout_minutes * 60
    alerted = False
    while True:
        age = (now_ms() - int(hb.read_text())) / 1000 if hb.exists() else float("inf")
        if age > limit and not alerted:
            asyncio.run(n.send(f"Bot ({args.mode}) ne javlja status već {age / 60:.0f} min!", "critical"))
            alerted = True
        elif age <= limit and alerted:
            asyncio.run(n.send(f"Bot ({args.mode}) ponovno javlja status.", "info"))
            alerted = False
        if args.once:
            return 1 if age > limit else 0
        time.sleep(60)


def cmd_not_yet(args: argparse.Namespace) -> int:
    print(f"'{args.command}' još nije implementirano - dolazi u: {NOT_YET[args.command]}.")
    return 2


def cmd_live(args: argparse.Namespace) -> int:
    print("Live trgovanje je zaključano dok ga vlasnik izričito ne odobri (Faza 7).")
    return 2


# ---- parser ---------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mxbot", description=f"MILLION-X bot {__version__}")
    p.add_argument("--config", help="settings.yaml/.json (default: config/settings.yaml)")
    p.add_argument("--env", default=".env", help=".env file with API keys (default: .env)")
    p.add_argument("--data-dir", help="override data directory")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("config-check", help="validate and print the configuration").set_defaults(fn=cmd_config_check)

    d = sub.add_parser("download-data", help="historical data from data.binance.vision")
    d.add_argument("--preset", choices=["a-c"], help="everything strategies A and C need")
    d.add_argument("--market", default="um", choices=["um", "spot"])
    d.add_argument("--symbols", default="BTCUSDT")
    d.add_argument("--kinds", default="klines")
    d.add_argument("--intervals", default="4h")
    d.add_argument("--start", default=None, help="YYYY-MM-DD (default 2020-01-01 / preset)")
    d.add_argument("--end", default=None, help="YYYY-MM-DD (default yesterday)")
    d.set_defaults(fn=cmd_download_data)

    sub.add_parser("preflight", help="read-only account check (foreign positions/orders)").set_defaults(
        fn=cmd_preflight)

    it = sub.add_parser("integration-test", help="Binance Demo integration test")
    it.add_argument("--orders", action="store_true", help="test futures orders and algo stops")
    it.add_argument("--spot-orders", action="store_true", help="test one small spot buy + sell")
    it.add_argument("--transfer", action="store_true", help="test 1 USDT spot<->futures transfer")
    it.add_argument("--apply-settings", action="store_true", help="set one-way + single-asset mode if needed")
    it.add_argument("--symbol", default="BTCUSDT")
    it.add_argument("--spot-symbol", default="BTCUSDT")
    it.add_argument("--no-live-compare", action="store_true", help="skip public live exchangeInfo comparison")
    it.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    it.set_defaults(fn=cmd_integration_test)

    tg = sub.add_parser("telegram-test", help="send a Telegram test message / find chat id")
    tg.add_argument("--find-chat-id", action="store_true")
    tg.set_defaults(fn=cmd_telegram_test)

    bt = sub.add_parser("backtest", help="full validation + reports (spec 10)")
    bt.add_argument("--strategy", choices=["A", "B", "C", "portfolio", "all"], default="all")
    bt.add_argument("--out", default="data/reports/backtest")
    bt.set_defaults(fn=cmd_backtest)

    sub.add_parser("live", help="locked until Phase 7").set_defaults(fn=cmd_live)
    sub.add_parser("paper", help="signals on live market data, simulated fills, no orders").set_defaults(fn=cmd_run_bot)
    sub.add_parser("demo", help="trade on Binance Demo Trading").set_defaults(fn=cmd_run_bot)
    sub.add_parser("status", help="positions, stops, risk and limits").set_defaults(fn=cmd_status)
    sub.add_parser("kill", help="kill switch: cancel all, close all, stop the bot").set_defaults(fn=cmd_kill)
    rs = sub.add_parser("restart", help="after a kill switch: --reset-peak (owner command)")
    rs.add_argument("--reset-peak", action="store_true")
    rs.add_argument("--equity", type=float, help="equity to use as the new peak (default: read from the account)")
    rs.set_defaults(fn=cmd_restart)
    cf = sub.add_parser("cashflow", help="record an external deposit (+) or withdrawal (-)")
    cf.add_argument("amount", type=float)
    cf.add_argument("--note", default="")
    cf.set_defaults(fn=cmd_cashflow)
    wd = sub.add_parser("watchdog", help="external heartbeat watchdog")
    wd.add_argument("--mode", choices=["demo", "paper"], default="demo")
    wd.add_argument("--once", action="store_true")
    wd.set_defaults(fn=cmd_watchdog)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
