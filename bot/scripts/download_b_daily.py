"""Download what strategy B's point-in-time universe needs (daily volumes + funding)."""
import asyncio, json, sys, time
from datetime import date
sys.path.insert(0, "src")
from mxbot.data.vision import Dataset, VisionDownloader

END = date(2026, 10, 31)          # last full month (funding archives are monthly only)


async def main():
    lst = json.load(open("data/b_universe_listing.json"))
    months = lst["perp_1d_months"]
    dl = VisionDownloader("data", concurrency=32)
    sem = asyncio.Semaphore(12)
    done, t0 = 0, time.time()
    summary = {}

    async def one(sym):
        nonlocal done
        ms = months.get(sym) or []
        if not ms:
            return
        start = date(ms[0][0], ms[0][1], 1)
        async with sem:
            reps = []
            for ds in (Dataset("um", "klines", sym, "1d"), Dataset("spot", "klines", sym, "1d"),
                       Dataset("um", "fundingRate", sym)):
                reps.append((await dl.download(ds, start, END)).to_dict())
            summary[sym] = [{k: r[k] for k in ("dataset", "rows", "gap_count", "checksum_failures")} for r in reps]
        done += 1
        if done % 25 == 0:
            print(f"{done}/{len(months)} symbols {time.time() - t0:.0f}s", flush=True)
    await asyncio.gather(*(one(s) for s in lst["candidates"]))
    await dl.aclose()
    json.dump(summary, open("data/reports/b_daily_download.json", "w"), indent=1)
    print("done", len(summary), f"{time.time() - t0:.0f}s")

asyncio.run(main())
