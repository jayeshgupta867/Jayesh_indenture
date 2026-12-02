"""Download the market data for the study, once, and save it in data/.

    pip install yfinance pandas
    python scripts/fetch_data.py               # the study's fixed window
    python scripts/fetch_data.py --to-today    # extend to today (for the live risk forecast)

Daily close, adjusted close and volume for the fund's ~100 stocks and SPY, plus the VIX,
from 2009-01-01 to the fixed END date, from Yahoo Finance. The files are committed to the
repo so every result can be reproduced without downloading again. meta.json records when
and from where the data came, with a checksum of each file.
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from research.universe import BENCHMARK, UNIVERSE, VIX  # noqa: E402

START, END = "2009-01-01", "2025-11-29"   # END is exclusive in yfinance: last day 2025-11-28
OUT = ROOT / "data"


def main() -> int:
    import yfinance as yf

    global END
    if "--to-today" in sys.argv:          # live use (scripts/update_risk.py); the study uses the fixed END
        END = (datetime.now(timezone.utc)).strftime("%Y-%m-%d")

    OUT.mkdir(exist_ok=True)
    tickers = sorted(UNIVERSE) + [BENCHMARK]
    print(f"Downloading {len(tickers)} tickers + VIX, {START} to {END} ...")
    raw = yf.download(tickers, start=START, end=END, auto_adjust=False, progress=True,
                      threads=True, group_by="column")
    vix = yf.download(VIX, start=START, end=END, auto_adjust=False, progress=False)
    if raw is None or raw.empty or vix is None or vix.empty:
        print("Download failed: empty result. Check your internet connection and try again.")
        return 1
    files = {
        "close.csv.gz": raw["Close"],
        "adj_close.csv.gz": raw["Adj Close"],
        "volume.csv.gz": raw["Volume"],
        "vix.csv.gz": vix["Close"].squeeze().rename("VIX").to_frame(),
    }
    missing = [t for t in tickers if t not in raw["Adj Close"].columns or raw["Adj Close"][t].dropna().empty]
    meta = {"source": "Yahoo Finance via yfinance " + getattr(yf, "__version__", "?"),
            "downloaded_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "start": START, "end_exclusive": END, "tickers": tickers, "missing": missing, "files": {}}
    for name, df in files.items():
        df = df.sort_index()
        df.index = pd.to_datetime(df.index).tz_localize(None) if getattr(df.index, "tz", None) else pd.to_datetime(df.index)
        df.index.name = "date"
        df.round(6).to_csv(OUT / name, compression={"method": "gzip", "mtime": 0})
        meta["files"][name] = {"rows": len(df), "cols": df.shape[1],
                               "sha256": hashlib.sha256((OUT / name).read_bytes()).hexdigest()}
        print(f"  saved data/{name}: {len(df)} days x {df.shape[1]} columns")
    (OUT / "meta.json").write_text(json.dumps(meta, indent=2))
    print(f"Done. Missing tickers: {missing or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
