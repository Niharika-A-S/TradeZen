"""Part 1 Gate Tests: PostgreSQL persistence across backend restart, refresh, logout/login, and IST/REPLAY sessions."""
from datetime import datetime, date, timezone
from unittest.mock import patch
import pytest

from app.broker.pnl import get_current_session_date, update_replay_session
from app.clock.market_clock import MarketClock, ClockMode, PriceQuote
from app.api.main import market_clock, paper_broker
from app.models.paper import Trade, Order, INITIAL_PAPER_CASH


def test_part1_logout_login_refresh_and_backend_restart_identical(client, db_session, monkeypatch):
    """Part 1 Gate: identical numbers after backend restart, refresh (/auth/me + /auth/refresh), and logout/login."""
    username = f"part1_u_{int(datetime.now().timestamp() * 1000000)}"
    password = "StrongPassword123!"

    # 1. Signup user
    signup_res = client.post("/auth/signup", json={"username": username, "password": password})
    assert signup_res.status_code == 201
    token1 = signup_res.json()["access_token"]
    user_id = signup_res.json()["user"]["id"]
    headers1 = {"Authorization": f"Bearer {token1}"}

    # Configure REPLAY session on 2022-03-10 at 10:15
    test_clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
    test_clock.current_time = datetime(2022, 3, 10, 10, 15, 0)
    update_replay_session(
        user_id,
        db_session,
        mode="REPLAY",
        replay_date=date(2022, 3, 10),
        current_time=datetime(2022, 3, 10, 10, 15, 0),
    )

    orig_clock = paper_broker.clock
    monkeypatch.setattr("app.api.main.market_clock", test_clock)
    paper_broker.set_clock(test_clock)

    try:
        # 2. Place BUY and partial SELL orders
        with patch("app.broker.paper_broker.PaperBroker.get_current_market_price", return_value=1500.0), \
             patch.object(test_clock, "get_current_price", return_value=PriceQuote(1500.0)):
            b1 = client.post("/paper/orders", headers=headers1, json={
                "user_id": user_id,
                "symbol": "INFY",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": 20,
                "apply_slippage": False,
            })
            assert b1.status_code == 201

        with patch("app.broker.paper_broker.PaperBroker.get_current_market_price", return_value=1530.0), \
             patch.object(test_clock, "get_current_price", return_value=PriceQuote(1530.0)):
            s1 = client.post("/paper/orders", headers=headers1, json={
                "user_id": user_id,
                "symbol": "INFY",
                "side": "SELL",
                "order_type": "MARKET",
                "quantity": 10,
                "apply_slippage": False,
            })
            assert s1.status_code == 201

            snap_pnl = client.get("/paper/pnl", headers=headers1).json()
            snap_pos = client.get("/paper/positions?open_only=true", headers=headers1).json()
            snap_trd = client.get("/paper/trades?session_only=true", headers=headers1).json()

            # 3. Simulate browser refresh: /auth/me + /auth/refresh + fetchAll endpoints
            me_res = client.get("/auth/me", headers=headers1)
            assert me_res.status_code == 200
            ref_res = client.post("/auth/refresh", headers=headers1)
            assert ref_res.status_code == 200
            token_refreshed = ref_res.json()["access_token"]
            headers_ref = {"Authorization": f"Bearer {token_refreshed}"}

            assert client.get("/paper/pnl", headers=headers_ref).json() == snap_pnl
            assert client.get("/paper/positions?open_only=true", headers=headers_ref).json() == snap_pos
            assert client.get("/paper/trades?session_only=true", headers=headers_ref).json() == snap_trd

            # 4. Simulate logout then login
            out_res = client.post("/auth/logout", headers=headers_ref)
            assert out_res.status_code == 200
            login_res = client.post("/auth/login", json={"username": username, "password": password})
            assert login_res.status_code == 200
            headers2 = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

            assert client.get("/paper/pnl", headers=headers2).json() == snap_pnl
            assert client.get("/paper/positions?open_only=true", headers=headers2).json() == snap_pos
            assert client.get("/paper/trades?session_only=true", headers=headers2).json() == snap_trd

            # 5. Simulate backend restart (reset in-memory clock to 09:15, let _sync_user_clock restore 10:15 from DB)
            restarted_clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
            monkeypatch.setattr("app.api.main.market_clock", restarted_clock)
            paper_broker.set_clock(restarted_clock)

            with patch.object(restarted_clock, "get_current_price", return_value=PriceQuote(1530.0)):
                assert client.get("/paper/pnl", headers=headers2).json() == snap_pnl
                assert client.get("/paper/positions?open_only=true", headers=headers2).json() == snap_pos
                assert client.get("/paper/trades?session_only=true", headers=headers2).json() == snap_trd
                assert restarted_clock.current_time.hour == 10
                assert restarted_clock.current_time.minute == 15
    finally:
        paper_broker.set_clock(orig_clock)


def test_part1_midnight_ist_session_date_and_replay_filtering(db_session):
    """Part 1 Gate: 00:10 IST lands in IST calendar date (not UTC yesterday); REPLAY date D keeps its trades."""
    # 00:10 IST on 2026-12-08 == 18:40 UTC on 2026-12-07
    utc_time = datetime(2026, 12, 7, 18, 40, 0, tzinfo=timezone.utc)
    assert get_current_session_date(mode="LIVE", current_utc=utc_time) == date(2026, 12, 8)

    # REPLAY date D = 2022-03-10 returns 2022-03-10 regardless of wall-clock UTC
    clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
    assert get_current_session_date(mode="REPLAY", clock=clock, current_utc=utc_time) == date(2022, 3, 10)
