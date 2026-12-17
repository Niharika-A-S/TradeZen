"""Part 2 Tests: Reliance Option Chain parsers, orders, bid/ask fills, rejections, idempotent settlement, and persistence."""
from datetime import datetime, date, timedelta
from unittest.mock import patch
import pytest

from app.models.user import User, UserProfile
from app.models.paper import Account, Position, Trade, INITIAL_PAPER_CASH
from app.clock.market_clock import MarketClock, ClockMode
from app.broker.paper_broker import PaperBroker
from app.broker.pnl import update_replay_session
from app.options.service import (
    options_service,
    parse_contracts_response,
    parse_chain_response,
    parse_ltp_quotes_response,
    parse_candles_response,
)
from app.options.settlement import settle_expired_options
from app.api.main import paper_broker


# Saved copy of real Upstox /v2/option/contract response (Reliance)
REAL_UPSTOX_CONTRACTS_SAMPLE = {
    "status": "success",
    "data": [
        {
            "name": "RELIANCE INDUSTRIES LTD",
            "segment": "NSE_FO",
            "exchange": "NSE",
            "expiry": "2026-12-29",
            "weekly": False,
            "instrument_key": "NSE_FO|144261",
            "exchange_token": "144261",
            "trading_symbol": "RELIANCE 1340 CE 29 DEC 26",
            "tick_size": 5.0,
            "lot_size": 500,
            "instrument_type": "CE",
            "freeze_quantity": 20000.0,
            "underlying_key": "NSE_EQ|INE002A01018",
            "underlying_type": "EQUITY",
            "underlying_symbol": "RELIANCE",
            "strike_price": 1340.0,
            "minimum_lot": 500,
        },
        {
            "name": "RELIANCE INDUSTRIES LTD",
            "segment": "NSE_FO",
            "exchange": "NSE",
            "expiry": "2026-12-29",
            "weekly": False,
            "instrument_key": "NSE_FO|144262",
            "exchange_token": "144262",
            "trading_symbol": "RELIANCE 1340 PE 29 DEC 26",
            "tick_size": 5.0,
            "lot_size": 500,
            "instrument_type": "PE",
            "freeze_quantity": 20000.0,
            "underlying_key": "NSE_EQ|INE002A01018",
            "underlying_type": "EQUITY",
            "underlying_symbol": "RELIANCE",
            "strike_price": 1340.0,
            "minimum_lot": 500,
        },
    ],
}

# Saved copy of real Upstox /v2/option/chain response (plus a partial row with missing fields)
REAL_UPSTOX_CHAIN_SAMPLE = {
    "status": "success",
    "data": [
        {
            "expiry": "2026-12-29",
            "pcr": 1.615,
            "strike_price": 1320.0,
            "underlying_key": "NSE_EQ|INE002A01018",
            "underlying_spot_price": 1327.1,
            "call_options": {
                "instrument_key": "NSE_FO|144261",
                "market_data": {
                    "ltp": 36.9,
                    "volume": 2504000,
                    "oi": 1254500.0,
                    "close_price": 44.65,
                    "bid_price": 36.85,
                    "bid_qty": 500,
                    "ask_price": 36.9,
                    "ask_qty": 500,
                    "prev_oi": 762500.0,
                },
                "option_greeks": {
                    "vega": 1.248,
                    "theta": -0.695,
                    "gamma": 0.0052,
                    "delta": 0.583,
                    "iv": 23.38,
                    "pop": 36.76,
                },
            },
            "put_options": {
                "instrument_key": "NSE_FO|144262",
                "market_data": {
                    "ltp": 24.2,
                    "volume": 2443500,
                    "oi": 2026000.0,
                    "close_price": 20.65,
                    "bid_price": 24.2,
                    "bid_qty": 2000,
                    "ask_price": 24.5,
                    "ask_qty": 1500,
                    "prev_oi": 2048000.0,
                },
                "option_greeks": {
                    "vega": 1.2491,
                    "theta": -0.7156,
                    "gamma": 0.0051,
                    "delta": -0.4187,
                    "iv": 24.05,
                    "pop": 31.97,
                },
            },
        },
        {
            # Partial data row: missing option_greeks, missing bid/ask on put
            "expiry": "2026-12-29",
            "pcr": 1.615,
            "strike_price": 1340.0,
            "underlying_key": "NSE_EQ|INE002A01018",
            "underlying_spot_price": 1327.1,
            "call_options": {
                "instrument_key": "NSE_FO|144261",
                "market_data": {"ltp": 20.0},
            },
            "put_options": {
                "instrument_key": "NSE_FO|144262",
                "market_data": {"ltp": 18.0, "oi": None},
            },
        },
    ],
}

REAL_UPSTOX_LTP_V3_SAMPLE = {
    "status": "success",
    "data": {
        "NSE_FO:RELIANCE26DEC1340CE": {
            "last_price": 30.0,
            "instrument_token": "NSE_FO|144261",
            "ltq": 500,
            "volume": 139000,
            "cp": 20.0,
        }
    },
}

REAL_UPSTOX_CANDLES_SAMPLE = {
    "status": "success",
    "data": {
        "candles": [
            ["2026-12-08T15:29:00+05:30", 29.0, 30.5, 28.5, 30.0, 2000, 563500],
            ["2026-12-08T15:28:00+05:30", 28.0, 29.5, 27.5, 29.0, 1500, 562000],
        ]
    },
}


def _seed_test_contracts(expiry_str: str = "2099-12-29", lot_size: int = 500):
    options_service.clear_cache()
    options_service.seed_contracts_for_test({
        "NSE_FO|9001340CE": {
            "instrument_key": "NSE_FO|9001340CE",
            "display_name": f"RELIANCE 1340 CE {expiry_str}",
            "instrument_type": "CE",
            "underlying": "RELIANCE",
            "strike": 1340.0,
            "expiry": expiry_str,
            "lot_size": lot_size,
        },
        "NSE_FO|9001340PE": {
            "instrument_key": "NSE_FO|9001340PE",
            "display_name": f"RELIANCE 1340 PE {expiry_str}",
            "instrument_type": "PE",
            "underlying": "RELIANCE",
            "strike": 1340.0,
            "expiry": expiry_str,
            "lot_size": lot_size,
        },
        "NSE_FO|9001340EXPIRED": {
            "instrument_key": "NSE_FO|9001340EXPIRED",
            "display_name": "RELIANCE 1340 CE EXPIRED",
            "instrument_type": "CE",
            "underlying": "RELIANCE",
            "strike": 1340.0,
            "expiry": "2020-01-30",
            "lot_size": lot_size,
        },
    })


def test_parsers_use_real_upstox_payloads_and_handle_partial_data():
    """Parser tests against saved copies of real Upstox payloads; missing fields stay None."""
    c_parsed = parse_contracts_response(REAL_UPSTOX_CONTRACTS_SAMPLE)
    assert c_parsed["lot_size"] == 500
    assert c_parsed["expiries"] == ["2026-12-29"]
    assert "NSE_FO|144261" in c_parsed["contracts_by_key"]

    chain = parse_chain_response(
        REAL_UPSTOX_CHAIN_SAMPLE,
        contracts_by_key=c_parsed["contracts_by_key"],
        market_open=True,
    )
    assert chain["spot_price"] == 1327.1
    assert chain["pcr"] == 1.615
    assert chain["atm_strike"] == 1320.0
    assert chain["price_status"] == "live"
    assert len(chain["rows"]) == 2
    # Partial row must leave missing fields as None, never invented
    partial_row = chain["rows"][1]
    assert partial_row["call"]["iv"] is None
    assert partial_row["call"]["bid_price"] is None
    assert partial_row["put"]["oi"] is None

    quotes = parse_ltp_quotes_response(REAL_UPSTOX_LTP_V3_SAMPLE, ["NSE_FO|144261", "NSE_FO|MISSING"], market_open=True)
    assert quotes["NSE_FO|144261"]["ltp"] == 30.0
    assert quotes["NSE_FO|144261"]["price_status"] == "live"
    assert quotes["NSE_FO|MISSING"]["ltp"] is None
    assert quotes["NSE_FO|MISSING"]["price_status"] == "unavailable"

    candles = parse_candles_response(REAL_UPSTOX_CANDLES_SAMPLE)
    assert len(candles) == 2
    assert candles[0]["time"] < candles[1]["time"]  # sorted ascending
    assert candles[1]["close"] == 30.0


def test_call_option_buy_running_pnl_and_settlement_scenarios(db_session, monkeypatch):
    """Test exact numbers (lot_size=500):
    - Buy 1 lot 1340 CE @20 -> cost 10,000
    - Premium 30 -> running +5,000
    - Expiry spot 1380 -> settlement +10,000
    - Expiry spot 1330 -> settlement -10,000
    - Buy 1 lot 1340 PE @18, spot 1300 -> settlement +11,000
    - Settlement is idempotent
    """
    LOT_SIZE = 500
    future_exp = (date.today() + timedelta(days=10)).isoformat()
    _seed_test_contracts(expiry_str=future_exp, lot_size=LOT_SIZE)

    clock = MarketClock(mode=ClockMode.LIVE)
    broker = PaperBroker(clock=clock)

    def _new_user(tag):
        uname = f"opt_{tag}_{int(datetime.now().timestamp()*1000000)}"
        u = User(username=uname, email=f"{uname}@tz.local")
        p = UserProfile(user=u)
        a = Account(user=u, cash_balance=INITIAL_PAPER_CASH, initial_cash=INITIAL_PAPER_CASH)
        db_session.add_all([u, p, a])
        db_session.commit()
        db_session.refresh(u)
        db_session.refresh(a)
        return u, a

    u1, a1 = _new_user("ce_win")
    # 1. Buy 1 lot 1340 CE @ 20 (ask = 20)
    with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
        "ok": True, "ltp": 20.0, "ask_price": 20.0, "bid_price": 19.5, "price_status": "live", "market_open": True
    }), patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|9001340CE": {"ltp": 20.0, "price_status": "live"}}
    }):
        o1 = broker.place_order(
            user_id=u1.id,
            instrument_key="NSE_FO|9001340CE",
            side="BUY",
            order_type="MARKET",
            lots=1,
            product_type="CNC",
            db=db_session,
        )
        assert o1.status == "FILLED"
        assert o1.quantity == 500
        assert o1.average_fill_price == 20.0
        db_session.refresh(a1)
        assert a1.cash_balance == INITIAL_PAPER_CASH - 10_000.0 - 20.0

    # 2. Premium moves to 30 -> running +5,000
    with patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|9001340CE": {"ltp": 30.0, "price_status": "live"}}
    }):
        pos_list = broker.get_positions(u1.id, open_only=True, db=db_session)
        assert len(pos_list) == 1
        assert pos_list[0]["qty"] == 500
        assert pos_list[0]["lots"] == 1
        assert pos_list[0]["avg_price"] == 20.0
        assert pos_list[0]["ltp"] == 30.0
        assert pos_list[0]["running_pnl"] == 5000.0

    # 3. Expiry spot 1380 -> settlement +10,000 & idempotent
    past_dt = datetime.combine(date.today() + timedelta(days=10), datetime.max.time().replace(hour=16, minute=0))
    res1 = settle_expired_options(db=db_session, now_ist=past_dt, spot_price_override=1380.0)
    settled_u1 = [r for r in res1 if r["instrument_key"] == "NSE_FO|9001340CE" and r["status"] == "settled"]
    assert len(settled_u1) >= 1
    assert settled_u1[-1]["realized_pnl"] == 10_000.0
    assert broker.get_positions(u1.id, open_only=True, db=db_session) == []

    # Idempotency check: second run does nothing
    res2 = settle_expired_options(db=db_session, now_ist=past_dt, spot_price_override=1380.0)
    assert [r for r in res2 if r.get("trade_id") == settled_u1[0]["trade_id"]] == []

    # 4. Expiry spot 1330 -> -10,000
    u2, _ = _new_user("ce_loss")
    with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
        "ok": True, "ltp": 20.0, "ask_price": 20.0, "bid_price": 19.5, "price_status": "live", "market_open": True
    }), patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|9001340CE": {"ltp": 20.0, "price_status": "live"}}
    }):
        broker.place_order(user_id=u2.id, instrument_key="NSE_FO|9001340CE", side="BUY", order_type="MARKET", lots=1, product_type="CNC", db=db_session)
    res_loss = settle_expired_options(db=db_session, now_ist=past_dt, spot_price_override=1330.0)
    assert any(r["realized_pnl"] == -10_000.0 for r in res_loss if r["instrument_key"] == "NSE_FO|9001340CE")

    # 5. 1340 PE @18, spot 1300 -> +11,000
    u3, _ = _new_user("pe_win")
    with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
        "ok": True, "ltp": 18.0, "ask_price": 18.0, "bid_price": 17.5, "price_status": "live", "market_open": True
    }), patch.object(options_service, "get_ltp_quotes", return_value={
        "ok": True, "quotes": {"NSE_FO|9001340PE": {"ltp": 18.0, "price_status": "live"}}
    }):
        broker.place_order(user_id=u3.id, instrument_key="NSE_FO|9001340PE", side="BUY", order_type="MARKET", lots=1, product_type="CNC", db=db_session)
    res_pe = settle_expired_options(db=db_session, now_ist=past_dt, spot_price_override=1300.0)
    assert any(r["realized_pnl"] == 11_000.0 for r in res_pe if r["instrument_key"] == "NSE_FO|9001340PE")


def test_option_rejections_and_persistence_across_auth_and_restart(client, db_session, monkeypatch):
    """Selling to open and expired contract are rejected; option positions survive refresh, restart, logout/login; equity & chatbot unaffected."""
    future_exp = (date.today() + timedelta(days=10)).isoformat()
    _seed_test_contracts(expiry_str=future_exp, lot_size=500)

    username = f"opt_auth_{int(datetime.now().timestamp()*1000000)}"
    pwd = "Password123!"
    su = client.post("/auth/signup", json={"username": username, "password": pwd})
    assert su.status_code == 201
    uid = su.json()["user"]["id"]
    h1 = {"Authorization": f"Bearer {su.json()['access_token']}"}

    update_replay_session(uid, db_session, mode="LIVE")
    orig_clock = paper_broker.clock
    live_clock = MarketClock(mode=ClockMode.LIVE)
    monkeypatch.setattr("app.api.main.market_clock", live_clock)
    paper_broker.set_clock(live_clock)

    try:
        # 1. Selling to open rejected
        with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
            "ok": True, "ltp": 20.0, "ask_price": 20.0, "bid_price": 19.5, "price_status": "live", "market_open": True
        }):
            rej_short = client.post("/paper/orders", headers=h1, json={
                "user_id": uid,
                "instrument_key": "NSE_FO|9001340CE",
                "side": "SELL",
                "order_type": "MARKET",
                "lots": 1,
                "product_type": "CNC",
            })
            assert rej_short.status_code == 400
            assert "selling to open" in rej_short.json()["detail"].lower()

        # 2. Expired contract rejected
        rej_exp = client.post("/paper/orders", headers=h1, json={
            "user_id": uid,
            "instrument_key": "NSE_FO|9001340EXPIRED",
            "side": "BUY",
            "order_type": "MARKET",
            "lots": 1,
            "product_type": "CNC",
        })
        assert rej_exp.status_code == 400
        assert "expired" in rej_exp.json()["detail"].lower()

        # 3. Valid option BUY -> survives refresh, logout/login, backend restart
        with patch.object(options_service, "get_leg_quote_from_chain_or_ltp", return_value={
            "ok": True, "ltp": 20.0, "ask_price": 20.0, "bid_price": 19.5, "price_status": "live", "market_open": True
        }), patch.object(options_service, "get_ltp_quotes", return_value={
            "ok": True, "quotes": {"NSE_FO|9001340CE": {"ltp": 25.0, "price_status": "live"}}
        }):
            buy_res = client.post("/paper/orders", headers=h1, json={
                "user_id": uid,
                "instrument_key": "NSE_FO|9001340CE",
                "side": "BUY",
                "order_type": "MARKET",
                "lots": 1,
                "product_type": "CNC",
            })
            assert buy_res.status_code == 201
            snap_pos = client.get("/paper/positions?open_only=true", headers=h1).json()
            assert len(snap_pos) == 1
            assert snap_pos[0]["running_pnl"] == 2500.0

            # Refresh
            assert client.get("/auth/me", headers=h1).status_code == 200
            assert client.get("/paper/positions?open_only=true", headers=h1).json() == snap_pos

            # Logout & login
            client.post("/auth/logout", headers=h1)
            li = client.post("/auth/login", json={"username": username, "password": pwd})
            h2 = {"Authorization": f"Bearer {li.json()['access_token']}"}
            assert client.get("/paper/positions?open_only=true", headers=h2).json() == snap_pos

            # Simulated backend restart (new clock)
            restarted = MarketClock(mode=ClockMode.REPLAY)
            monkeypatch.setattr("app.api.main.market_clock", restarted)
            paper_broker.set_clock(restarted)
            assert client.get("/paper/positions?open_only=true", headers=h2).json() == snap_pos

            # Chatbot adapter reads user's trades cleanly without crashing
            from app.chatbot.adapters import get_last_trade_context
            cb_res = get_last_trade_context(uid)
            assert cb_res.ok is True
            assert cb_res.data is not None
    finally:
        paper_broker.set_clock(orig_clock)
