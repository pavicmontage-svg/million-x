import json

from mxbot.android_entry import run_job


def test_selftest_and_config_jobs(tmp_path):
    sec = json.dumps({"BINANCE_DEMO_API_KEY": "key-123456", "BINANCE_DEMO_API_SECRET": "secret-123456"})
    r = json.loads(run_job("selftest", "{}", sec, str(tmp_path)))
    assert r["ok"] and r["checks"]["signature_ok"] and r["checks"]["timezone_ok"] and r["checks"]["has_demo_keys"]
    r = json.loads(run_job("config", json.dumps({"overrides": {"risk": {"daily_loss_limit_pct": 1.5}}}), sec,
                           str(tmp_path)))
    assert r["config"]["risk"]["daily_loss_limit_pct"] == 1.5
    assert r["config"]["general"]["data_dir"] == str(tmp_path / "data")
    assert "secret-123456" not in json.dumps(r)
    assert "secret-123456" not in (tmp_path / "logs" / "mxbot.jsonl").read_text()


def test_bad_job_and_bad_config_return_errors(tmp_path):
    assert json.loads(run_job("nope", "{}", "{}", str(tmp_path))) == {"ok": False, "error": "unknown job nope"}
    r = json.loads(run_job("config", json.dumps({"overrides": {"strategy_a": {"risk_per_trade_pct": 5}}}), "{}",
                           str(tmp_path)))
    assert r["ok"] is False and "risk_per_trade_pct" in r["error"]


def test_preflight_without_keys_is_refused(tmp_path):
    r = json.loads(run_job("preflight", "{}", "{}", str(tmp_path)))
    assert r["ok"] is False and "API" in r["error"]
