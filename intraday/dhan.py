"""DhanHQ v2 market-data client (read-only).

Only data endpoints are used: historical candles and quotes. Nothing here
places, modifies or cancels orders.

Credentials come from environment variables or a `.env` file in the project
folder (never commit it):
    DHAN_CLIENT_ID=1000000001
    DHAN_ACCESS_TOKEN=eyJ...
Generate the token at web.dhan.co -> My Profile -> Access DhanHQ APIs.
Historical and live data need Dhan's Data API plan (about Rs 499/month as of
Nov 2026); without it, calls fail with an error such as DH-902/DH-905.

Endpoints (https://api.dhan.co/v2):
    POST /charts/intraday     1/5/15/25/60-min candles, 5 years back, <= 90 days per call
    POST /charts/historical   daily candles since listing
    POST /marketfeed/ltp      last price for up to 1000 instruments, 1 call/second
Data APIs allow 5 calls/second.
"""
import http.client
import io
import json
import os
import time as _time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional

import pandas as pd

BASE_URL = "https://api.dhan.co/v2"
SCRIP_MASTER_URLS = [
    "https://images.dhan.co/api-data/api-scrip-master-detailed.csv",
    "https://images.dhan.co/api-data/api-scrip-master.csv",
]
# Indices live in segment IDX_I. NIFTY 50 = 13.
INDEX_IDS = {"NIFTY": "13", "NIFTY50": "13", "^NSEI": "13"}
MAX_INTRADAY_DAYS = 88          # Dhan allows 90; stay a little under


class DhanError(RuntimeError):
    pass


def load_env(path: str = ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines, # comments. Existing env vars win."""
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def saved_token() -> str:
    """On Heroku the renewed token lives in Postgres (see intraday/store.py)."""
    from . import store
    return (store.get("dhan_token") or "") if store.using_db() else ""


class DhanClient:
    def __init__(self, client_id: Optional[str] = None, access_token: Optional[str] = None,
                 cache_dir: str = "data/cache/dhan", min_interval: float = 0.22, verbose: bool = True):
        load_env()
        self.client_id = client_id or os.environ.get("DHAN_CLIENT_ID", "")
        self.access_token = access_token or saved_token() or os.environ.get("DHAN_ACCESS_TOKEN", "")
        if not self.access_token:
            raise DhanError("No Dhan access token. Put DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN in a .env file "
                            "(see .env.example) or in your environment.")
        self.cache_dir = cache_dir
        self.min_interval = min_interval          # 5 data calls/second
        self.verbose = verbose
        self._last_call = 0.0
        self._ids: Optional[Dict[str, str]] = None
        os.makedirs(cache_dir, exist_ok=True)

    # ---------------- HTTP ----------------
    def _post(self, path: str, body: dict, retries: int = 4) -> dict:
        wait = self.min_interval - (_time.time() - self._last_call)
        if wait > 0:
            _time.sleep(wait)
        data = json.dumps(body).encode()
        headers = {"access-token": self.access_token, "client-id": self.client_id,
                   "Content-Type": "application/json", "Accept": "application/json"}
        for attempt in range(retries + 1):
            self._last_call = _time.time()
            req = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")
                if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                    _time.sleep(1.5 * (attempt + 1))
                    continue
                raise DhanError(f"Dhan {path} failed (HTTP {e.code}): {text[:300]}") from None
            except (OSError, http.client.HTTPException, ValueError) as e:
                # URLError, a timeout or dropped connection while reading, or a garbled reply
                if attempt < retries:
                    _time.sleep(1.5 * (attempt + 1))
                    continue
                raise DhanError(f"Could not reach Dhan ({getattr(e, 'reason', None) or repr(e)})") from None
        return {}

    # ---------------- security IDs ----------------
    def security_ids(self) -> Dict[str, str]:
        """NSE equity symbol -> Dhan securityId, from Dhan's scrip master (cached for a day).
        If the download fails, put a CSV `data/dhan_symbols.csv` with columns symbol,security_id."""
        if self._ids is not None:
            return self._ids
        ids: Dict[str, str] = {}
        override = "data/dhan_symbols.csv"
        cache = os.path.join(self.cache_dir, "scrip_master_nse_eq.csv")
        fresh = os.path.exists(cache) and _time.time() - os.path.getmtime(cache) < 86400
        if not fresh:
            for url in SCRIP_MASTER_URLS:
                try:
                    raw = urllib.request.urlopen(url, timeout=60).read().decode(errors="replace")
                    df = parse_scrip_master(pd.read_csv(io.StringIO(raw), low_memory=False))
                    if not df.empty:
                        df.to_csv(cache, index=False)
                        break
                except Exception as e:  # try the next URL
                    if self.verbose:
                        print(f"  scrip master {url}: {e}")
        if os.path.exists(cache):
            d = pd.read_csv(cache, dtype=str)
            ids.update(dict(zip(d["symbol"], d["security_id"])))
        if os.path.exists(override):
            d = pd.read_csv(override, dtype=str)
            ids.update(dict(zip(d["symbol"].str.upper(), d["security_id"])))
        if not ids:
            raise DhanError("Couldn't load Dhan security IDs. Create data/dhan_symbols.csv (symbol,security_id).")
        self._ids = ids
        return ids

    def _instrument(self, symbol: str):
        s = symbol.upper()
        if s in INDEX_IDS:
            return INDEX_IDS[s], "IDX_I", "INDEX"
        sid = self.security_ids().get(s)
        if sid is None:
            raise DhanError(f"No Dhan security ID for {symbol}")
        return sid, "NSE_EQ", "EQUITY"

    # ---------------- candles ----------------
    def intraday(self, symbol: str, start: date, end: date, interval: int = 5) -> pd.DataFrame:
        """Intraday candles from `start` to `end` (inclusive), fetched in <= 88-day chunks."""
        sid, seg, inst = self._instrument(symbol)
        frames, cur = [], pd.Timestamp(start)
        end = pd.Timestamp(end)
        while cur <= end:
            chunk_end = min(cur + timedelta(days=MAX_INTRADAY_DAYS), end)
            body = {"securityId": str(sid), "exchangeSegment": seg, "instrument": inst,
                    "interval": str(interval), "oi": False,
                    "fromDate": cur.strftime("%Y-%m-%d") + " 09:15:00",
                    "toDate": chunk_end.strftime("%Y-%m-%d") + " 15:30:00"}
            frames.append(candles_to_frame(self._post("/charts/intraday", body)))
            cur = chunk_end + timedelta(days=1)
        df = pd.concat(frames) if frames else pd.DataFrame()
        return _tidy(df)

    def daily(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        sid, seg, inst = self._instrument(symbol)
        body = {"securityId": str(sid), "exchangeSegment": seg, "instrument": inst, "expiryCode": 0,
                "oi": False, "fromDate": pd.Timestamp(start).strftime("%Y-%m-%d"),
                "toDate": (pd.Timestamp(end) + timedelta(days=1)).strftime("%Y-%m-%d")}  # toDate is exclusive
        df = candles_to_frame(self._post("/charts/historical", body))
        if not df.empty:
            df.index = df.index.normalize()
        return _tidy(df)

    def ltp(self, symbols: Iterable[str]) -> Dict[str, float]:
        """Last traded price for up to 1000 symbols in one call (1 call/second)."""
        by_seg: Dict[str, List[int]] = {}
        back = {}
        for s in symbols:
            sid, seg, _ = self._instrument(s)
            by_seg.setdefault(seg, []).append(int(sid))
            back[(seg, str(sid))] = s
        wait = 1.0 - (_time.time() - self._last_call)
        if wait > 0:
            _time.sleep(wait)
        resp = self._post("/marketfeed/ltp", by_seg)
        out = {}
        for seg, items in (resp.get("data") or {}).items():
            for sid, v in items.items():
                if (seg, str(sid)) in back:
                    out[back[(seg, str(sid))]] = float(v.get("last_price"))
        return out

    # ---------------- cached bulk loaders ----------------
    def load_intraday(self, symbols: Iterable[str], start: date, end: date, interval: int = 5,
                      refresh_today: bool = False) -> Dict[str, pd.DataFrame]:
        """Load many symbols, using a CSV cache under data/cache/dhan so each
        day is downloaded once. Only the missing dates are fetched."""
        out = {}
        start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
        syms = list(symbols)
        for i, s in enumerate(syms, 1):
            path = os.path.join(self.cache_dir, f"{s.replace('/', '_')}_{interval}m.csv")
            cached = pd.read_csv(path, index_col=0, parse_dates=True) if os.path.exists(path) else pd.DataFrame()
            have_from = cached.index.min().normalize() if not cached.empty else None
            have_to = cached.index.max().normalize() if not cached.empty else None
            parts = [cached]
            try:
                if have_from is None:
                    parts.append(self.intraday(s, start, end, interval))
                else:
                    if start < have_from:
                        parts.append(self.intraday(s, start, have_from - timedelta(days=1), interval))
                    fetch_from = have_to if refresh_today else have_to + timedelta(days=1)
                    if fetch_from <= end:
                        parts.append(self.intraday(s, fetch_from, end, interval))
            except DhanError as e:
                print(f"  {s}: {e}")
                if cached.empty:
                    continue
            df = _tidy(pd.concat([p for p in parts if not p.empty])) if any(not p.empty for p in parts) else pd.DataFrame()
            if df.empty:
                continue
            # don't cache today's partial session, or it would never be refreshed
            today = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None).normalize()
            df[df.index.normalize() < today].to_csv(path)
            out[s] = df[(df.index >= start) & (df.index < end + timedelta(days=1))]
            if self.verbose and (i % 10 == 0 or i == len(syms)):
                print(f"  intraday: {i}/{len(syms)} symbols")
        return out

    def load_daily(self, symbols: Iterable[str], start: date, end: date) -> Dict[str, pd.DataFrame]:
        out = {}
        for s in symbols:
            try:
                df = self.daily(s, start, end)
                if not df.empty:
                    out[s] = df
            except DhanError as e:
                print(f"  {s}: {e}")
        return out


# ---------------- parsing helpers (pure, unit-tested) ----------------
def candles_to_frame(resp: dict) -> pd.DataFrame:
    """Dhan returns parallel arrays: open, high, low, close, volume, timestamp (epoch seconds)."""
    if not resp or not resp.get("timestamp"):
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    idx = pd.to_datetime(pd.Series(resp["timestamp"], dtype="float64"), unit="s", utc=True)
    idx = idx.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    df = pd.DataFrame({k: resp[k] for k in ("open", "high", "low", "close", "volume")})
    df.index = pd.DatetimeIndex(idx.values, name="datetime").astype("datetime64[ns]")
    return df.astype(float)


def parse_scrip_master(df: pd.DataFrame) -> pd.DataFrame:
    """Pick NSE cash equities (series EQ) from either Dhan scrip-master layout."""
    cols = {c.upper(): c for c in df.columns}

    def col(*names):
        for n in names:
            if n in cols:
                return df[cols[n]].astype(str).str.strip()
        return None

    exch = col("SEM_EXM_EXCH_ID", "EXCH_ID")
    seg = col("SEM_SEGMENT", "SEGMENT")
    sid = col("SEM_SMST_SECURITY_ID", "SECURITY_ID")
    inst = col("SEM_INSTRUMENT_NAME", "INSTRUMENT")
    sym = col("SEM_TRADING_SYMBOL", "UNDERLYING_SYMBOL", "SYMBOL_NAME")
    series = col("SEM_SERIES", "SERIES")
    if exch is None or sid is None or sym is None:
        return pd.DataFrame(columns=["symbol", "security_id"])
    mask = (exch == "NSE")
    if seg is not None:
        mask &= seg.isin(["E", "NSE_EQ"])
    if inst is not None:
        mask &= inst.str.upper() == "EQUITY"
    if series is not None:
        mask &= series.str.upper() == "EQ"
    out = pd.DataFrame({"symbol": sym[mask].str.upper(), "security_id": sid[mask]})
    return out.drop_duplicates("symbol")


def _tidy(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if len(df) and (df.index.hour > 0).any():          # intraday: keep the regular session only
        t = df.index.time
        df = df[(t >= datetime.strptime("09:15", "%H:%M").time()) & (t < datetime.strptime("15:30", "%H:%M").time())]
    return df
