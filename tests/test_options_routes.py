"""Tests for underlying-agnostic Options API routes and screen state config."""
from unittest.mock import patch
from app.options.service import options_service, resolve_underlying, SUPPORTED_UNDERLYINGS


def test_supported_underlyings_and_resolution():
    assert len(SUPPORTED_UNDERLYINGS) >= 1
    rel = resolve_underlying("reliance")
    assert rel is not None
    assert rel["symbol"] == "RELIANCE"
    assert rel["display_name"] == "Reliance Industries Ltd"
    assert rel["instrument_key"] == "NSE_EQ|INE002A01018"
    assert resolve_underlying("NSE_EQ|INE002A01018")["symbol"] == "RELIANCE"
    assert resolve_underlying("UNKNOWN_STOCK") is None


def test_options_underlyings_and_generic_routes(client):
    with patch.object(options_service, "get_underlyings_summary", return_value={
        "ok": True,
        "underlyings": [{
            "symbol": "RELIANCE",
            "instrument_key": "NSE_EQ|INE002A01018",
            "display_name": "Reliance Industries Ltd",
            "spot_price": 1327.1,
            "change": -5.2,
            "change_pct": -0.39,
            "price_status": "last_close",
            "market_open": False,
            "market_status": "CLOSED",
        }],
        "market_open": False,
        "market_status": "CLOSED",
    }):
        r = client.get("/options/underlyings")
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert data["underlyings"][0]["display_name"] == "Reliance Industries Ltd"
        assert data["underlyings"][0]["symbol"] == "RELIANCE"

    # Unknown underlying returns 404
    r_404 = client.get("/options/unknown_sym/chain")
    assert r_404.status_code == 404

    # Generic /options/{underlying}/expiries and backward-compatible /options/reliance/expiries both work
    with patch.object(options_service, "get_contracts_and_expiries", return_value={
        "ok": True,
        "expiries": ["2026-12-29"],
        "lot_size": 500,
        "market_open": False,
        "market_status": "CLOSED",
    }):
        r_exp = client.get("/options/RELIANCE/expiries")
        assert r_exp.status_code == 200
        assert r_exp.json()["display_name"] == "Reliance Industries Ltd"
        assert r_exp.json()["expiries"] == ["2026-12-29"]

        r_rel = client.get("/options/reliance/expiries")
        assert r_rel.status_code == 200
        assert r_rel.json()["expiries"] == ["2026-12-29"]
