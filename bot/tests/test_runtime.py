import json
import logging
import subprocess
import sys

import pytest

from mxbot.monitoring.logs import setup_logging
from mxbot.runtime.clock import fmt_dual
from mxbot.runtime.lock import AlreadyRunning, InstanceLock


def test_second_instance_refused(tmp_path):
    path = tmp_path / "mx.lock"
    with InstanceLock(path):
        # a separate process must not get the lock either
        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "from mxbot.runtime.lock import InstanceLock, AlreadyRunning\n"
            "try:\n    InstanceLock(%r).acquire(); print('GOT')\n"
            "except AlreadyRunning: print('REFUSED')\n"
        ) % (str(__import__("mxbot").__path__[0].rsplit("/", 1)[0]), str(path))
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        assert out.stdout.strip() == "REFUSED", out.stderr
        with pytest.raises(AlreadyRunning):
            InstanceLock(path).acquire()
    # released -> can be taken again
    InstanceLock(path).acquire().release()


def test_logs_redact_secrets(tmp_path, capsys):
    secret = "SuperSecretApiValue123"
    log = setup_logging(tmp_path, secrets=[secret])
    log.info("calling https://demo-fapi.binance.com/fapi/v1/order?symbol=BTCUSDT&signature=%s key=%s",
             "a" * 64, secret)
    log.warning("telegram https://api.telegram.org/bot123456:ABCDEFG/sendMessage",
                extra={"data": {"apiKey": secret, "listen": "listenKey=" + "x" * 60}})
    for h in log.handlers:
        h.flush()
    text = (tmp_path / "mxbot.jsonl").read_text() + capsys.readouterr().out
    assert secret not in text
    assert "a" * 64 not in text and "123456:ABCDEFG" not in text and "x" * 60 not in text
    lines = [json.loads(x) for x in (tmp_path / "mxbot.jsonl").read_text().splitlines()]
    assert lines[0]["level"] == "INFO" and lines[0]["ts"].endswith("Z")
    assert logging.getLogger("httpx").level >= logging.WARNING


def test_dual_time_format():
    # 2026-07-01 12:00 UTC is 14:00 in Zagreb (CEST), 2026-01-15 12:00 UTC is 13:00 (CET)
    assert fmt_dual(1782907200000).endswith("(14:00:00 Europe/Zagreb)")
    assert fmt_dual(1768478400000).endswith("(13:00:00 Europe/Zagreb)")
