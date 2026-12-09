"""AI supervision: the assistant keeps watching the bot instead of waiting to be asked.

While ``ai.supervisor`` is on (default) a background task:

* keeps the on-device Gemma model loaded (no idle unload) and reloads it after an app restart;
* every ``supervisor_interval_min`` minutes, and shortly after every trade opened/closed, circuit breaker or
  AI veto, gives the model a snapshot of the bot's real state and asks for a short verdict
  (OK / PAŽNJA / UPOZORENJE) with a one-sentence summary and a few concrete points;
* stores those notes (shown on the AI page and the overview), and raises an ``ai_warning`` alert — which
  reaches the phone as a notification — when the verdict is a warning.

Supervision is observation only. The model has no tools: it cannot open, close or resize trades or change
settings. A small deterministic floor makes sure hard facts (an active circuit breaker, a loss limit almost
used up) are never reported as "OK" just because a small model missed them. When nothing has changed since
the last note, the model is not called again (saves battery and API quota) until an hourly heartbeat.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import deque

from .assistant import RULES
from .llm import LLMError

log = logging.getLogger(__name__)

SUPERVISOR_RULES = RULES + """

Sada radiš kao AI NADZORNIK trgovanja: pregledaš stanje bota i kratko javiš je li sve u redu.
- UPOZORENJE: samo kad u PODACIMA vidiš konkretan problem (aktivni circuit breaker, gubitak blizu dnevnog ili tjednog limita,
  niz gubitaka, pozicija blizu stop-lossa dok je režim tržišta protiv nje, zastarjeli podaci ili greške izvršenja).
- PAZNJA: nešto što treba pratiti, ali nije problem.
- OK: sve radi normalno (i kad bot ne trguje jer nema prilike — to je ispravno ponašanje).
Odgovori ISKLJUČIVO jednim JSON objektom, bez ičega prije ili poslije:
{"status": "OK" ili "PAZNJA" ili "UPOZORENJE", "sazetak": "jedna do dvije rečenice", "tocke": ["najviše 4 kratke konkretne točke"]}"""

LEVELS = ("OK", "PAZNJA", "UPOZORENJE")
HEARTBEAT_S = 3600        # call the model at least hourly even when nothing changed
EVENT_DEBOUNCE_S = 20     # collect events that arrive together (trade closed + breaker) into one check
MIN_EVENT_GAP_S = 60      # at most one event-driven check per minute
ALERT_REPEAT_S = 3600     # repeat the same warning notification at most hourly


def parse_note(text: str) -> dict:
    """Lenient parse of the model's verdict; small on-device models do not always return clean JSON."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            st = str(d.get("status", "")).strip().upper().replace("Ž", "Z")
            pts = d.get("tocke") or d.get("točke") or d.get("points") or []
            if isinstance(pts, str):
                pts = [pts]
            return {"status": st if st in LEVELS else "PAZNJA",
                    "summary": str(d.get("sazetak") or d.get("sažetak") or d.get("summary") or "").strip()[:500],
                    "points": [str(p).strip()[:240] for p in pts if str(p).strip()][:4], "parsed": True}
        except (ValueError, AttributeError):
            pass
    plain = re.sub(r"\s+", " ", text or "").strip()
    up = plain.upper()
    st = "UPOZORENJE" if "UPOZORENJE" in up else "PAZNJA" if ("PAZNJA" in up or "PAŽNJA" in up) else "OK"
    return {"status": st, "summary": plain[:500], "points": [], "parsed": False}


def rule_floor(snap: dict) -> tuple[str, list[str]]:
    """Facts that must never be reported as 'all fine', whatever the model says."""
    level, facts = "OK", []
    brk = snap.get("aktivni_circuit_breakeri") or {}
    if brk:
        level = "UPOZORENJE"
        facts.append("Aktivan circuit breaker: " + ", ".join(f"{k} ({v})" if v else k for k, v in brk.items()))
    r = snap.get("rizik") or {}
    for used, lim, name in (("daily_loss_pct", "daily_limit_pct", "dnevnog"), ("weekly_loss_pct", "weekly_limit_pct", "tjednog")):
        try:
            u, li = float(r.get(used) or 0), float(r.get(lim) or 0)
        except (TypeError, ValueError):
            continue
        if li > 0 and u >= 0.8 * li:
            level = "UPOZORENJE" if u >= li else max(level, "PAZNJA", key=LEVELS.index)
            facts.append(f"Iskorišteno {u:.2f}% od {li:.2f}% {name} limita gubitka")
    try:
        cl, mx = int(r.get("consecutive_losses") or 0), int(r.get("max_consecutive_losses") or 0)
        if mx and cl >= max(1, mx - 1):
            level = max(level, "PAZNJA", key=LEVELS.index)
            facts.append(f"{cl} gubitka zaredom (limit {mx})")
    except (TypeError, ValueError):
        pass
    return level, facts


class AISupervisor:
    def __init__(self, trader) -> None:
        self.trader = trader
        self.hub = trader.ai_hub
        self.assistant = trader.assistant
        self.notes: deque = deque(trader.db.kv_get("ai_notes", []) or [], maxlen=100)
        self.events: deque = deque(maxlen=20)
        self._wake = asyncio.Event()
        self._busy = asyncio.Lock()
        self.last_check_ms = 0
        self.next_check_ms = 0
        self.last_error = ""
        self.state = "stopped"
        self._last_fp = ""
        self._last_event_check = 0.0
        self._last_alert: tuple[str, float] = ("", 0.0)

    # ------------------------------------------------------------------ public
    @property
    def cfg(self):
        return self.trader.cfg.ai

    @property
    def enabled(self) -> bool:
        return self.cfg.provider != "off" and self.cfg.supervisor

    def event(self, text: str) -> None:
        """Something happened that the supervisor should look at soon (trade, breaker, veto)."""
        self.events.append({"ts": int(time.time() * 1000), "text": str(text)[:300]})
        self._wake.set()

    def brief(self) -> dict:
        last = self.notes[-1] if self.notes else None
        act = self.hub.active() if self.enabled else None
        return {"on": self.enabled, "state": self.state if self.enabled else "off", "provider": act.name if act else None,
                "interval_min": self.cfg.supervisor_interval_min, "last_check_ms": self.last_check_ms,
                "next_check_ms": self.next_check_ms if self.enabled else 0, "last_error": self.last_error,
                "last": {k: last[k] for k in ("ts", "status", "summary")} if last else None}

    def recent(self, limit: int = 30) -> list[dict]:
        return list(self.notes)[-limit:][::-1]

    # ------------------------------------------------------------------ loop
    async def run(self) -> None:
        self.state = "starting"
        await self.warm_up()
        while True:
            interval = max(2, self.cfg.supervisor_interval_min) * 60
            if not self.next_check_ms:
                self.next_check_ms = int((time.time() + 60) * 1000)  # first look one minute after start
            timeout = max(1.0, self.next_check_ms / 1000 - time.time())
            trigger = "interval"
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
                trigger = "event"
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            if not self.enabled:
                self.state = "off"
                self.next_check_ms = int((time.time() + 30) * 1000)
                continue
            if trigger == "event":
                wait = max(EVENT_DEBOUNCE_S, MIN_EVENT_GAP_S - (time.time() - self._last_event_check))
                await asyncio.sleep(wait)
                self._wake.clear()
                self._last_event_check = time.time()
            try:
                await self.check(trigger)
            except Exception as e:  # never let supervision take the runtime down
                log.exception("ai supervisor")
                self.last_error = str(e)[:300]
            if trigger == "interval" or self.next_check_ms <= int(time.time() * 1000):
                self.next_check_ms = int((time.time() + interval) * 1000)

    async def warm_up(self) -> None:
        """Load the on-device model in the background so the first check (and chat) does not wait for it."""
        loc = self.hub.local
        if not (self.enabled and self.cfg.provider in ("auto", "gemma_local") and loc.platform_supported):
            return
        st = loc.status()
        if st.get("model_present") and not st.get("loaded"):
            self.state = "loading_model"
            self.hub._sync_cfg()
            try:
                async with self.hub._local_lock:
                    await loc.load()
            except LLMError as e:
                self.last_error = str(e)
                log.warning("ai supervisor warm-up: %s", e)

    # ------------------------------------------------------------------ one check
    def _fingerprint(self, snap: dict) -> str:
        keep = {k: snap.get(k) for k in ("nacin_rada", "pauzirano", "aktivni_circuit_breakeri", "rezimi_trzista")}
        keep["pozicije"] = [(p["par"], p["smjer"], p["stop"], p["ostvareno_tp"]) for p in snap.get("otvorene_pozicije", [])]
        keep["tradeova"] = (snap.get("statistika") or {}).get("trades")
        keep["odluke"] = [(d["par"], d["ishod"]) for d in snap.get("zadnje_odluke", [])[:3]]
        return hashlib.sha1(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()

    async def check(self, trigger: str = "manual") -> dict | None:
        if self._busy.locked() and trigger != "manual":
            return None
        async with self._busy:
            self.last_check_ms = int(time.time() * 1000)
            if self.hub.active() is None:
                self.state = "waiting_for_model"
                self.last_error = self.hub.why_unavailable()
                return None
            snap = self.assistant.snapshot(decisions=10, trades=8)
            fp = self._fingerprint(snap)
            last = self.notes[-1] if self.notes else None
            events = list(self.events)
            if (trigger == "interval" and not events and fp == self._last_fp and last
                    and time.time() - last["ts"] / 1000 < HEARTBEAT_S):
                self.state = "watching"
                self.last_error = ""
                return None  # nothing new: no model call
            self.events.clear()
            data = {"dogadaji_od_zadnje_provjere": events, "zdravlje_sustava": self.trader.health,
                    "prethodna_procjena": {k: last[k] for k in ("status", "summary")} if last else None, "stanje": snap}
            self.state = "thinking"
            try:
                res = await self.hub.complete(SUPERVISOR_RULES, self.assistant._prompt(
                    "Pregledaj stanje i događaje te daj procjenu nadzora.", data), max_tokens=400)
            except LLMError as e:
                self.state = "error"
                self.last_error = str(e)
                if events:
                    self.events.extendleft(reversed(events))  # look at them next time
                return None
            note = parse_note(res.text)
            floor, facts = rule_floor(snap)
            if LEVELS.index(floor) > LEVELS.index(note["status"]):
                note["status"] = floor
            note["points"] = (facts + [p for p in note["points"] if p not in facts])[:5]
            if not note["summary"]:
                note["summary"] = facts[0] if facts else "Sve radi normalno."
            note.update(id=f"n{self.last_check_ms}", ts=self.last_check_ms, trigger=trigger, provider=res.provider,
                        model=res.model, latency_s=round(res.latency_s, 1), events=[e["text"] for e in events][-5:])
            self.notes.append(note)
            self._last_fp = fp
            self.last_error = ""
            self.state = "watching"
            self.trader.db.kv_set("ai_notes", list(self.notes)[-50:])
            self.trader._broadcast({"type": "ai_note", "data": note})
            self._maybe_alert(note)
            return note

    def _maybe_alert(self, note: dict) -> None:
        if note["status"] != "UPOZORENJE":
            return
        key, ts = self._last_alert
        if note["summary"] == key and time.time() - ts < ALERT_REPEAT_S:
            return
        self._last_alert = (note["summary"], time.time())
        self.trader._alert("ai_warning", "warning", f"AI nadzor: {note['summary']}")
