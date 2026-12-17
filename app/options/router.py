"""FastAPI endpoints for Options: underlyings list, expiries, chain, quotes, and candles."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, HTTPException, Query

from app.options.service import options_service, resolve_underlying

router = APIRouter(prefix="/options", tags=["Options"])


def _require_underlying(underlying: str) -> dict:
    item = resolve_underlying(underlying)
    if not item:
        raise HTTPException(status_code=404, detail=f"Unsupported option underlying: '{underlying}'.")
    return item


@router.get("/underlyings")
def get_option_underlyings():
    """Returns configured option underlyings with spot price, change, and market status."""
    return options_service.get_underlyings_summary()


@router.get("/{underlying}/expiries")
def get_underlying_expiries(underlying: str):
    """Returns sorted option expiry dates and contract lot_size from Upstox."""
    u = _require_underlying(underlying)
    bundle = options_service.get_contracts_and_expiries(
        underlying_key=u["instrument_key"],
        underlying_symbol=u["symbol"],
    )
    return {
        "ok": bundle.get("ok", False),
        "underlying": u["symbol"],
        "display_name": u["display_name"],
        "instrument_key": u["instrument_key"],
        "expiries": bundle.get("expiries", []),
        "lot_size": bundle.get("lot_size"),
        "market_open": bundle.get("market_open"),
        "market_status": bundle.get("market_status"),
        "reason": bundle.get("reason"),
        "detail": bundle.get("detail"),
        "last_updated": bundle.get("last_updated"),
    }


@router.get("/{underlying}/chain")
def get_underlying_option_chain(
    underlying: str,
    expiry: Optional[str] = Query(None, description="Expiry date YYYY-MM-DD"),
):
    """Returns option chain (Calls | Strike | Puts) for one expiry."""
    u = _require_underlying(underlying)
    res = options_service.get_chain(expiry_date=expiry, underlying_key=u["instrument_key"])
    return {**res, "display_name": u["display_name"]}


@router.get("/{underlying}/candles")
def get_underlying_option_candles(
    underlying: str,
    instrument_key: str = Query(..., description="Option contract instrument_key, e.g. NSE_FO|144261"),
    interval: str = Query("1", description="Candle interval in minutes"),
):
    """Returns premium 1m candles for an option contract (best-effort, empty list with reason if unavailable)."""
    u = _require_underlying(underlying)
    contract = options_service.get_contract(instrument_key)
    if contract and contract.get("underlying") and contract["underlying"].upper() != u["symbol"].upper():
        raise HTTPException(
            status_code=400,
            detail=f"Contract '{instrument_key}' belongs to {contract['underlying']}, not {u['symbol']}.",
        )
    return options_service.get_option_candles(instrument_key=instrument_key, interval=interval)


@router.get("/{underlying}/quotes")
def get_underlying_option_quotes(
    underlying: str,
    keys: str = Query("", description="Comma-separated NSE_FO instrument keys"),
):
    """Batch Market Quote LTP polling endpoint for user's open option positions."""
    _require_underlying(underlying)
    key_list = [k.strip() for k in keys.split(",") if k.strip()]
    return options_service.get_ltp_quotes(key_list)
