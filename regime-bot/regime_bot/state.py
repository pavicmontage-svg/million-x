"""Spremanje stanja bota (pozicije, postavke locka, statistika) na disk."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path

TRADE_FIELDS = ["closed_utc", "symbol", "side", "entry", "exit", "qty", "notional_usd",
                "hold", "net_pnl_usd", "ret_pct", "r", "reason", "mode"]


class Store:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "state.json"
        self.trades_file = self.dir / "trades.csv"

    def load(self) -> dict:
        if not self.state_file.exists():
            return {}
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            backup = self.state_file.with_suffix(".corrupt.json")
            self.state_file.replace(backup)
            return {}

    def save(self, data: dict) -> None:
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def append_trade(self, row: dict) -> None:
        new = not self.trades_file.exists()
        with self.trades_file.open("a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=TRADE_FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow(row)

    def read_trades(self, limit: int = 200) -> list[dict]:
        if not self.trades_file.exists():
            return []
        with self.trades_file.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        return rows[-limit:]
