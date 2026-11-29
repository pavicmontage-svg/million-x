import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from mxbot.config import Secrets, Settings, load_settings, parse_env_file
from mxbot.config.schema import HARD_MAX_RISK_PER_TRADE_PCT

ROOT = Path(__file__).resolve().parents[1]


def test_settings_yaml_equals_spec_defaults():
    pytest.importorskip("yaml")
    from_file = json.loads(load_settings(ROOT / "config" / "settings.yaml").json())
    defaults = json.loads(Settings().json())
    # the only intended difference: strategies that passed the validation (spec 10) are enabled
    assert from_file["strategy_a"].pop("enabled") is True
    defaults["strategy_a"].pop("enabled")
    assert from_file["strategy_b"]["enabled"] is False and from_file["strategy_c"]["enabled"] is False
    assert from_file == defaults


def test_packaged_json_equals_settings_yaml():
    pytest.importorskip("yaml")
    assert load_settings("packaged").json() == load_settings(ROOT / "config" / "settings.yaml").json()


def test_spec_defaults():
    s = Settings()
    assert s.general.mode.value == "demo"
    assert s.general.capital_cap_usdt == 5000
    assert s.strategy_a.risk_per_trade_pct == 0.4 and s.strategy_c.risk_per_trade_pct == 0.2
    assert s.strategy_a.leverage == 3 and s.strategy_c.leverage == 3 and s.strategy_b.short_leverage == 2
    assert s.risk.correlated_same_direction_risk_pct == 0.9 and s.risk.total_open_risk_pct == 2.0
    assert s.risk.daily_loss_limit_pct == 2 and s.risk.drawdown_kill_pct == 15
    assert s.risk.restart_half_risk_until_gain_pct == 5
    assert s.strategy_a.time_stop.bars == 20 and s.strategy_c.c1.time_stop.bars == 16
    assert s.strategy_c.c2.time_stop.bars == 8 and s.strategy_c.c2.min_rr == 1.2
    assert s.execution.stop_working_type == "MARK_PRICE" and s.execution.stop_price_protect is False
    assert not (s.strategy_a.enabled or s.strategy_b.enabled or s.strategy_c.enabled)
    assert s.exchange.allowed_contract_types == ["PERPETUAL"] and s.exchange.allowed_underlying_types == ["COIN"]


@pytest.mark.parametrize("override", [
    {"strategy_a": {"risk_per_trade_pct": HARD_MAX_RISK_PER_TRADE_PCT + 0.01}},
    {"strategy_c": {"risk_per_trade_pct": 1.5}},
    {"strategy_a": {"leverage": 4}},
    {"strategy_b": {"short_leverage": 3}},
    {"risk": {"max_effective_leverage": 5}},
    {"general": {"mode": "live"}},
    {"risk": {"drawdown_half_risk_pct": 20}},  # must stay below kill threshold
    {"strategy_a": {"initial_stop_atr": 1.0}},  # below minimum stop
    {"strategy_b": {"margin_add_trigger_pct": 25}},  # must trigger before the 20 % stop
    {"unknown_section": {}},
    {"risk": {"typo_key": 1}},
])
def test_invalid_configs_rejected(override):
    with pytest.raises(ValidationError):
        load_settings(overrides=override)


def test_overrides_merge_deep(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"risk": {"daily_loss_limit_pct": 1.5}}))
    s = load_settings(p, overrides={"risk": {"brakes": {"max_orders_per_minute": 10}}})
    assert s.risk.daily_loss_limit_pct == 1.5
    assert s.risk.brakes.max_orders_per_minute == 10
    assert s.risk.drawdown_kill_pct == 15  # untouched default survives


def test_env_file_and_secret_masking(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "# comment\nBINANCE_DEMO_API_KEY=abcd1234efgh5678\nexport BINANCE_DEMO_API_SECRET='s3cr3t-value'\n"
        "TELEGRAM_BOT_TOKEN=\"123:ABC\"  \nTELEGRAM_CHAT_ID=42 # inline\n"
    )
    assert parse_env_file(env)["TELEGRAM_CHAT_ID"] == "42"
    monkeypatch.delenv("BINANCE_DEMO_API_KEY", raising=False)
    s = Secrets.load(env)
    assert s.demo_api_key == "abcd1234efgh5678" and s.demo_api_secret == "s3cr3t-value"
    assert s.spot_key == s.demo_api_key  # spot falls back to futures demo keys
    assert "abcd1234efgh5678" not in repr(s) and "s3cr3t" not in repr(s)
    assert "s3cr3t" not in json.dumps(s.describe())
    monkeypatch.setenv("BINANCE_DEMO_API_KEY", "from-environment-1")
    assert Secrets.load(env).demo_api_key == "from-environment-1"
