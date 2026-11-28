"""SQLite state + audit trail (spec 4 and 9: every action is logged and stored).

Phase 1 schema: orders the bot sent, positions the bot owns, audit events, key/value
state. Later phases add entry intents, executions, funding and cash flows via
further migrations (MIGRATIONS is append-only).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

from ..runtime.clock import now_ms

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts_ms INTEGER NOT NULL,
        kind TEXT NOT NULL,
        symbol TEXT,
        data TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts_ms);
    CREATE TABLE IF NOT EXISTS orders (
        client_id TEXT PRIMARY KEY,
        market TEXT NOT NULL,
        symbol TEXT NOT NULL,
        strategy TEXT NOT NULL,
        purpose TEXT NOT NULL,
        side TEXT NOT NULL,
        type TEXT NOT NULL,
        is_algo INTEGER NOT NULL DEFAULT 0,
        qty TEXT NOT NULL,
        price TEXT,
        status TEXT NOT NULL,
        exchange_id TEXT,
        created_ms INTEGER NOT NULL,
        updated_ms INTEGER NOT NULL,
        raw TEXT
    );
    CREATE INDEX IF NOT EXISTS orders_symbol ON orders(market, symbol);
    CREATE TABLE IF NOT EXISTS owned_positions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        market TEXT NOT NULL,
        symbol TEXT NOT NULL,
        strategy TEXT NOT NULL,
        opened_ms INTEGER NOT NULL,
        closed_ms INTEGER
    );
    CREATE INDEX IF NOT EXISTS owned_open ON owned_positions(market, symbol, closed_ms);
    """,
]


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    def close(self) -> None:
        self._db.close()

    # ---- schema ---------------------------------------------------------------
    def _migrate(self) -> None:
        with self._lock:
            self._db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            row = self._db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            version = int(row[0]) if row else 0
            for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
                self._db.executescript("BEGIN;" + sql + f"INSERT OR REPLACE INTO meta VALUES('schema_version', '{i}');COMMIT;")

    @property
    def schema_version(self) -> int:
        return int(self.get_meta("schema_version") or 0)

    # ---- meta -------------------------------------------------------------------
    def get_meta(self, key: str) -> Optional[str]:
        row = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (key, str(value)))

    # ---- audit ------------------------------------------------------------------
    def audit(self, kind: str, data: Optional[dict[str, Any]] = None, symbol: Optional[str] = None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO audit(ts_ms, kind, symbol, data) VALUES(?, ?, ?, ?)",
                             (now_ms(), kind, symbol, json.dumps(data or {}, default=str)))

    def audit_rows(self, kind: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM audit", ()
        if kind:
            q, args = q + " WHERE kind=?", (kind,)
        rows = self._db.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        return [dict(r, data=json.loads(r["data"])) for r in rows]

    # ---- orders -----------------------------------------------------------------
    def record_order(self, client_id: str, *, market: str, symbol: str, strategy: str, purpose: str, side: str,
                     type: str, qty: Any, price: Any = None, is_algo: bool = False, status: str = "SENDING",
                     raw: Optional[dict[str, Any]] = None) -> None:
        """Write BEFORE sending, so a crash between send and response still knows the id."""
        t = now_ms()
        with self._lock:
            self._db.execute(
                "INSERT INTO orders(client_id, market, symbol, strategy, purpose, side, type, is_algo, qty, price,"
                " status, created_ms, updated_ms, raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(client_id) DO UPDATE SET status=excluded.status, updated_ms=excluded.updated_ms",
                (client_id, market, symbol, strategy, purpose, side, type, int(is_algo), str(qty),
                 None if price is None else str(price), status, t, t, json.dumps(raw or {}, default=str)))

    def update_order(self, client_id: str, status: str, exchange_id: Optional[str] = None,
                     raw: Optional[dict[str, Any]] = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE orders SET status=?, exchange_id=COALESCE(?, exchange_id), updated_ms=?,"
                " raw=COALESCE(?, raw) WHERE client_id=?",
                (status, exchange_id, now_ms(), None if raw is None else json.dumps(raw, default=str), client_id))

    def order(self, client_id: str) -> Optional[dict[str, Any]]:
        r = self._db.execute("SELECT * FROM orders WHERE client_id=?", (client_id,)).fetchone()
        return dict(r) if r else None

    def owned_client_ids(self, market: Optional[str] = None) -> set[str]:
        q, args = "SELECT client_id FROM orders", ()
        if market:
            q, args = q + " WHERE market=?", (market,)
        return {r[0] for r in self._db.execute(q, args).fetchall()}

    # ---- owned positions ----------------------------------------------------------
    def open_owned_position(self, market: str, symbol: str, strategy: str) -> int:
        with self._lock:
            cur = self._db.execute("INSERT INTO owned_positions(market, symbol, strategy, opened_ms) VALUES(?,?,?,?)",
                                   (market, symbol, strategy, now_ms()))
            return int(cur.lastrowid)

    def close_owned_position(self, market: str, symbol: str) -> None:
        with self._lock:
            self._db.execute("UPDATE owned_positions SET closed_ms=? WHERE market=? AND symbol=? AND closed_ms IS NULL",
                             (now_ms(), market, symbol))

    def owned_open_positions(self) -> dict[tuple[str, str], str]:
        rows = self._db.execute("SELECT market, symbol, strategy FROM owned_positions WHERE closed_ms IS NULL").fetchall()
        return {(r[0], r[1]): r[2] for r in rows}


def open_store(path: str | Path) -> Store:
    return Store(path)


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
