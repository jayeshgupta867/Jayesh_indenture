"""Load the cached market data (data/*.csv.gz) written by scripts/fetch_data.py."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


class DataMissing(FileNotFoundError):
    pass


def _read(name: str) -> pd.DataFrame:
    f = DATA / name
    if not f.exists():
        raise DataMissing(f"{f} not found: run `python scripts/fetch_data.py` first")
    return pd.read_csv(f, index_col=0, parse_dates=True).sort_index()


def verify_checksums() -> dict:
    meta = json.loads((DATA / "meta.json").read_text())
    out = {}
    for name, m in meta["files"].items():
        out[name] = hashlib.sha256((DATA / name).read_bytes()).hexdigest() == m["sha256"]
    return out


def load() -> dict[str, pd.DataFrame]:
    close, adj, vol = _read("close.csv.gz"), _read("adj_close.csv.gz"), _read("volume.csv.gz")
    vix = _read("vix.csv.gz")["VIX"]
    idx = adj.index[adj["SPY"].notna()]
    return {"close": close.loc[idx], "adj": adj.loc[idx], "volume": vol.loc[idx], "vix": vix.reindex(idx).ffill()}
