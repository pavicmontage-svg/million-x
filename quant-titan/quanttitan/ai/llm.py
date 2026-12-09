"""Language-model providers: Google Gemini (cloud API) and Gemma running on the phone (LiteRT-LM).

Both expose ``async generate(system, prompt, max_tokens, temperature) -> LLMResult``. The hub picks the
configured provider, enforces a per-minute call budget, a timeout, and one-at-a-time use of the on-device
model. Nothing here can place orders or change configuration; callers use the text for explanations and,
optionally, a veto-only second opinion.

Gemini: REST ``generativelanguage.googleapis.com/v1beta``; the key travels in the ``x-goog-api-key`` header
(never in the URL, so it cannot end up in proxy or access logs) and is stored encrypted.

Gemma (on device): the Android app's Kotlin class ``ai.quanttitan.app.LocalLlm`` wraps LiteRT-LM and is
reached through Chaquopy's Java bridge. On a server (no Android) this provider reports itself unavailable.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Callable

import httpx

from ..core.logging import get_logger

log = get_logger("ai.llm")
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    latency_s: float
    input_tokens: int | None = None
    output_tokens: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _version_key(model_id: str) -> tuple:
    nums = [int(x) for x in re.findall(r"\d+", model_id)[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def pick_default_model(models: list[dict]) -> str | None:
    """Newest stable general-purpose 'flash' text model; falls back to any flash, then any model."""
    ids = [m["id"] for m in models]
    bad = re.compile(r"(image|tts|audio|live|embed|vision|exp|preview|thinking|lite|aqa|learnlm|robotics|computer)", re.I)
    for pool in ([i for i in ids if "flash" in i and not bad.search(i)], [i for i in ids if "flash" in i], ids):
        if pool:
            return sorted(pool, key=_version_key, reverse=True)[0]
    return None


class GeminiProvider:
    name = "gemini"

    def __init__(self, key_getter: Callable[[], str | None], model: str = "auto", timeout: float = 90.0,
                 client: httpx.AsyncClient | None = None) -> None:
        self._key = key_getter
        self.model = model
        self.timeout = timeout
        self._client = client
        self._models: list[dict] = []
        self._models_ts = 0.0

    @property
    def available(self) -> bool:
        return bool(self._key())

    def _headers(self) -> dict:
        key = self._key()
        if not key:
            raise LLMError("Gemini API ključ nije spremljen (API Connection → Gemini)")
        return {"x-goog-api-key": key, "Content-Type": "application/json"}

    async def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        own = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.timeout)
        try:
            for attempt in range(2):
                try:
                    r = await client.request(method, GEMINI_BASE + path, headers=self._headers(), json=body)
                except httpx.TimeoutException:
                    raise LLMError("Gemini nije odgovorio na vrijeme")
                except httpx.TransportError as e:
                    if attempt == 0:
                        await asyncio.sleep(1.0)
                        continue
                    raise LLMError(f"Gemini nedostupan: {type(e).__name__}")
                if r.status_code >= 500 and attempt == 0:
                    await asyncio.sleep(1.5)
                    continue
                if r.status_code != 200:
                    try:
                        msg = r.json().get("error", {}).get("message", "")
                    except ValueError:
                        msg = r.text[:200]
                    if r.status_code in (400, 401, 403) and ("API key" in msg or "API_KEY" in msg or r.status_code == 403):
                        raise LLMError(f"Gemini odbio ključ ili pristup ({r.status_code}): {msg[:160]}")
                    if r.status_code == 429:
                        raise LLMError("Gemini: dosegnut limit zahtjeva (pokušaj kasnije ili provjeri kvotu)")
                    raise LLMError(f"Gemini greška {r.status_code}: {msg[:200]}")
                return r.json()
            raise LLMError("Gemini nedostupan")
        finally:
            if own:
                await client.aclose()

    async def list_models(self, force: bool = False) -> list[dict]:
        if self._models and not force and time.time() - self._models_ts < 3600:
            return self._models
        out, token = [], None
        for _ in range(5):
            d = await self._request("GET", "/models?pageSize=200" + (f"&pageToken={token}" if token else ""))
            for m in d.get("models", []):
                if "generateContent" not in m.get("supportedGenerationMethods", []):
                    continue
                mid = m["name"].split("/", 1)[-1]
                out.append({"id": mid, "display": m.get("displayName", mid), "input_limit": m.get("inputTokenLimit"),
                            "output_limit": m.get("outputTokenLimit")})
            token = d.get("nextPageToken")
            if not token:
                break
        self._models, self._models_ts = out, time.time()
        return out

    async def resolve_model(self) -> str:
        if self.model and self.model != "auto":
            return self.model
        chosen = pick_default_model(await self.list_models())
        if not chosen:
            raise LLMError("Gemini: nema dostupnog modela za generiranje teksta")
        return chosen

    async def generate(self, system: str, prompt: str, *, max_tokens: int = 1024, temperature: float = 0.3) -> LLMResult:
        model = await self.resolve_model()
        t0 = time.time()
        tokens = max_tokens
        for attempt in range(2):
            body = {"systemInstruction": {"parts": [{"text": system}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"maxOutputTokens": tokens, "temperature": temperature}}
            d = await self._request("POST", f"/models/{model}:generateContent", body)
            cands = d.get("candidates") or []
            if not cands:
                reason = (d.get("promptFeedback") or {}).get("blockReason", "nepoznat razlog")
                raise LLMError(f"Gemini nije vratio odgovor ({reason})")
            c = cands[0]
            text = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
            # "thinking" models spend output tokens on reasoning first; retry once with more room
            if not text.strip() and c.get("finishReason") == "MAX_TOKENS" and attempt == 0:
                tokens = min(8192, tokens * 4)
                continue
            if not text.strip():
                raise LLMError(f"Gemini: prazan odgovor ({c.get('finishReason', '?')})")
            u = d.get("usageMetadata") or {}
            return LLMResult(text.strip(), self.name, model, time.time() - t0, u.get("promptTokenCount"), u.get("candidatesTokenCount"))
        raise LLMError("Gemini: odgovor odrezan")


class GemmaLocalProvider:
    """Gemma (.litertlm) on the phone through the Kotlin LiteRT-LM bridge."""

    name = "gemma_local"
    BRIDGE = "ai.quanttitan.app.LocalLlm"

    def __init__(self, backend: str = "cpu", bridge=None) -> None:
        self.backend = backend
        self._bridge = bridge
        if self._bridge is None:
            try:
                from java import jclass  # Chaquopy (Android only)
                self._bridge = jclass(self.BRIDGE)
            except Exception:
                self._bridge = None

    @property
    def platform_supported(self) -> bool:
        return self._bridge is not None

    def status(self) -> dict:
        if self._bridge is None:
            return {"supported": False, "state": "unsupported", "detail": "lokalni model radi samo u Android aplikaciji"}
        try:
            st = json.loads(str(self._bridge.status()))
        except Exception as e:  # pragma: no cover - bridge failure
            return {"supported": True, "state": "error", "error": str(e)}
        st["supported"] = True
        return st

    @property
    def available(self) -> bool:
        st = self.status()
        return st.get("supported", False) and st.get("model_present", False)

    def _call(self, method: str, *args):
        if self._bridge is None:
            raise LLMError("lokalni model radi samo u Android aplikaciji")
        try:
            return getattr(self._bridge, method)(*args)
        except Exception as e:  # Java exceptions arrive as Python exceptions
            raise LLMError(f"Gemma: {str(e)[:300]}")

    def configure(self, idle_unload_min: int) -> None:
        if self._bridge is not None and getattr(self, "_idle", None) != idle_unload_min:
            self._idle = idle_unload_min
            try:
                self._bridge.setIdleUnloadMinutes(int(idle_unload_min))
            except Exception as e:  # pragma: no cover
                log.warning("gemma configure: %s", e)

    async def load(self) -> dict:
        await asyncio.to_thread(self._call, "load", self.backend)
        return self.status()

    async def unload(self) -> None:
        await asyncio.to_thread(self._call, "unload")

    async def delete_model(self) -> None:
        await asyncio.to_thread(self._call, "deleteModel")

    async def generate(self, system: str, prompt: str, *, max_tokens: int = 1024, temperature: float = 0.3) -> LLMResult:
        if not self.available:
            raise LLMError("Gemma model nije učitan u aplikaciju (AI asistent → Odaberi .litertlm datoteku)")
        t0 = time.time()
        text = await asyncio.to_thread(self._call, "generate", system, prompt, int(max_tokens), float(temperature), self.backend)
        text = str(text).strip()
        if not text:
            raise LLMError("Gemma: prazan odgovor")
        st = self.status()
        return LLMResult(text, self.name, st.get("model_name", "gemma"), time.time() - t0)


class LLMHub:
    """Chooses the provider from configuration and applies budget, timeout and serialisation."""

    def __init__(self, cfg_getter: Callable, key_getter: Callable[[], str | None], *, gemini: GeminiProvider | None = None,
                 local: GemmaLocalProvider | None = None) -> None:
        self._cfg = cfg_getter
        self.gemini = gemini or GeminiProvider(key_getter)
        self.local = local or GemmaLocalProvider()
        self._calls: deque = deque()
        self._local_lock = asyncio.Lock()
        self.stats = {"calls": 0, "errors": 0, "last_error": "", "last_provider": "", "last_latency_s": None}

    def _sync_cfg(self):
        c = self._cfg()
        self.gemini.model = c.gemini_model
        self.gemini.timeout = c.timeout_s
        self.local.backend = c.local_backend
        # while the AI supervisor is watching, the on-device model must stay in memory
        self.local.configure(0 if (c.supervisor and c.provider in ("auto", "gemma_local")) else c.local_idle_unload_min)
        return c

    def active(self):
        c = self._sync_cfg()
        if c.provider == "off":
            return None
        if c.provider == "gemini":
            return self.gemini if self.gemini.available else None
        if c.provider == "gemma_local":
            return self.local if self.local.available else None
        # auto: on-device first (private, free), then the cloud
        if self.local.available:
            return self.local
        return self.gemini if self.gemini.available else None

    def why_unavailable(self) -> str:
        c = self._sync_cfg()
        if c.provider == "off":
            return "AI je isključen (AI asistent → Postavke → provider)"
        if c.provider == "gemini":
            return "Gemini API ključ nije spremljen"
        if c.provider == "gemma_local":
            st = self.local.status()
            return st.get("detail") or "Gemma model nije učitan u aplikaciju"
        return "nije postavljen ni Gemini ključ ni lokalni Gemma model"

    async def complete(self, system: str, prompt: str, *, max_tokens: int | None = None, timeout: float | None = None) -> LLMResult:
        c = self._sync_cfg()
        prov = self.active()
        if prov is None:
            raise LLMError(self.why_unavailable())
        now = time.time()
        while self._calls and self._calls[0] < now - 60:
            self._calls.popleft()
        if len(self._calls) >= c.max_calls_per_minute:
            raise LLMError(f"previše AI zahtjeva u minuti (limit {c.max_calls_per_minute})")
        self._calls.append(now)
        self.stats["calls"] += 1
        try:
            coro = prov.generate(system, prompt, max_tokens=max_tokens or c.max_output_tokens, temperature=c.temperature)
            if prov is self.local:
                async with self._local_lock:  # one generation at a time on the phone
                    res = await asyncio.wait_for(coro, timeout or c.timeout_s)
            else:
                res = await asyncio.wait_for(coro, timeout or c.timeout_s)
        except asyncio.TimeoutError:
            self.stats["errors"] += 1
            self.stats["last_error"] = "isteklo vrijeme"
            raise LLMError(f"{prov.name}: isteklo vrijeme ({timeout or c.timeout_s:.0f}s)")
        except LLMError as e:
            self.stats["errors"] += 1
            self.stats["last_error"] = str(e)
            raise
        self.stats.update(last_provider=res.provider, last_latency_s=round(res.latency_s, 2), last_error="")
        return res

    def status(self) -> dict:
        c = self._sync_cfg()
        act = self.active()
        return {"provider": c.provider, "active": act.name if act else None,
                "reason": None if act else self.why_unavailable(), "review_mode": c.review_mode,
                "gemini": {"key_set": self.gemini.available, "model": c.gemini_model,
                           "models_cached": [m["id"] for m in self.gemini._models][:60]},
                "local": self.local.status(), "stats": self.stats}
