"""Tests for Infosys Ltd (INFY, NSE_EQ|INE009A01021) options: parsers, math, cross-underlying guards, and persistence."""
from datetime import datetime, date, timedelta
from unittest.mock import patch

from app.models.user import User, UserProfile
from app.models.paper import Account, INITIAL_PAPER_CASH
from app.clock.market_clock import MarketClock, ClockMode
from app.broker.paper_broker import PaperBroker
from app.broker.pnl import update_replay_session
from app.options.service import (
    options_service,
    parse_contracts_response,
    parse_chain_response,
    resolve_underlying,
)
from app.options.settlement import settle_expired_options
from app.api.main import paper_broker


REAL_INFY_CONTRACTS_SAMPLE = {
    "status": "success",
    "data": [
        {
            "name": "INFOSYS LIMITED",
            "segment": "NSE_FO",
            "exchange": "NSE",
            "expiry": "2026-12-29",
            "weekly": False,
            "instrument_key": "NSE_FO|44040",
            "exchange_token": "44040",
            "trading_symbol": "INFY 1100 CE 29 DEC 26",
            "tick_size": 5.0,
            "lot_size": 400,
            "instrument_type": "CE",
            "freeze_quantity": 20000.0,
            "underlying_key": "NSE_EQ|INE009A01021",
            "underlying_type": "EQUITY",
            "underlying_symbol": "INFY",
            "strike_price": 1100.0,
            "minimum_lot": 400,
        },
        {
            "name": "INFOSYS LIMITED",
            "segment": "NSE_FO",
            "exchange": "NSE",
            "expiry": "2026-12-29",
            "weekly": False,
            "instrument_key": "NSE_FO|44041",
            "exchange_token": "44041",
            "trading_symbol": "INFY 1100 PE 29 DEC 26",
            "tick_size": 5.0,
            "lot_size": 400,
            "instrument_type": "PE",
            "freeze_quantity": 20000.0,
            "underlying_key": "NSE_EQ|INE009A01021",
            "underlying_type": "EQUITY",
            "underlying_symbol": "INFY",
            "strike_price": 1100.0,
            "minimum_lot": 400,
        },
    ],
}

REAL_INFY_CHAIN_SAMPLE = {
    "status": "success",
    "data": [
        {
            "expiry": "2026-12-29",
            "pcr": 0.2173,
            "strike_price": 1100.0,
            "underlying_key": "NSE_EQ|INE009A01021",
            "underlying_spot_price": 1095.2,
            "call_options": {
                "instrument_key": "NSE_FO|44040",
                "market_data": {"ltp": 20.0, "bid_price": 19.8, "ask_price": 20.0, "oi": 500000.0, "volume": 120000},
                "option_greeks": {"delta": 0.48, "iv": 22.1},
            },
            "put_options": {
                "instrument_key": "NSE_FO|44041",
                "market_data": {"ltp": 18.0, "bid_price": 17.8, "ask_price": 18.0, "oi": 300000.0, "volume": 90000},
                "option_greeks": {"delta": -0.52, "iv": 23.0},
            },
        }
    ],
}


def _seed_infy_and_reliance(expiry_str: str, lot_size: int = 500):
    options_service.clear_cache()
    options_service.seed_contracts_for_test(
        {
            "NSE_FO|8001100CE": {
                "instrument_key": "NSE_FO|8001100CE",
                "display_name": f"INFY 1100 CE {expiry_str}",
                "instrument_type": "CE",
                "underlying": "INFY",
                "underlying_key": "NSE_EQ|INE009A01021",
                "strike": 1100.0,
                "expiry": expiry_str,
                "lot_size": lot_size,
            },
            "NSE_FO|8001100PE": {
                "instrument_key": "NSE_FO|8001100PE",
                "display_name": f"INFY 1100 PE {expiry_str}",
                "instrument_type": "PE",
                "underlying": "INFY",
                "underlying_key": "NSE_EQ|INE009A01021",
                "strike": 1100.0,
                "expiry": expiry_str,
                "lot_size": lot_size,
            },
        },
        underlying_key="NSE_EQ|INE009A01021",
        underlying_symbol="INFY",
    )
    options_service.seed_contracts_for_test(
        {
            "NSE_FO|9001340CE": {
                "instrument_key": "NSE_FO|9001340CE",
                "display_name": f"RELIANCE 1340 CE {expiry_str}",
                "instrument_type": "CE",
                "underlying": "RELIANCE",
                "underlying_key": "NSE_EQ|INE002A01018",
                "strike": 1340.0,
                "expiry": expiry_str,
                "lot_size": lot_size,
            },
        },
        underlying_key="NSE_EQ|INE002A01018",
        underlying_symbol="RELIANCE",
    )


def test_infy_real_payload_parsers_and_config():
    infy_cfg = resolve_underlying("INFY")
    assert infy_cfg is not None
    assert infy_cfg["display_name"] == "Infosys Ltd"
    assert infy_cfg["instrument_key"] == "NSE_EQ|INE009A01021"

    parsed_c = parse_contracts_response(REAL_INFY_CONTRACTS_SAMPLE)
    assert parsed_c["lot_size"] == 400
    assert parsed_c["expiries"] == ["2026-12-29"]
    assert "NSE_FO|44041" in parsed_c["contracts_by_key"]

    parsed_chain = parse_chain_response(REAL_INFY_CHAIN_SAMPLE, contracts_by_key=parsed_c["contracts_by_key"], market_open=True)
    assert parsed_chain["spot_price"] == 1095.2
    assert parsed_chain["pcr"] == 0.2173
    assert parsed_chain["rows"][0]["call"]["display_name"] == "INFY 1100 CE 29 DEC 26"


def test_infy_options_math_and_settlement(db_session):
    """lot_size=500: call @20 -> cost 10,000; prem 30 -> running +5,000;
    40 above strike -> +10,000; 0 value -> -10,000; put @18 with 40 below strike -> +11,000.
    """
    LOT_SIZE = 500
    future_exp = (date.today() + timedelta(days=10)).isoformat()
    _seed_infy_and_reliance(future_exp, lot_size=LOT_SIZE)

    clock = MarketClock(mode=ClockMode.LIVE)
    broker = PaperBroker(clock=clock)

    def _new_user(tag):
        uname = f"infy_{tag}_{int(datetime.now().timestamp()*1000000)}"
        u = User(username=uname, email=f"{uname}@tz.local")
        p = UserProfile(user=u)
        a = Account(user=u, cash_balance=INITIAL_PAPER_CASH, initial_cash=INITIAL_PAPER_CASH)
        db_session.add_all([u, p, a])
        db_session.commit()
        db_session.refresh(u)
        db_session.refresh(a)
        return u, a

    u1, a1 = _new_user("ce_win")
    with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
        "ok": True, "ltp": 20.0, "ask_price": 20.0, "bid_price": 19.5, "price_status": "live", "market_open": True
    }), patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|8001100CE": {"ltp": 20.0, "price_status": "live"}}
    }):
        o1 = broker.place_order(user_id=u1.id, instrument_key="NSE_FO|8001100CE", side="BUY", order_type="MARKET", lots=1, product_type="CNC", db=db_session)
        assert o1.status == "FILLED"
        db_session.refresh(a1)
        assert a1.cash_balance == INITIAL_PAPER_CASH - 10_000.0 - 20.0

    with patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|8001100CE": {"ltp": 30.0, "price_status": "live"}}
    }):
        pos = broker.get_positions(u1.id, open_only=True, db=db_session)
        assert pos[0]["running_pnl"] == 5000.0

    past_dt = datetime.combine(date.today() + timedelta(days=10), datetime.max.time().replace(hour=16, minute=0))
    # 40 above strike (1140) -> +10,000
    res_win = settle_expired_options(db=db_session, now_ist=past_dt, spot_price_override=1140.0)
    assert any(r["realized_pnl"] == 10_000.0 for r in res_win if r["instrument_key"] == "NSE_FO|8001100CE")

    # 0 value (1080) -> -10,000
    u2, _ = _new_user("ce_loss")
    with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
        "ok": True, "ltp": 20.0, "ask_price": 20.0, "bid_price": 19.5, "price_status": "live", "market_open": True
    }), patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|8001100CE": {"ltp": 20.0, "price_status": "live"}}
    }):
        broker.place_order(user_id=u2.id, instrument_key="NSE_FO|8001100CE", side="BUY", order_type="MARKET", lots=1, product_type="CNC", db=db_session)
    res_loss = settle_expired_options(db=db_session, now_ist=past_dt, spot_price_override=1080.0)
    assert any(r["realized_pnl"] == -10_000.0 for r in res_loss if r["instrument_key"] == "NSE_FO|8001100CE")

    # Put @18 with 40 below strike (1060) -> +11,000
    u3, _ = _new_user("pe_win")
    with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
        "ok": True, "ltp": 18.0, "ask_price": 18.0, "bid_price": 17.5, "price_status": "live", "market_open": True
    }), patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|8001100PE": {"ltp": 18.0, "price_status": "live"}}
    }):
        broker.place_order(user_id=u3.id, instrument_key="NSE_FO|8001100PE", side="BUY", order_type="MARKET", lots=1, product_type="CNC", db=db_session)
    res_pe = settle_expired_options(db=db_session, now_ist=past_dt, spot_price_override=1060.0)
    assert any(r["realized_pnl"] == 11_000.0 for r in res_pe if r["instrument_key"] == "NSE_FO|8001100PE")


def test_cross_underlying_rejected_and_infy_persists_across_restart_and_auth(client, db_session, monkeypatch):
    future_exp = (date.today() + timedelta(days=10)).isoformat()
    _seed_infy_and_reliance(future_exp, lot_size=500)

    # Reliance contract cannot be queried through INFY routes and vice versa
    r1 = client.get("/options/INFY/candles?instrument_key=NSE_FO|9001340CE")
    assert r1.status_code == 400
    r2 = client.get("/options/RELIANCE/candles?instrument_key=NSE_FO|8001100CE")
    assert r2.status_code == 400

    # INFY option position survives refresh, logout/login, and backend restart
    uname = f"infy_auth_{int(datetime.now().timestamp()*1000000)}"
    pwd = "Password123!"
    su = client.post("/auth/signup", json={"username": uname, "password": pwd})
    uid = su.json()["user"]["id"]
    h1 = {"Authorization": f"Bearer {su.json()['access_token']}"}
    update_replay_session(uid, db_session, mode="LIVE")

    orig_clock = paper_broker.clock
    live_clock = MarketClock(mode=ClockMode.LIVE)
    monkeypatch.setattr("app.api.main.market_clock", live_clock)
    paper_broker.set_clock(live_clock)

    try:
        with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
            "ok": True, "ltp": 20.0, "ask_price": 20.0, "bid_price": 19.5, "price_status": "live", "market_open": True
        }), patch.object(options_service, "get_ltp_quotes", return_value={
            "ok": True, "quotes": {"NSE_FO|8001100CE": {"ltp": 25.0, "price_status": "live"}}
        }):
            buy = client.post("/paper/orders", headers=h1, json={
                "user_id": uid,
                "instrument_key": "NSE_FO|8001100CE",
                "side": "BUY",
                "order_type": "MARKET",
                "lots": 1,
                "product_type": "CNC",
            })
            assert buy.status_code == 201
            snap = client.get("/paper/positions?open_only=true", headers=h1).json()
            assert len(snap) == 1
            assert snap[0]["underlying"] == "INFY"
            assert snap[0]["running_pnl"] == 2500.0

            assert client.get("/auth/me", headers=h1).status_code == 200
            assert client.get("/paper/positions?open_only=true", headers=h1).json() == snap

            client.post("/auth/logout", headers=h1)
            li = client.post("/auth/login", json={"username": uname, "password": pwd})
            h2 = {"Authorization": f"Bearer {li.json()['access_token']}"}
            assert client.get("/paper/positions?open_only=true", headers=h2).json() == snap

            restarted = MarketClock(mode=ClockMode.REPLAY)
            monkeypatch.setattr("app.api.main.market_clock", restarted)
            paper_broker.set_clock(restarted)
            assert client.get("/paper/positions?open_only=true", headers=h2).json() == snap
    finally:
        paper_broker.set_clock(orig_clock)
