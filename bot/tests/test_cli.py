import json

from mxbot.cli import build_parser, main


def test_all_spec_commands_exist():
    sub = next(a for a in build_parser()._actions if a.dest == "command")
    for cmd in ("download-data", "backtest", "paper", "demo", "live", "status", "kill", "restart", "cashflow",
                "integration-test", "preflight", "telegram-test", "config-check"):
        assert cmd in sub.choices


def test_live_is_locked_and_future_commands_refuse(tmp_path, capsys):
    assert main(["--data-dir", str(tmp_path), "live"]) == 2
    assert "zaključano" in capsys.readouterr().out
    assert main(["--data-dir", str(tmp_path), "restart"]) == 2                    # needs --reset-peak


def test_config_check_masks_secrets(tmp_path, capsys, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("BINANCE_DEMO_API_KEY=abcdefghijklmnop\nBINANCE_DEMO_API_SECRET=supersecretvalue99\n")
    monkeypatch.delenv("BINANCE_DEMO_API_KEY", raising=False)
    monkeypatch.delenv("BINANCE_DEMO_API_SECRET", raising=False)
    assert main(["--env", str(env), "--data-dir", str(tmp_path), "config-check"]) == 0
    out = capsys.readouterr().out
    assert "supersecretvalue99" not in out and "abcdefghijklmnop" not in out
    assert json.loads(out)["config"]["general"]["mode"] == "demo"


def test_integration_test_requires_confirmation_for_orders(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert main(["--data-dir", str(tmp_path), "integration-test", "--orders"]) == 2
    assert "Prekinuto" in capsys.readouterr().out
