"""Upstox Options Data Service for Reliance (NSE_EQ|INE002A01018).

Strictly read-only REST polling against Upstox V2/V3 endpoints using Analytics Token:
- Contracts & expiries: GET /v2/option/contract (cached 6 hours)
- Option chain: GET /v2/option/chain (cached 5 seconds)
- Open option position LTP quotes: GET /v3/market-quote/ltp (cached 3 seconds)
- Option premium candles: GET /v3/historical-candle/intraday/{key}/minutes/1 (best effort)

No hardcoded lot sizes, no hardcoded expiry dates, no mock data.
Every external call has timeouts, exponential-backoff retries, and returns structured results.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
import os
import random
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

from app.config import settings
from app.live.parsing import IST, is_trading_window

logger = logging.getLogger(__name__)

RELIANCE_UNDERLYING_KEY = "NSE_EQ|INE002A01018"
RELIANCE_SYMBOL = "RELIANCE"

# Single config list of supported option underlyings (adding another stock later is a config change)
SUPPORTED_UNDERLYINGS: List[Dict[str, str]] = [
    {
        "symbol": "RELIANCE",
        "instrument_key": "NSE_EQ|INE002A01018",
        "display_name": "Reliance Industries Ltd",
    },
    {
        "symbol": "INFY",
        "instrument_key": "NSE_EQ|INE009A01021",
        "display_name": "Infosys Ltd",
    },
]


def resolve_underlying(underlying: Optional[str]) -> Optional[Dict[str, str]]:
    """Resolves a symbol or slug (e.g. 'reliance', 'RELIANCE', 'NSE_EQ|INE002A01018') to its config."""
    q = (underlying or "").strip().upper()
    if not q:
        return SUPPORTED_UNDERLYINGS[0] if SUPPORTED_UNDERLYINGS else None
    for item in SUPPORTED_UNDERLYINGS:
        if q in (item["symbol"].upper(), item["instrument_key"].upper()):
            return item
    return None

CONTRACTS_URL = "https://api.upstox.com/v2/option/contract"
CHAIN_URL = "https://api.upstox.com/v2/option/chain"
LTP_V3_URL = "https://api.upstox.com/v3/market-quote/ltp"
INTRADAY_CANDLE_V3_URL = "https://api.upstox.com/v3/historical-candle/intraday/{instrument_key}/minutes/1"
HIST_CANDLE_V3_URL = "https://api.upstox.com/v3/historical-candle/{instrument_key}/minutes/1/{to_date}/{from_date}"

CONTRACTS_TTL_SECONDS = 6 * 3600  # 6 hours
CHAIN_TTL_SECONDS = 5.0           # 5 seconds
QUOTES_TTL_SECONDS = 3.0          # 3 seconds
HTTP_TIMEOUT_SECONDS = 8.0
MAX_RETRIES = 2


def _clean_token(raw: Optional[str]) -> str:
    t = (raw or "").strip().strip("'\"").strip()
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    return t


def _get_upstox_token() -> str:
    raw = (
        getattr(settings, "UPSTOX_ANALYTICS_TOKEN", None)
        or getattr(settings, "UPSTOX_ACCESS_TOKEN", None)
        or os.getenv("UPSTOX_ANALYTICS_TOKEN")
        or os.getenv("UPSTOX_ACCESS_TOKEN")
    )
    return _clean_token(raw)


def _opt_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _opt_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def format_option_display_name(
    underlying: Optional[str],
    strike: Optional[float],
    instrument_type: Optional[str],
    expiry_str: Optional[str],
) -> str:
    """Builds a readable option display name strictly from real contract fields."""
    u = (underlying or RELIANCE_SYMBOL).strip().upper()
    s_part = ""
    if strike is not None:
        s_num = float(strike)
        s_part = f"{int(s_num)}" if s_num.is_integer() else f"{s_num:g}"
    t_part = (instrument_type or "").strip().upper()
    exp_part = ""
    if expiry_str:
        try:
            exp_dt = datetime.strptime(str(expiry_str)[:10], "%Y-%m-%d").date()
            exp_part = exp_dt.strftime("%d %b %y").upper()
        except Exception:
            exp_part = str(expiry_str)
    parts = [p for p in (u, s_part, t_part, exp_part) if p]
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Pure Defensive Parsers (also tested directly against saved real responses)
# ---------------------------------------------------------------------------

def parse_contracts_response(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Parses real Upstox /v2/option/contract JSON into normalized contracts & sorted expiries."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {"contracts_by_key": {}, "expiries": [], "lot_size": None}

    contracts_by_key: Dict[str, Dict[str, Any]] = {}
    expiries_set = set()
    lot_sizes = set()

    for item in rows:
        if not isinstance(item, dict):
            continue
        ikey = item.get("instrument_key")
        itype = (item.get("instrument_type") or "").strip().upper()
        if not ikey or itype not in ("CE", "PE"):
            continue
        expiry = item.get("expiry")
        strike = _opt_float(item.get("strike_price"))
        lot_size = _opt_int(item.get("lot_size"))
        underlying = (item.get("underlying_symbol") or RELIANCE_SYMBOL).strip().upper()
        display_name = item.get("trading_symbol") or format_option_display_name(
            underlying, strike, itype, expiry
        )

        if expiry:
            expiries_set.add(str(expiry)[:10])
        if lot_size and lot_size > 0:
            lot_sizes.add(lot_size)

        contracts_by_key[ikey] = {
            "instrument_key": ikey,
            "trading_symbol": item.get("trading_symbol"),
            "display_name": display_name,
            "instrument_type": itype,
            "underlying": underlying,
            "underlying_key": item.get("underlying_key") or RELIANCE_UNDERLYING_KEY,
            "strike": strike,
            "expiry": str(expiry)[:10] if expiry else None,
            "lot_size": lot_size,
            "minimum_lot": _opt_int(item.get("minimum_lot")),
            "tick_size": _opt_float(item.get("tick_size")),
            "freeze_quantity": _opt_float(item.get("freeze_quantity")),
            "weekly": item.get("weekly"),
            "exchange": item.get("exchange"),
            "segment": item.get("segment"),
        }

    expiries = sorted(expiries_set)
    primary_lot_size = min(lot_sizes) if lot_sizes else None
    return {
        "contracts_by_key": contracts_by_key,
        "expiries": expiries,
        "lot_size": primary_lot_size,
    }


def _parse_option_leg(
    leg_raw: Optional[Dict[str, Any]],
    side_type: str,
    strike: Optional[float],
    expiry: Optional[str],
    contracts_by_key: Optional[Dict[str, Dict[str, Any]]],
    spot_price: Optional[float],
) -> Optional[Dict[str, Any]]:
    if not isinstance(leg_raw, dict):
        return None
    ikey = leg_raw.get("instrument_key")
    if not ikey:
        return None

    mdata = leg_raw.get("market_data") if isinstance(leg_raw.get("market_data"), dict) else {}
    greeks = leg_raw.get("option_greeks") if isinstance(leg_raw.get("option_greeks"), dict) else {}
    cmeta = (contracts_by_key or {}).get(ikey, {})

    ltp = _opt_float(mdata.get("ltp"))
    close_price = _opt_float(mdata.get("close_price"))
    bid_price = _opt_float(mdata.get("bid_price"))
    ask_price = _opt_float(mdata.get("ask_price"))
    lot_size = cmeta.get("lot_size")
    underlying = cmeta.get("underlying") or RELIANCE_SYMBOL
    display_name = cmeta.get("display_name") or format_option_display_name(
        underlying, strike, side_type, expiry
    )

    itm = False
    if spot_price is not None and strike is not None:
        itm = (strike < spot_price) if side_type == "CE" else (strike > spot_price)

    return {
        "instrument_key": ikey,
        "instrument_type": side_type,
        "underlying": underlying,
        "strike": strike,
        "expiry": expiry,
        "lot_size": lot_size,
        "display_name": display_name,
        "ltp": ltp,
        "close_price": close_price,
        "bid_price": bid_price,
        "bid_qty": _opt_int(mdata.get("bid_qty")),
        "ask_price": ask_price,
        "ask_qty": _opt_int(mdata.get("ask_qty")),
        "volume": _opt_int(mdata.get("volume")),
        "oi": _opt_float(mdata.get("oi")),
        "prev_oi": _opt_float(mdata.get("prev_oi")),
        "delta": _opt_float(greeks.get("delta")),
        "theta": _opt_float(greeks.get("theta")),
        "gamma": _opt_float(greeks.get("gamma")),
        "vega": _opt_float(greeks.get("vega")),
        "iv": _opt_float(greeks.get("iv")),
        "pop": _opt_float(greeks.get("pop")),
        "itm": itm,
    }


def parse_chain_response(
    payload: Dict[str, Any],
    contracts_by_key: Optional[Dict[str, Dict[str, Any]]] = None,
    market_open: bool = True,
) -> Dict[str, Any]:
    """Parses real Upstox /v2/option/chain JSON defensively without inventing missing values."""
    raw_rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw_rows, list) or len(raw_rows) == 0:
        return {
            "expiry": None,
            "spot_price": None,
            "pcr": None,
            "atm_strike": None,
            "lot_size": None,
            "price_status": "unavailable",
            "rows": [],
        }

    spot_price: Optional[float] = None
    pcr: Optional[float] = None
    expiry: Optional[str] = None
    lot_size: Optional[int] = None

    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        if expiry is None and r.get("expiry"):
            expiry = str(r["expiry"])[:10]
        if spot_price is None and r.get("underlying_spot_price") is not None:
            spot_price = _opt_float(r.get("underlying_spot_price"))
        if pcr is None and r.get("pcr") is not None:
            pcr = _opt_float(r.get("pcr"))

    # Find ATM strike (closest strike to underlying_spot_price)
    strikes = [
        _opt_float(r.get("strike_price"))
        for r in raw_rows
        if isinstance(r, dict) and r.get("strike_price") is not None
    ]
    strikes = [s for s in strikes if s is not None]
    atm_strike: Optional[float] = None
    if spot_price is not None and strikes:
        atm_strike = min(strikes, key=lambda s: abs(s - spot_price))

    parsed_rows: List[Dict[str, Any]] = []
    has_any_ltp = False

    for r in sorted(raw_rows, key=lambda x: _opt_float(x.get("strike_price")) or 0.0):
        if not isinstance(r, dict):
            continue
        strike = _opt_float(r.get("strike_price"))
        if strike is None:
            continue
        row_exp = str(r.get("expiry") or expiry or "")[:10] or None
        call_leg = _parse_option_leg(
            r.get("call_options"), "CE", strike, row_exp, contracts_by_key, spot_price
        )
        put_leg = _parse_option_leg(
            r.get("put_options"), "PE", strike, row_exp, contracts_by_key, spot_price
        )
        for leg in (call_leg, put_leg):
            if leg:
                if leg.get("lot_size") and lot_size is None:
                    lot_size = leg["lot_size"]
                if leg.get("ltp") is not None or leg.get("close_price") is not None:
                    has_any_ltp = True

        parsed_rows.append({
            "strike_price": strike,
            "expiry": row_exp,
            "is_atm": (atm_strike is not None and strike == atm_strike),
            "call": call_leg,
            "put": put_leg,
        })

    if not has_any_ltp:
        price_status = "unavailable"
    elif market_open:
        price_status = "live"
    else:
        price_status = "last_close"

    return {
        "expiry": expiry,
        "spot_price": spot_price,
        "pcr": pcr,
        "atm_strike": atm_strike,
        "lot_size": lot_size,
        "price_status": price_status,
        "rows": parsed_rows,
    }


def parse_ltp_quotes_response(
    payload: Dict[str, Any],
    requested_keys: List[str],
    market_open: bool = True,
) -> Dict[str, Dict[str, Any]]:
    """Parses real Upstox /v3/market-quote/ltp response matching by instrument_token."""
    raw_data = payload.get("data") if isinstance(payload, dict) else None
    by_token: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_data, dict):
        for entry in raw_data.values():
            if isinstance(entry, dict) and entry.get("instrument_token"):
                by_token[entry["instrument_token"]] = entry

    out: Dict[str, Dict[str, Any]] = {}
    for ikey in requested_keys:
        entry = by_token.get(ikey)
        if not entry:
            out[ikey] = {"ltp": None, "close_price": None, "price_status": "unavailable"}
            continue
        last_price = _opt_float(entry.get("last_price"))
        cp = _opt_float(entry.get("cp"))
        if market_open:
            if last_price is not None and last_price > 0:
                out[ikey] = {
                    "ltp": last_price,
                    "close_price": cp,
                    "volume": _opt_int(entry.get("volume")),
                    "price_status": "live",
                }
            else:
                out[ikey] = {"ltp": None, "close_price": cp, "price_status": "unavailable"}
        else:
            effective = last_price if (last_price is not None and last_price > 0) else cp
            if effective is not None and effective > 0:
                out[ikey] = {
                    "ltp": effective,
                    "close_price": cp,
                    "volume": _opt_int(entry.get("volume")),
                    "price_status": "last_close",
                }
            else:
                out[ikey] = {"ltp": None, "close_price": None, "price_status": "unavailable"}
    return out


def parse_candles_response(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parses Upstox v3 historical/intraday candle array into chronological OHLCV dicts."""
    raw = ((payload.get("data") or {}).get("candles")) if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for row in raw:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        ts = str(row[0])
        o = _opt_float(row[1])
        h = _opt_float(row[2])
        l = _opt_float(row[3])
        c = _opt_float(row[4])
        v = _opt_int(row[5]) if len(row) > 5 else 0
        oi = _opt_float(row[6]) if len(row) > 6 else None
        if None in (o, h, l, c):
            continue
        out.append({
            "time": ts,
            "timestamp": ts.replace("T", " ").slice(0, 19) if hasattr(ts, "slice") else ts.replace("T", " ")[:19],
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v or 0,
            "oi": oi,
        })
    out.sort(key=lambda item: item["time"])
    return out


# ---------------------------------------------------------------------------
# Service with Thread-Safe TTL Caches, Timeouts, and Retries
# ---------------------------------------------------------------------------

class RelianceOptionsService:
    """Read-only Upstox Reliance Options data service with TTL caching."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._contracts_cache: Dict[str, Dict[str, Any]] = {}
        self._contracts_fetched_at: Dict[str, float] = {}
        self._chain_cache: Dict[tuple, Dict[str, Any]] = {}
        self._chain_fetched_at: Dict[tuple, float] = {}
        self._quotes_cache: Dict[str, Dict[str, Any]] = {}
        self._quotes_fetched_at: Dict[str, float] = {}

    def clear_cache(self) -> None:
        with self._lock:
            self._contracts_cache.clear()
            self._contracts_fetched_at.clear()
            self._chain_cache.clear()
            self._chain_fetched_at.clear()
            self._quotes_cache.clear()
            self._quotes_fetched_at.clear()

    def seed_contracts_for_test(
        self,
        contracts_by_key: Dict[str, Dict[str, Any]],
        underlying_key: str = RELIANCE_UNDERLYING_KEY,
        underlying_symbol: str = RELIANCE_SYMBOL,
    ) -> None:
        """Populates contract cache directly (for isolated tests without network)."""
        expiries = sorted({c["expiry"] for c in contracts_by_key.values() if c.get("expiry")})
        lots = [c["lot_size"] for c in contracts_by_key.values() if c.get("lot_size")]
        u_meta = resolve_underlying(underlying_key) or resolve_underlying(underlying_symbol) or {}
        with self._lock:
            self._contracts_cache[underlying_key] = {
                "ok": True,
                "underlying": u_meta.get("symbol", underlying_symbol),
                "display_name": u_meta.get("display_name", underlying_symbol),
                "instrument_key": underlying_key,
                "contracts_by_key": dict(contracts_by_key),
                "expiries": expiries,
                "lot_size": min(lots) if lots else None,
                "last_updated": datetime.now(IST).isoformat(),
            }
            self._contracts_fetched_at[underlying_key] = time.monotonic()

    @staticmethod
    def market_status_info() -> Dict[str, Any]:
        """Reads live module's market status when available, falling back to IST trading window."""
        now_ist = datetime.now(IST)
        market_open = is_trading_window(now_ist)
        label = "NORMAL_OPEN" if market_open else "CLOSED"
        try:
            from app.live.router import get_service
            svc = get_service()
            if svc is not None:
                market_open = bool(svc.market_is_open(now_ist))
                label = svc._market_label()
        except Exception:
            pass
        return {"market_open": market_open, "market_status": label, "now_ist": now_ist}

    def _upstox_get(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        token = _get_upstox_token()
        if not token:
            return {
                "ok": False,
                "reason": "missing_upstox_token",
                "detail": "Upstox Analytics Token is not configured in .env.",
            }
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        last_err: Optional[str] = None
        last_reason = "upstox_request_failed"

        for attempt in range(MAX_RETRIES + 1):
            try:
                with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as client:
                    resp = client.get(url, params=params, headers=headers)
                if resp.status_code == 200:
                    return {"ok": True, "payload": resp.json()}
                if resp.status_code in (401, 403):
                    return {
                        "ok": False,
                        "reason": "upstox_auth_error",
                        "detail": f"Upstox rejected the Analytics Token (HTTP {resp.status_code}). Refresh the token in .env.",
                    }
                if resp.status_code == 429:
                    last_reason = "upstox_rate_limited"
                    last_err = "Upstox rate limit reached (HTTP 429)."
                elif resp.status_code >= 500:
                    last_reason = "upstox_server_error"
                    last_err = f"Upstox server error (HTTP {resp.status_code})."
                else:
                    msg = resp.text[:200]
                    return {
                        "ok": False,
                        "reason": f"upstox_http_{resp.status_code}",
                        "detail": f"Upstox returned HTTP {resp.status_code}: {msg}",
                    }
            except httpx.TimeoutException:
                last_reason = "upstox_timeout"
                last_err = f"Upstox request timed out after {HTTP_TIMEOUT_SECONDS:.0f}s."
            except httpx.HTTPError as exc:
                last_reason = "upstox_network_error"
                last_err = f"Network error calling Upstox: {type(exc).__name__}"
            except Exception as exc:
                last_reason = "upstox_parse_error"
                last_err = f"Unexpected error calling Upstox: {type(exc).__name__}"

            if attempt < MAX_RETRIES:
                backoff = (0.4 * (2 ** attempt)) + random.uniform(0.05, 0.2)
                time.sleep(backoff)

        return {"ok": False, "reason": last_reason, "detail": last_err or "Upstox request failed."}

    def get_contracts_and_expiries(
        self,
        force_refresh: bool = False,
        underlying_key: str = RELIANCE_UNDERLYING_KEY,
        underlying_symbol: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Returns cached (6h) option contracts and sorted expiries for a configured underlying."""
        u_meta = resolve_underlying(underlying_key) or resolve_underlying(underlying_symbol) or SUPPORTED_UNDERLYINGS[0]
        ukey = u_meta["instrument_key"]
        usym = u_meta["symbol"]
        udisplay = u_meta["display_name"]

        now_mono = time.monotonic()
        with self._lock:
            cached = self._contracts_cache.get(ukey)
            fetched_at = self._contracts_fetched_at.get(ukey, 0.0)
            if not force_refresh and cached is not None and (now_mono - fetched_at) < CONTRACTS_TTL_SECONDS:
                return cached

        res = self._upstox_get(CONTRACTS_URL, params={"instrument_key": ukey})
        mkt = self.market_status_info()
        if not res["ok"]:
            with self._lock:
                if ukey in self._contracts_cache:
                    return {**self._contracts_cache[ukey], "stale_cache_warning": res.get("detail")}
            return {
                "ok": False,
                "underlying": usym,
                "display_name": udisplay,
                "instrument_key": ukey,
                "contracts_by_key": {},
                "expiries": [],
                "lot_size": None,
                "market_open": mkt["market_open"],
                "market_status": mkt["market_status"],
                "reason": res["reason"],
                "detail": res["detail"],
                "last_updated": datetime.now(IST).isoformat(),
            }

        parsed = parse_contracts_response(res["payload"])
        bundle = {
            "ok": True,
            "underlying": usym,
            "display_name": udisplay,
            "instrument_key": ukey,
            "contracts_by_key": parsed["contracts_by_key"],
            "expiries": parsed["expiries"],
            "lot_size": parsed["lot_size"],
            "market_open": mkt["market_open"],
            "market_status": mkt["market_status"],
            "reason": None if parsed["expiries"] else "no_contracts_found",
            "detail": None if parsed["expiries"] else f"No {udisplay} ({usym}) option contracts returned by Upstox.",
            "last_updated": datetime.now(IST).isoformat(),
        }
        with self._lock:
            self._contracts_cache[ukey] = bundle
            self._contracts_fetched_at[ukey] = time.monotonic()
        return bundle

    def get_underlyings_summary(self) -> Dict[str, Any]:
        """Returns configured underlyings with live/last-close spot, change, and market status."""
        mkt = self.market_status_info()
        items: List[Dict[str, Any]] = []
        for u in SUPPORTED_UNDERLYINGS:
            sym = u["symbol"]
            ikey = u["instrument_key"]
            spot_price: Optional[float] = None
            change: Optional[float] = None
            change_pct: Optional[float] = None
            price_status = "unavailable"

            try:
                from app.live.router import get_service
                svc = get_service()
                if svc is not None:
                    q = svc.get_price(sym)
                    if q and q.get("ltp") is not None:
                        spot_price = round(float(q["ltp"]), 2)
                        change = round(float(q["change"]), 2) if q.get("change") is not None else None
                        change_pct = round(float(q["change_pct"]), 2) if q.get("change_pct") is not None else None
                        price_status = "live" if mkt["market_open"] else "last_close"
            except Exception:
                pass

            if spot_price is None:
                try:
                    ltp_res = self._upstox_get(LTP_V3_URL, params={"instrument_key": ikey})
                    if ltp_res["ok"]:
                        parsed = parse_ltp_quotes_response(ltp_res["payload"], [ikey], market_open=mkt["market_open"])
                        q = parsed.get(ikey, {})
                        if q.get("ltp") is not None:
                            spot_price = round(float(q["ltp"]), 2)
                            cp = q.get("close_price")
                            if cp is not None and float(cp) > 0:
                                change = round(spot_price - float(cp), 2)
                                change_pct = round((change / float(cp)) * 100.0, 2)
                            price_status = q.get("price_status") or ("live" if mkt["market_open"] else "last_close")
                except Exception:
                    pass

            items.append({
                "symbol": sym,
                "instrument_key": ikey,
                "display_name": u["display_name"],
                "spot_price": spot_price,
                "change": change,
                "change_pct": change_pct,
                "price_status": price_status,
                "market_open": mkt["market_open"],
                "market_status": mkt["market_status"],
            })

        return {
            "ok": True,
            "underlyings": items,
            "market_open": mkt["market_open"],
            "market_status": mkt["market_status"],
            "last_updated": datetime.now(IST).isoformat(),
        }

    def get_contract(self, instrument_key: str, underlying_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Looks up contract metadata by instrument_key across configured underlyings (or a specific one)."""
        ikey = (instrument_key or "").strip()
        if not ikey:
            return None
        if underlying_key:
            bundle = self.get_contracts_and_expiries(underlying_key=underlying_key)
            return (bundle.get("contracts_by_key") or {}).get(ikey)
        for u in SUPPORTED_UNDERLYINGS:
            bundle = self.get_contracts_and_expiries(underlying_key=u["instrument_key"])
            found = (bundle.get("contracts_by_key") or {}).get(ikey)
            if found:
                return found
        return None

    def get_chain(
        self,
        expiry_date: Optional[str] = None,
        force_refresh: bool = False,
        underlying_key: str = RELIANCE_UNDERLYING_KEY,
    ) -> Dict[str, Any]:
        """Returns cached (5s) option chain for one expiry date and underlying."""
        u_meta = resolve_underlying(underlying_key) or SUPPORTED_UNDERLYINGS[0]
        ukey = u_meta["instrument_key"]
        usym = u_meta["symbol"]
        udisplay = u_meta["display_name"]

        contracts_bundle = self.get_contracts_and_expiries(underlying_key=ukey)
        mkt = self.market_status_info()
        expiries = contracts_bundle.get("expiries") or []

        chosen_expiry = (expiry_date or "").strip()[:10] if expiry_date else None
        if not chosen_expiry:
            if not expiries:
                return {
                    "ok": False,
                    "underlying": usym,
                    "display_name": udisplay,
                    "underlying_key": ukey,
                    "expiry": None,
                    "expiries": [],
                    "spot_price": None,
                    "pcr": None,
                    "atm_strike": None,
                    "lot_size": contracts_bundle.get("lot_size"),
                    "price_status": "unavailable",
                    "market_open": mkt["market_open"],
                    "market_status": mkt["market_status"],
                    "rows": [],
                    "reason": contracts_bundle.get("reason") or "no_expiries_available",
                    "detail": contracts_bundle.get("detail") or f"No {udisplay} ({usym}) option expiries available.",
                    "last_updated": datetime.now(IST).isoformat(),
                }
            chosen_expiry = expiries[0]

        cache_key = (ukey, chosen_expiry)
        now_mono = time.monotonic()
        with self._lock:
            cached = self._chain_cache.get(cache_key)
            fetched_at = self._chain_fetched_at.get(cache_key, 0.0)
            if not force_refresh and cached is not None and (now_mono - fetched_at) < CHAIN_TTL_SECONDS:
                return cached

        res = self._upstox_get(
            CHAIN_URL,
            params={"instrument_key": ukey, "expiry_date": chosen_expiry},
        )
        if not res["ok"]:
            with self._lock:
                if cache_key in self._chain_cache:
                    return {**self._chain_cache[cache_key], "stale_cache_warning": res.get("detail")}
            return {
                "ok": False,
                "underlying": usym,
                "display_name": udisplay,
                "underlying_key": ukey,
                "expiry": chosen_expiry,
                "expiries": expiries,
                "spot_price": None,
                "pcr": None,
                "atm_strike": None,
                "lot_size": contracts_bundle.get("lot_size"),
                "price_status": "unavailable",
                "market_open": mkt["market_open"],
                "market_status": mkt["market_status"],
                "rows": [],
                "reason": res["reason"],
                "detail": res["detail"],
                "last_updated": datetime.now(IST).isoformat(),
            }

        parsed = parse_chain_response(
            res["payload"],
            contracts_by_key=contracts_bundle.get("contracts_by_key"),
            market_open=mkt["market_open"],
        )
        chain_bundle = {
            "ok": True,
            "underlying": usym,
            "display_name": udisplay,
            "underlying_key": ukey,
            "expiry": parsed["expiry"] or chosen_expiry,
            "expiries": expiries,
            "spot_price": parsed["spot_price"],
            "pcr": parsed["pcr"],
            "atm_strike": parsed["atm_strike"],
            "lot_size": parsed["lot_size"] or contracts_bundle.get("lot_size"),
            "price_status": parsed["price_status"],
            "market_open": mkt["market_open"],
            "market_status": mkt["market_status"],
            "rows": parsed["rows"],
            "reason": None if parsed["rows"] else "empty_option_chain",
            "detail": None if parsed["rows"] else f"No option chain rows returned for {usym} {chosen_expiry}.",
            "last_updated": datetime.now(IST).isoformat(),
        }
        with self._lock:
            self._chain_cache[cache_key] = chain_bundle
            self._chain_fetched_at[cache_key] = time.monotonic()
        return chain_bundle

    def get_leg_quote_from_chain_or_ltp(
        self,
        instrument_key: str,
        expiry_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetches fresh bid/ask/ltp/price_status for an option contract (chain first for bid/ask, then LTP)."""
        contract = self.get_contract(instrument_key)
        exp = expiry_hint or (contract or {}).get("expiry")
        ukey = (contract or {}).get("underlying_key") or RELIANCE_UNDERLYING_KEY
        mkt = self.market_status_info()

        if exp:
            chain = self.get_chain(exp, underlying_key=ukey)
            if chain.get("ok"):
                for row in chain.get("rows") or []:
                    for side in ("call", "put"):
                        leg = row.get(side)
                        if leg and leg.get("instrument_key") == instrument_key:
                            return {
                                "ok": True,
                                "instrument_key": instrument_key,
                                "ltp": leg.get("ltp"),
                                "close_price": leg.get("close_price"),
                                "bid_price": leg.get("bid_price"),
                                "ask_price": leg.get("ask_price"),
                                "price_status": chain.get("price_status", "unavailable"),
                                "market_open": chain.get("market_open", mkt["market_open"]),
                                "spot_price": chain.get("spot_price"),
                            }

        quotes = self.get_ltp_quotes([instrument_key])
        q = quotes.get("quotes", {}).get(instrument_key, {})
        return {
            "ok": q.get("ltp") is not None,
            "instrument_key": instrument_key,
            "ltp": q.get("ltp"),
            "close_price": q.get("close_price"),
            "bid_price": None,
            "ask_price": None,
            "price_status": q.get("price_status", "unavailable"),
            "market_open": mkt["market_open"],
            "reason": quotes.get("reason"),
            "detail": quotes.get("detail"),
        }

    def get_ltp_quotes(self, instrument_keys: List[str], force_refresh: bool = False) -> Dict[str, Any]:
        """Batch fetches Market Quote LTP for NSE_FO option keys (cached 3 seconds)."""
        keys = [k.strip() for k in instrument_keys if k and k.strip()]
        mkt = self.market_status_info()
        if not keys:
            return {"ok": True, "quotes": {}, "market_open": mkt["market_open"], "market_status": mkt["market_status"]}

        now_mono = time.monotonic()
        fresh_quotes: Dict[str, Dict[str, Any]] = {}
        missing_keys: List[str] = []

        with self._lock:
            for k in keys:
                cached = self._quotes_cache.get(k)
                ts = self._quotes_fetched_at.get(k, 0.0)
                if not force_refresh and cached is not None and (now_mono - ts) < QUOTES_TTL_SECONDS:
                    fresh_quotes[k] = cached
                else:
                    missing_keys.append(k)

        if not missing_keys:
            return {
                "ok": True,
                "quotes": fresh_quotes,
                "market_open": mkt["market_open"],
                "market_status": mkt["market_status"],
                "last_updated": datetime.now(IST).isoformat(),
            }

        res = self._upstox_get(LTP_V3_URL, params={"instrument_key": ",".join(missing_keys)})
        if not res["ok"]:
            for k in missing_keys:
                fresh_quotes[k] = {"ltp": None, "close_price": None, "price_status": "unavailable"}
            return {
                "ok": False,
                "quotes": fresh_quotes,
                "market_open": mkt["market_open"],
                "market_status": mkt["market_status"],
                "reason": res["reason"],
                "detail": res["detail"],
                "last_updated": datetime.now(IST).isoformat(),
            }

        parsed = parse_ltp_quotes_response(res["payload"], missing_keys, market_open=mkt["market_open"])
        with self._lock:
            t_now = time.monotonic()
            for k, q in parsed.items():
                self._quotes_cache[k] = q
                self._quotes_fetched_at[k] = t_now
                fresh_quotes[k] = q

        return {
            "ok": True,
            "quotes": fresh_quotes,
            "market_open": mkt["market_open"],
            "market_status": mkt["market_status"],
            "last_updated": datetime.now(IST).isoformat(),
        }

    def get_option_candles(self, instrument_key: str, interval: str = "1") -> Dict[str, Any]:
        """Fetches best-effort 1m intraday (then recent historical) candles for an option contract."""
        ikey = (instrument_key or "").strip()
        if not ikey:
            return {"ok": False, "instrument_key": ikey, "candles": [], "reason": "missing_instrument_key", "detail": "instrument_key is required."}

        encoded = quote(ikey, safe="")
        res = self._upstox_get(INTRADAY_CANDLE_V3_URL.format(instrument_key=encoded))
        if res["ok"]:
            candles = parse_candles_response(res["payload"])
            if candles:
                return {
                    "ok": True,
                    "instrument_key": ikey,
                    "interval": interval,
                    "candles": candles,
                    "reason": None,
                    "detail": None,
                }

        # Fallback: recent multi-day historical 1m candles (useful outside market hours)
        today_ist = datetime.now(IST).date()
        from_dt = (today_ist - timedelta(days=5)).isoformat()
        to_dt = today_ist.isoformat()
        hist_res = self._upstox_get(
            HIST_CANDLE_V3_URL.format(instrument_key=encoded, to_date=to_dt, from_date=from_dt)
        )
        if hist_res["ok"]:
            hist_candles = parse_candles_response(hist_res["payload"])
            if hist_candles:
                return {
                    "ok": True,
                    "instrument_key": ikey,
                    "interval": interval,
                    "candles": hist_candles[-300:],
                    "reason": None,
                    "detail": None,
                }

        reason = (res.get("reason") if not res["ok"] else None) or "no_candles_available"
        detail = (res.get("detail") if not res["ok"] else None) or "No premium candles available yet for this contract."
        return {
            "ok": False if not res["ok"] else True,
            "instrument_key": ikey,
            "interval": interval,
            "candles": [],
            "reason": reason,
            "detail": detail,
        }

    def get_underlying_spot_for_expiry(
        self,
        underlying_symbol: str,
        underlying_key: str,
        expiry_date: date,
        db: Optional[Any] = None,
    ) -> Optional[float]:
        """Finds an underlying's reliable last spot price for settlement (live feed -> chain -> LTP -> DB PriceBar)."""
        usym = (underlying_symbol or RELIANCE_SYMBOL).strip().upper()
        ukey = underlying_key or RELIANCE_UNDERLYING_KEY

        # 1. Live feed cache if available
        try:
            from app.live.router import get_service
            svc = get_service()
            if svc is not None:
                q = svc.get_price(usym)
                if q and q.get("ltp") is not None and float(q["ltp"]) > 0:
                    return float(q["ltp"])
        except Exception:
            pass

        # 2. Option chain underlying_spot_price if expiry still queried
        try:
            chain = self.get_chain(expiry_date.isoformat(), underlying_key=ukey)
            if chain.get("ok") and chain.get("spot_price") and float(chain["spot_price"]) > 0:
                return float(chain["spot_price"])
        except Exception:
            pass

        # 3. Direct Upstox LTP quote for the underlying equity
        try:
            ltp_res = self._upstox_get(LTP_V3_URL, params={"instrument_key": ukey})
            if ltp_res["ok"]:
                parsed = parse_ltp_quotes_response(ltp_res["payload"], [ukey], market_open=False)
                q = parsed.get(ukey, {})
                if q.get("ltp") and float(q["ltp"]) > 0:
                    return float(q["ltp"])
        except Exception:
            pass

        # 4. DB PriceBar fallback on or before expiry 15:30 IST
        if db is not None:
            try:
                from sqlalchemy import select
                from app.models.price_bar import PriceBar
                cutoff = datetime.combine(expiry_date, datetime.max.time())
                stmt = (
                    select(PriceBar)
                    .where(PriceBar.symbol == usym, PriceBar.timestamp <= cutoff)
                    .order_by(PriceBar.timestamp.desc())
                    .limit(1)
                )
                bar = db.execute(stmt).scalar_one_or_none()
                if bar is not None and bar.close is not None and float(bar.close) > 0:
                    return float(bar.close)
            except Exception:
                pass

        return None

    def get_reliance_spot_for_expiry(self, expiry_date: date, db: Optional[Any] = None) -> Optional[float]:
        """Backward-compatible wrapper for Reliance spot lookup."""
        return self.get_underlying_spot_for_expiry(RELIANCE_SYMBOL, RELIANCE_UNDERLYING_KEY, expiry_date, db=db)


options_service = RelianceOptionsService()
