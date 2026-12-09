import asyncio
import json

import httpx
import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from quanttitan.ai.assistant import Assistant, parse_review
from quanttitan.ai.llm import GeminiProvider, GemmaLocalProvider, LLMError, LLMHub, pick_default_model
from quanttitan.config import AIConfig, AppConfig, dump, merge_patch
from quanttitan.core.types import Direction, Outcome
from quanttitan.runtime.trader import Trader
from quanttitan.security.auth import Auth
from quanttitan.security.secrets import SecretStore
from quanttitan.storage.db import Database

KEY = "AIzaTestKey_abcdefghijklmnopqrstuvwxyz012"
MODELS = {"models": [
    {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.1-flash", "supportedGenerationMethods": ["generateContent", "countTokens"]},
    {"name": "models/gemini-3.5-flash-preview", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.1-flash-image", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/gemini-3.1-pro", "supportedGenerationMethods": ["generateContent"]},
    {"name": "models/text-embedding-9", "supportedGenerationMethods": ["embedContent"]},
]}


def gemini_transport(seen, *, answer="Bot čeka jer nema prednosti.", first_empty=False, status=200):
    state = {"n": 0}

    def handler(req: httpx.Request):
        seen.append(req)
        assert KEY not in str(req.url)  # the key never travels in the URL
        assert req.headers["x-goog-api-key"] == KEY
        if req.url.path.endswith("/models"):
            return httpx.Response(200, json=MODELS)
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "quota exceeded"}})
        state["n"] += 1
        body = json.loads(req.content)
        assert body["systemInstruction"]["parts"][0]["text"]
        if first_empty and state["n"] == 1:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "plan", "thought": True}]}, "finishReason": "MAX_TOKENS"}]})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": answer}]}, "finishReason": "STOP"}],
                                         "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 15}})
    return httpx.MockTransport(handler)


def gem(seen, **kw):
    return GeminiProvider(lambda: KEY, "auto", client=httpx.AsyncClient(transport=gemini_transport(seen, **kw)))


def test_pick_default_model_prefers_newest_stable_flash():
    ids = [{"id": m["name"].split("/")[1]} for m in MODELS["models"]]
    assert pick_default_model(ids) == "gemini-3.1-flash"
    assert pick_default_model([{"id": "gemini-x-pro"}]) == "gemini-x-pro"
    assert pick_default_model([]) is None


async def test_gemini_generate_auto_model_and_header_key():
    seen = []
    res = await gem(seen).generate("sys", "pitanje")
    assert res.text.startswith("Bot čeka") and res.model == "gemini-3.1-flash" and res.output_tokens == 15
    assert any("/models/gemini-3.1-flash:generateContent" in str(r.url) for r in seen)


async def test_gemini_retries_when_thinking_consumed_the_budget():
    seen = []
    res = await gem(seen, first_empty=True).generate("sys", "q", max_tokens=200)
    assert res.text.startswith("Bot čeka")
    bodies = [json.loads(r.content) for r in seen if r.method == "POST"]
    assert bodies[0]["generationConfig"]["maxOutputTokens"] == 200 and bodies[1]["generationConfig"]["maxOutputTokens"] == 800


async def test_gemini_errors_are_readable():
    with pytest.raises(LLMError, match="limit"):
        await gem([], status=429).generate("s", "q")
    with pytest.raises(LLMError, match="ključ"):
        await GeminiProvider(lambda: None, "gemini-x").generate("s", "q")


class FakeBridge:
    def __init__(self, present=True, answer="Lokalni odgovor."):
        self.present, self.answer, self.calls, self.idle = present, answer, [], None

    def status(self):
        return json.dumps({"state": "ready" if self.present else "no_model", "model_present": self.present,
                           "model_name": "gemma-4-E2B-it.litertlm", "size_mb": 2900})

    def generate(self, system, prompt, max_tokens, temperature, backend):
        self.calls.append((system, prompt, max_tokens, temperature, backend))
        return self.answer

    def load(self, backend):
        self.calls.append(("load", backend))

    def unload(self):
        self.calls.append(("unload",))

    def deleteModel(self):
        self.present = False

    def setIdleUnloadMinutes(self, n):
        self.idle = n


async def test_gemma_local_via_bridge():
    b = FakeBridge()
    p = GemmaLocalProvider("gpu", bridge=b)
    assert p.available and p.status()["supported"]
    res = await p.generate("sys", "q", max_tokens=300, temperature=0.2)
    assert res.text == "Lokalni odgovor." and res.model.startswith("gemma-4")
    assert b.calls[-1] == ("sys", "q", 300, 0.2, "gpu")
    assert not GemmaLocalProvider(bridge=FakeBridge(present=False)).available
    assert GemmaLocalProvider().status()["state"] == "unsupported"  # no Android here


def hub(provider="auto", local=None, key=None, **ai):
    cfg = AIConfig(provider=provider, **ai)
    return LLMHub(lambda: cfg, lambda: key, local=local or GemmaLocalProvider(bridge=FakeBridge(present=False)))


async def test_hub_provider_selection_and_budget():
    assert hub("off").active() is None and "isključen" in hub("off").why_unavailable()
    h = hub("auto", local=GemmaLocalProvider(bridge=FakeBridge()), key=KEY)
    assert h.active().name == "gemma_local"  # on-device first
    assert hub("auto", key=KEY).active().name == "gemini"
    assert hub("auto").active() is None
    h2 = hub("gemma_local", local=GemmaLocalProvider(bridge=FakeBridge()), max_calls_per_minute=2)
    await h2.complete("s", "a"); await h2.complete("s", "b")
    with pytest.raises(LLMError, match="previše"):
        await h2.complete("s", "c")
    assert h2.local._bridge.idle == 0  # AI supervisor on (default): the model stays loaded
    h3 = hub("gemma_local", local=GemmaLocalProvider(bridge=FakeBridge()), supervisor=False)
    h3.active()
    assert h3.local._bridge.idle == 10  # without supervision the idle-unload setting is forwarded


async def test_hub_timeout():
    class Slow(FakeBridge):
        def generate(self, *a):
            import time
            time.sleep(1.5)
            return "x"
    h = hub("gemma_local", local=GemmaLocalProvider(bridge=Slow()), timeout_s=5)
    with pytest.raises(LLMError, match="isteklo"):
        await h.complete("s", "q", timeout=0.3)


def test_parse_review_only_explicit_veto_counts():
    assert parse_review('{"verdict":"VETO","reason":"režim protiv"}')["verdict"] == "VETO"
    assert parse_review('Evo: {"verdict": "ok", "reason": "u redu"}')["verdict"] == "OK"
    for junk in ("VETO!!!", "", '{"verdict":"MAYBE"}', "ne znam", '{"verdict": "BUY"}'):
        assert parse_review(junk)["verdict"] == "OK"


def make_trader(tmp_path, bridge, **ai):
    db = Database(f"sqlite:///{tmp_path}/t.db")
    cfg = merge_patch(AppConfig(), {"ai": {"provider": "gemma_local", **ai}})
    db.kv_set("config", dump(cfg))
    tr = Trader(db, SecretStore(db, Fernet.generate_key()))
    tr.ai_hub.local = GemmaLocalProvider(bridge=bridge)
    return tr


def test_assistant_prompt_is_grounded_in_real_state(tmp_path):
    b = FakeBridge()
    tr = make_trader(tmp_path, b)
    res = asyncio.run(tr.assistant.chat("Zašto nema tradeova?"))
    system, prompt = b.calls[-1][0], b.calls[-1][1]
    assert "Nikad ne izmišljaj" in system and "Ne možeš otvarati" in system
    data = json.loads(prompt.split("PODACI (stvarno stanje bota):\n", 1)[1].split("\n\n", 1)[0])
    assert data["racun"]["equity"] == 10000.0 and data["nacin_rada"] == "PAPER"
    assert "Zašto nema tradeova?" in prompt and res.text == "Lokalni odgovor."


def _decision():
    from helpers import decision
    d = decision(direction=Direction.LONG)
    d.regime = "RANGE"
    d.costs = {"total_r": 0.1}
    return d


@pytest.mark.parametrize("mode,answer,expect_pass", [
    ("veto_only", '{"verdict":"VETO","reason":"trend protiv ulaza"}', False),
    ("veto_only", '{"verdict":"OK","reason":"u redu"}', True),
    ("veto_only", "nejasno", True),  # unclear answer never blocks or approves anything new
    ("advisory", '{"verdict":"VETO","reason":"oprez"}', True),  # advisory only annotates
    ("off", '{"verdict":"VETO","reason":"x"}', True),
])
def test_ai_review_can_only_stop_never_start(tmp_path, mode, answer, expect_pass):
    tr = make_trader(tmp_path, FakeBridge(answer=answer), review_mode=mode)
    d = _decision()
    executed = []

    async def fake_execute(dec):
        executed.append(dec)
        return True
    tr._execute = fake_execute
    asyncio.run(tr._handle_approved(d))
    assert bool(executed) is expect_pass
    if not expect_pass:
        assert d.outcome is Outcome.REJECT and d.status == "ai_veto"
    if mode != "off":
        assert any("AI drugi pogled" in r for r in d.reasons)


def test_ai_review_failure_keeps_system_decision(tmp_path):
    class Broken(FakeBridge):
        def generate(self, *a):
            raise RuntimeError("native crash")
    tr = make_trader(tmp_path, Broken(), review_mode="veto_only")
    executed = []

    async def fake_execute(dec):
        executed.append(dec)
        return True
    tr._execute = fake_execute
    d = _decision()
    asyncio.run(tr._handle_approved(d))
    assert executed and any("nije dostupan" in r for r in d.reasons)


TOKEN = "device-token-for-ai-tests-0123456789"


def test_ai_api_endpoints(tmp_path):
    from quanttitan.api.app import create_app
    tr = make_trader(tmp_path, FakeBridge(answer="Račun je na 10.000 USDT."))
    app = create_app(tr, Auth(tr.db, TOKEN), autostart=False, history_dir=str(tmp_path / "h"))
    H = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app) as c:
        st = c.get("/api/ai/status", headers=H).json()
        assert st["active"] == "gemma_local" and st["local"]["model_present"]
        r = c.post("/api/ai/chat", headers=H, json={"message": "Kako stoji račun?", "history": [{"role": "user", "text": "bok"}]})
        assert r.status_code == 200 and r.json()["text"].startswith("Račun") and r.json()["provider"] == "gemma_local"
        assert c.post("/api/ai/chat", headers=H, json={"message": "  "}).status_code == 400
        assert c.post("/api/ai/explain", headers=H, json={"kind": "day"}).status_code == 200
        assert c.post("/api/ai/explain", headers=H, json={"kind": "trade", "id": "nope"}).status_code == 400
        # Gemini key is stored encrypted and never echoed
        assert c.post("/api/keys", headers=H, json={"env": "gemini", "key": KEY}).status_code == 200
        assert KEY not in c.get("/api/keys", headers=H).text
        assert c.get("/api/keys", headers=H).json()["gemini"]["set"]
        for bad in ("bad key with spaces x", "short"):
            assert c.post("/api/keys", headers=H, json={"env": "gemini", "key": bad}).status_code == 400
        # formats Google uses / phone copy-paste artefacts are accepted
        for good in ("AQ.Ab8RN6Jq-x_ZyLmNoPqRsTuVwXyZ012345", '  "AIzaSyD-abcdefghijklmnopqrstuvwxyz0123"  ', "key=AIzaSyD-abcdefghijklmnopqrstuvwxyz0123"):
            assert c.post("/api/keys", headers=H, json={"env": "gemini", "key": good}).status_code == 200
        assert tr.secrets.get("gemini_api_key") == "AIzaSyD-abcdefghijklmnopqrstuvwxyz0123"
        assert c.post("/api/ai/local/delete", headers=H, json={}).status_code == 400  # needs confirmation
        assert c.post("/api/ai/local/delete", headers=H, json={"confirm": True}).json()["model_present"] is False
        assert c.get("/api/ai/status", headers=H).json()["active"] is None
        assert c.post("/api/ai/chat", json={"message": "x"}).status_code == 401


def test_saving_key_or_loading_model_switches_ai_on(tmp_path):
    from quanttitan.api.app import create_app
    tr = make_trader(tmp_path, FakeBridge())
    tr.update_config({"ai": {"provider": "off"}}, "test")
    app = create_app(tr, Auth(tr.db, TOKEN), autostart=False, history_dir=str(tmp_path / "h"))
    H = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app) as c:
        assert c.get("/api/ai/status", headers=H).json()["active"] is None
        assert c.post("/api/ai/local/load", headers=H, json={}).status_code == 200
        st = c.get("/api/ai/status", headers=H).json()
        assert st["provider"] == "auto" and st["active"] == "gemma_local"
        tr.update_config({"ai": {"provider": "gemini"}}, "test")  # an explicit choice is never overridden
        r = c.post("/api/keys", headers=H, json={"env": "gemini", "key": KEY})
        assert r.json()["ai_provider"] == "gemini"


# ---------------------------------------------------------------------- AI supervisor
from quanttitan.ai import supervisor as sup_mod  # noqa: E402
from quanttitan.ai.supervisor import parse_note, rule_floor  # noqa: E402

OK_NOTE = '{"status": "OK", "sazetak": "Bot čeka priliku, rizik je nizak.", "tocke": ["Nema otvorenih pozicija"]}'


def test_parse_note_is_lenient():
    n = parse_note("Evo procjene: " + OK_NOTE + " hvala")
    assert n["status"] == "OK" and n["parsed"] and n["points"] == ["Nema otvorenih pozicija"]
    assert parse_note('{"status": "pažnja", "sazetak": "x", "tocke": "jedna"}')["status"] == "PAZNJA"
    assert parse_note('{"status": "SUPER", "sazetak": "x"}')["status"] == "PAZNJA"  # unknown → look closer
    n = parse_note("UPOZORENJE: dnevni gubitak je blizu limita.")
    assert n["status"] == "UPOZORENJE" and not n["parsed"] and "dnevni" in n["summary"]
    assert parse_note("Sve je u redu.")["status"] == "OK"


def test_rule_floor_never_hides_hard_facts():
    assert rule_floor({}) == ("OK", [])
    lvl, facts = rule_floor({"aktivni_circuit_breakeri": {"SAFE_STATE": "podaci kasne"}})
    assert lvl == "UPOZORENJE" and "SAFE_STATE" in facts[0]
    lvl, facts = rule_floor({"rizik": {"daily_loss_pct": 1.7, "daily_limit_pct": 2.0}})
    assert lvl == "PAZNJA" and "dnevnog" in facts[0]
    assert rule_floor({"rizik": {"daily_loss_pct": 2.0, "daily_limit_pct": 2.0}})[0] == "UPOZORENJE"
    assert rule_floor({"rizik": {"consecutive_losses": 4, "max_consecutive_losses": 5}})[0] == "PAZNJA"


async def test_supervisor_checks_skips_when_unchanged_and_reacts_to_events(tmp_path):
    b = FakeBridge(answer=OK_NOTE)
    tr = make_trader(tmp_path, b)
    sv = tr.supervisor
    assert sv.enabled and tr.status()["ai"]["on"]
    n = await sv.check("interval")
    assert n["status"] == "OK" and n["provider"] == "gemma_local" and "čeka" in n["summary"]
    assert "NADZORNIK" in b.calls[-1][0] and "PODACI" in b.calls[-1][1]
    calls = len(b.calls)
    assert await sv.check("interval") is None and len(b.calls) == calls  # nothing new → no model call
    sv.event("zatvoren trade BTCUSDT LONG: -12.00 USDT")
    n2 = await sv.check("event")
    assert len(b.calls) == calls + 1 and n2["events"] == ["zatvoren trade BTCUSDT LONG: -12.00 USDT"]
    assert "zatvoren trade" in b.calls[-1][1] and not sv.events
    assert [x["id"] for x in sv.recent()] == [n2["id"], n["id"]]
    assert tr.status()["ai"]["last"]["summary"] == n2["summary"]
    # notes survive a restart
    tr2 = Trader(tr.db, tr.secrets)
    assert len(tr2.supervisor.notes) == 2


async def test_supervisor_warning_floor_and_alert(tmp_path):
    tr = make_trader(tmp_path, FakeBridge(answer=OK_NOTE))  # the model says OK…
    tr.risk.breakers.safe_state("market data stale for all symbols")
    n = await tr.supervisor.check("manual")
    assert n["status"] == "UPOZORENJE" and "SAFE_STATE" in n["points"][0]  # …the facts say otherwise
    alerts = [a for a in tr.db.alerts(50) if a["kind"] == "ai_warning"]
    assert len(alerts) == 1 and alerts[0]["severity"] == "warning"
    await tr.supervisor.check("manual")  # same warning again: no second notification within the hour
    assert len([a for a in tr.db.alerts(50) if a["kind"] == "ai_warning"]) == 1


async def test_supervisor_unavailable_and_failure_are_harmless(tmp_path):
    class Broken(FakeBridge):
        def generate(self, *a):
            raise RuntimeError("OOM")
    tr = make_trader(tmp_path, Broken())
    tr.supervisor.event("otvoren trade")
    assert await tr.supervisor.check("event") is None
    assert tr.supervisor.state == "error" and "OOM" in tr.supervisor.last_error
    assert list(tr.supervisor.events)  # the event is kept for the next check
    tr.update_config({"ai": {"provider": "off"}}, "test")
    assert not tr.supervisor.enabled and tr.supervisor.brief()["state"] == "off"
    tr.update_config({"ai": {"provider": "gemma_local", "supervisor": False}}, "test")
    assert not tr.supervisor.enabled


async def test_supervisor_loop_warm_up_and_event(tmp_path, monkeypatch):
    monkeypatch.setattr(sup_mod, "EVENT_DEBOUNCE_S", 0)
    monkeypatch.setattr(sup_mod, "MIN_EVENT_GAP_S", 0)

    class Cold(FakeBridge):
        def status(self):
            d = json.loads(super().status())
            d["loaded"] = any(c[0] == "load" for c in self.calls)
            return json.dumps(d)
    b = Cold(answer=OK_NOTE)
    tr = make_trader(tmp_path, b, provider="auto")
    tr.supervisor.hub.local._bridge = b
    task = asyncio.create_task(tr.supervisor.run())
    for _ in range(50):
        await asyncio.sleep(0.02)
        if ("load", "cpu") in b.calls:
            break
    assert ("load", "cpu") in b.calls  # model loaded at start, no waiting for the first question
    tr.supervisor.event("aktiviran circuit breaker DAILY_LOSS")
    for _ in range(100):
        await asyncio.sleep(0.02)
        if tr.supervisor.notes:
            break
    task.cancel()
    assert tr.supervisor.notes and tr.supervisor.notes[-1]["trigger"] == "event"
    assert tr.supervisor.next_check_ms > 0


def test_supervisor_api(tmp_path):
    from quanttitan.api.app import create_app
    tr = make_trader(tmp_path, FakeBridge(answer=OK_NOTE))
    app = create_app(tr, Auth(tr.db, TOKEN), autostart=False, history_dir=str(tmp_path / "h"))
    H = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(app) as c:
        assert c.get("/api/ai/status", headers=H).json()["supervisor"]["on"]
        n = c.post("/api/ai/supervise", headers=H, json={}).json()
        assert n["status"] == "OK" and n["trigger"] == "manual"
        r = c.get("/api/ai/notes", headers=H).json()
        assert r["notes"][0]["id"] == n["id"] and r["supervisor"]["last"]["status"] == "OK"
        assert c.get("/api/status", headers=H).json()["ai"]["last"]["summary"] == n["summary"]
        tr.update_config({"ai": {"provider": "off"}}, "test")
        assert c.post("/api/ai/supervise", headers=H, json={}).status_code == 400
        assert c.get("/api/ai/notes").status_code == 401
