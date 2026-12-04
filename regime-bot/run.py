#!/usr/bin/env python3
"""MILLION-X · Regime Bot — pokretanje.

  python run.py check                 provjera veze, ključeva i coinova
  python run.py run                   pokreni bota (mod iz config.toml)
  python run.py run --arm-live        live mod — traži lozinku
  python run.py backtest [--months 12] [--optimize]
  python run.py set-passcode          postavi lozinku za live mod
  python run.py flatten               zatvori sve pozicije bota (demo/live)
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import os
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from regime_bot.backtest import run_backtest  # noqa: E402
from regime_bot.binance_client import BASE_URLS, BinanceAPIError, BinanceFutures, NetworkError  # noqa: E402
from regime_bot.brokers import BinanceBroker, PaperBroker, parse_filters  # noqa: E402
from regime_bot.config import ConfigError, load_config  # noqa: E402
from regime_bot.dashboard import Dashboard  # noqa: E402
from regime_bot.engine import Engine  # noqa: E402
from regime_bot.notifier import Notifier  # noqa: E402
from regime_bot.state import Store  # noqa: E402
from regime_bot.util import setup_logging  # noqa: E402

PASS_FILE = "live_passcode.txt"


def _hash(passcode: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", passcode.encode(), salt, 200_000).hex()


def make_client(mode: str) -> BinanceFutures:
    key = os.environ.get("BINANCE_API_KEY") if mode != "paper" else None
    sec = os.environ.get("BINANCE_API_SECRET") if mode != "paper" else None
    if mode != "paper" and (not key or not sec):
        raise SystemExit("Postavi varijable okoline BINANCE_API_KEY i BINANCE_API_SECRET "
                         f"({'demo' if mode == 'demo' else 'live'} ključevi). Upute su u README.md.")
    return BinanceFutures(BASE_URLS[mode], key, sec)


def cmd_check(cfg, mode, log) -> int:
    print(f"Mod: {mode}  ·  burza: {BASE_URLS[mode]}")
    client = make_client(mode)
    ok = True
    try:
        off = client.sync_time()
        print(f"✓ veza radi, razlika sata {off} ms")
    except (BinanceAPIError, NetworkError) as e:
        print(f"✗ nema veze s Binanceom: {e}")
        if "451" in str(e):
            print("  (HTTP 451 = Binance blokira tvoju lokaciju/IP za ovaj API)")
        return 1
    filters = parse_filters(client.exchange_info())
    for s in cfg.bot.symbols:
        f = filters.get(s)
        if not f:
            print(f"✗ {s}: ne postoji na USDⓈ-M futuresu")
            ok = False
        elif f.status != "TRADING":
            print(f"✗ {s}: status {f.status}")
            ok = False
        elif f.min_notional > cfg.risk.max_notional_usd:
            print(f"! {s}: burza traži min. {f.min_notional:g} USDT, a max_notional_usd je "
                  f"{cfg.risk.max_notional_usd:g} → neće se trgovati")
        else:
            print(f"✓ {s}: min. nalog {f.min_notional:g} USDT")
    if mode != "paper":
        try:
            dual = client.position_mode().get("dualSidePosition")
            print("✓ One-way mod" if not dual else "✗ račun je u Hedge modu — prebaci na One-way")
            ok = ok and not dual
            for row in client.balance():
                if row.get("asset") == "USDT":
                    print(f"✓ USDT saldo: {float(row.get('balance', 0)):.2f} "
                          f"(dostupno {float(row.get('availableBalance', 0)):.2f})")
            amounts = BinanceBroker(client, cfg, log).position_amounts()
            print(f"✓ otvorene pozicije na računu: {len(amounts)}")
        except BinanceAPIError as e:
            print(f"✗ API ključ ne radi: {e}")
            if e.code == -2015:
                print("  Provjeri: ključ je za pravi mod (demo/live), uključen 'Enable Futures', IP whitelist.")
            return 1
    print("\nSve u redu." if ok else "\nIma upozorenja — vidi gore.")
    return 0 if ok else 2


def cmd_run(cfg, mode, args, log) -> int:
    state_dir = cfg.state_path / mode
    store = Store(state_dir)
    client = make_client(mode)
    broker = PaperBroker(client, cfg, log) if mode == "paper" else BinanceBroker(client, cfg, log)
    notifier = Notifier(cfg.telegram.enabled, log, prefix={"paper": "📝 ", "demo": "🧪 ", "live": "💰 "}[mode])
    engine = Engine(cfg, mode, client, broker, store, notifier, log)
    if mode == "live":
        if not args.arm_live:
            print("Live mod traži --arm-live (i lozinku). Bez toga bot ne otvara prave pozicije.")
            return 1
        pfile = state_dir / PASS_FILE
        if not pfile.exists():
            print("Lozinka za live nije postavljena. Pokreni: python run.py set-passcode")
            return 1
        salt_hex, digest = pfile.read_text(encoding="utf-8").strip().split("$")
        entered = getpass.getpass("Lozinka za live trgovanje: ")
        if not hmac.compare_digest(_hash(entered, bytes.fromhex(salt_hex)), digest):
            print("Pogrešna lozinka.")
            return 1
        engine.live_armed = True
        print(f"LIVE naoružan. Prvih {cfg.live.canary_trades} tradeova ide kao canary "
              f"(najviše {cfg.live.canary_notional_usd:g} USDT ili minimum burze).")
    dash = None
    if cfg.dashboard.enabled:
        try:
            dash = Dashboard(engine, cfg.dashboard.host, cfg.dashboard.port, state_dir, log)
            dash.start()
            log.info("Dashboard: %s", dash.url)
        except OSError as e:
            log.warning("Dashboard se nije pokrenuo (%s) — bot radi i bez njega", e)
    try:
        engine.run_forever()
    except KeyboardInterrupt:
        log.info("Zaustavljam bota (Ctrl+C). Otvorene pozicije ostaju zaštićene stopovima na burzi."
                 if mode != "paper" else "Zaustavljam bota (Ctrl+C).")
        engine.save()
    return 0


def cmd_flatten(cfg, mode, log) -> int:
    if mode == "paper":
        print("U paper modu pozicije postoje samo u botu — zaustavi bota i obriši state/paper/state.json.")
        return 0
    store = Store(cfg.state_path / mode)
    client = make_client(mode)
    engine = Engine(cfg, mode, client, BinanceBroker(client, cfg, log), store, Notifier(False, log), log)
    engine.client.sync_time()
    engine.filters = parse_filters(client.exchange_info())
    engine.load()
    if not engine.positions:
        print("Bot nema otvorenih pozicija.")
        return 0
    if input(f"Zatvoriti {len(engine.positions)} pozicija po tržišnoj cijeni? (da/ne) ").strip().lower() != "da":
        return 1
    engine.flatten_all("MANUAL")
    engine.save()
    print("Gotovo.")
    return 0


def cmd_set_passcode(cfg, log) -> int:
    state_dir = cfg.state_path / "live"
    state_dir.mkdir(parents=True, exist_ok=True)
    p1 = getpass.getpass("Nova lozinka za live (min. 8 znakova): ")
    if len(p1) < 8:
        print("Prekratka.")
        return 1
    if getpass.getpass("Ponovi: ") != p1:
        print("Ne podudaraju se.")
        return 1
    salt = secrets.token_bytes(16)
    (state_dir / PASS_FILE).write_text(f"{salt.hex()}${_hash(p1, salt)}", encoding="utf-8")
    print("Lozinka spremljena.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="MILLION-X · Regime Bot")
    ap.add_argument("command", choices=["check", "run", "backtest", "set-passcode", "flatten"])
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--mode", choices=["paper", "demo", "live"], help="nadjačaj bot.mode iz configa")
    ap.add_argument("--arm-live", action="store_true")
    ap.add_argument("--months", type=int)
    ap.add_argument("--optimize", action="store_true", help="walk-forward izbor parametara")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    cfg_path = args.config if Path(args.config).exists() else None
    try:
        cfg, warnings = load_config(cfg_path)
    except ConfigError as e:
        print(f"Greška u postavkama: {e}")
        return 1
    if args.mode:
        cfg.bot.mode = args.mode
    mode = cfg.bot.mode
    log = setup_logging(cfg.state_path / mode, args.verbose)
    if not cfg_path:
        log.info("config.toml nije pronađen — koristim zadane postavke (kopiraj config.example.toml)")
    for w in warnings:
        log.warning(w)

    if args.command == "check":
        return cmd_check(cfg, mode, log)
    if args.command == "run":
        return cmd_run(cfg, mode, args, log)
    if args.command == "backtest":
        t0 = time.time()
        try:
            run_backtest(cfg, args.months, args.optimize, ROOT / "backtest_out", ROOT / "data", log)
        except (BinanceAPIError, NetworkError) as e:
            print(f"Podaci se ne mogu skinuti s Binancea: {e}")
            return 1
        log.info("Backtest gotov za %.0f s", time.time() - t0)
        return 0
    if args.command == "set-passcode":
        return cmd_set_passcode(cfg, log)
    if args.command == "flatten":
        return cmd_flatten(cfg, mode, log)
    return 1


if __name__ == "__main__":
    sys.exit(main())
