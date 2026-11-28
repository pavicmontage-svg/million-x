import hashlib
import io
import zipfile
from datetime import date

import httpx
import numpy as np
import pytest

from mxbot.data.store import read_frame
from mxbot.data.vision import Dataset, VisionDownloader, find_gaps, parse_csv_bytes

H4 = 4 * 3600 * 1000


def kline_rows(start_ms, n, step, micro=False, skip=()):
    rows = []
    for i in range(n):
        if i in skip:
            continue
        t = start_ms + i * step
        o, c = 100 + i, 101 + i
        tt, ct = (t * 1000, (t + step - 1) * 1000) if micro else (t, t + step - 1)
        rows.append(f"{tt},{o},{c + 1},{o - 1},{c},10.5,{ct},1050.0,7,5.0,500.0,0")
    return rows


def make_zip(name, lines, header=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name.replace(".zip", ".csv"), "\n".join(([header] if header else []) + lines) + "\n")
    return buf.getvalue()


HEADER = "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"


class Archive:
    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.bad_checksum: set[str] = set()
        self.requests: list[str] = []

    def add(self, path, data):
        self.files[path] = data

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.replace("/data/", "", 1)
        self.requests.append(path)
        if path.endswith(".CHECKSUM"):
            base = path[:-9]
            if base not in self.files:
                return httpx.Response(404)
            digest = hashlib.sha256(self.files[base]).hexdigest()
            if base in self.bad_checksum:
                digest = "0" * 64
            return httpx.Response(200, text=f"{digest}  {base.rsplit('/', 1)[-1]}")
        return httpx.Response(200, content=self.files[path]) if path in self.files else httpx.Response(404)


def test_parse_header_and_microseconds():
    with_header = ("\n".join([HEADER] + kline_rows(1_759_276_800_000, 2, H4))).encode()
    micro = ("\n".join(kline_rows(1_759_276_800_000, 2, H4, micro=True))).encode()
    a, b = parse_csv_bytes(with_header, "klines"), parse_csv_bytes(micro, "klines")
    assert list(a["open_time"]) == list(b["open_time"]) == [1_759_276_800_000, 1_759_276_800_000 + H4]
    assert b["close_time"].iloc[0] == 1_759_276_800_000 + H4 - 1
    f = parse_csv_bytes(b"calc_time,funding_interval_hours,last_funding_rate\n1577836800000,8,-0.00012359\n",
                        "fundingRate")
    assert f["funding_rate"].iloc[0] == pytest.approx(-0.00012359)


def test_find_gaps():
    t = np.array([0, 1, 2, 5, 6, 10]) * 60_000
    assert find_gaps(t, 60_000) == [{"after_ms": 120_000, "next_ms": 300_000, "missing": 2},
                                    {"after_ms": 360_000, "next_ms": 600_000, "missing": 3}]


async def test_download_month_daily_fallback_gaps_checksum_and_rerun(tmp_path):
    arc = Archive()
    sep_start = 1_756_684_800_000          # 2025-09-01
    oct_start = 1_759_276_800_000          # 2025-10-01
    nov_start = 1_761_955_200_000          # 2025-11-01
    root = "futures/um/monthly/klines/BTCUSDT/4h"
    arc.add(f"{root}/BTCUSDT-4h-2025-09.zip", make_zip("BTCUSDT-4h-2025-09.zip",
                                                     kline_rows(sep_start, 180, H4, skip={50, 51})))
    arc.add(f"{root}/BTCUSDT-4h-2025-10.zip", make_zip("BTCUSDT-4h-2025-10.zip", kline_rows(oct_start, 186, H4),
                                                     header=HEADER))
    # running month (today = 2025-11-03): daily files for 1st and 2nd
    for d in (1, 2):
        name = f"BTCUSDT-4h-2025-11-0{d}.zip"
        arc.add(f"futures/um/daily/klines/BTCUSDT/4h/{name}",
                make_zip(name, kline_rows(nov_start + (d - 1) * 6 * H4, 6, H4)))
    arc.add("futures/um/monthly/klines/BTCUSDT/4h/BTCUSDT-4h-2025-08.zip", b"corrupt")
    arc.bad_checksum.add("futures/um/monthly/klines/BTCUSDT/4h/BTCUSDT-4h-2025-08.zip")

    client = httpx.AsyncClient(transport=httpx.MockTransport(arc.handler))
    dl = VisionDownloader(tmp_path, client=client, today=date(2025, 11, 3))
    ds = Dataset("um", "klines", "BTCUSDT", "4h")
    rep = await dl.download(ds, date(2025, 7, 1))
    assert rep.rows == 178 + 186 + 12
    assert rep.checksum_failures == ["BTCUSDT-4h-2025-08.zip"]
    assert "BTCUSDT-4h-2025-07.zip" in rep.files_missing          # old month: no daily probing
    assert not any("daily/klines/BTCUSDT/4h/BTCUSDT-4h-2025-07" in r for r in arc.requests)
    assert rep.gaps == [{"after_ms": sep_start + 49 * H4, "next_ms": sep_start + 52 * H4, "missing": 2}]
    df = read_frame(ds.store_base(tmp_path))
    assert df["open_time"].is_monotonic_increasing and df["open_time"].is_unique

    # second run uses the cache and does not duplicate rows
    n_req = len(arc.requests)
    rep2 = await dl.download(ds, date(2025, 9, 1))
    assert rep2.rows == rep.rows
    assert len(arc.requests) == n_req + 0   # Sep/Oct/Nov cached (Aug not requested this time)


async def test_funding_interval_report(tmp_path):
    arc = Archive()
    rows = ["calc_time,funding_interval_hours,last_funding_rate"]
    t = 1_759_276_800_000
    for i in range(5):
        rows.append(f"{t},8,0.0001")
        t += 8 * 3_600_000
    for i in range(3):                    # interval switched to 4h
        rows.append(f"{t},4,0.0005")
        t += 4 * 3_600_000
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("X-fundingRate-2025-10.csv", "\n".join(rows) + "\n")
    arc.add("futures/um/monthly/fundingRate/XUSDT/XUSDT-fundingRate-2025-10.zip", buf.getvalue())
    dl = VisionDownloader(tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(arc.handler)),
                          today=date(2025, 12, 15))
    rep = await dl.download(Dataset("um", "fundingRate", "XUSDT"), date(2025, 10, 1), date(2025, 10, 31))
    assert rep.rows == 8 and rep.funding_intervals_h == {"4": 2, "8": 5}
    # the first 4h row is declared 4 but follows an 8h gap -> exactly one mismatch, visible in the report
    assert rep.funding_interval_mismatches == 1


@pytest.mark.network
async def test_real_archive_small_range(tmp_path):
    """Smoke test against the real archive (needs internet)."""
    dl = VisionDownloader(tmp_path)
    try:
        rep = await dl.download(Dataset("um", "klines", "BTCUSDT", "4h"), date(2024, 1, 1), date(2024, 2, 29))
    except httpx.HTTPError as e:
        pytest.skip(f"no network: {e}")
    finally:
        await dl.aclose()
    assert rep.rows == (31 + 29) * 6 and rep.gaps == [] and not rep.checksum_failures
