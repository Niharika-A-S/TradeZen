"""Automated tests for Open Positions P&L, order fill responses, and price status handling."""
from datetime import datetime, date, timezone
from unittest.mock import patch
import pytest

from app.models.user import User, UserProfile
from app.models.paper import (
    Account,
    OrderSide,
    OrderType,
    OrderStatus,
    INITIAL_PAPER_CASH,
)
from app.broker.paper_broker import PaperBroker
from app.broker.pnl import calculate_running_pnl, resolve_ltp_and_status
from app.clock.market_clock import MarketClock, ClockMode, PriceQuote
from app.api.main import app, market_clock, paper_broker


@pytest.fixture
def pos_user(db_session):
    """Creates an isolated test user and account."""
    username = f"open_pos_trader_{int(datetime.now().timestamp() * 1000000)}"
    user = User(username=username, email=f"{username}@tradezen.local")
    profile = UserProfile(user=user)
    account = Account(user=user, cash_balance=INITIAL_PAPER_CASH, initial_cash=INITIAL_PAPER_CASH)
    db_session.add_all([user, profile, account])
    db_session.commit()
    db_session.refresh(user)
    return user


def test_10_shares_avg_1141_50_pnl_and_pct():
    """10 shares avg 1141.50: LTP 1145.00 -> +35.00 (+0.31%); LTP 1138.00 -> -35.00 (-0.31%)."""
    pnl_up, pct_up = calculate_running_pnl(open_qty=10, avg_price=1141.50, ltp=1145.00)
    assert pnl_up == 35.00
    assert pct_up == 0.31

    pnl_dn, pct_dn = calculate_running_pnl(open_qty=10, avg_price=1141.50, ltp=1138.00)
    assert pnl_dn == -35.00
    assert pct_dn == -0.31


def test_buy_lots_weighted_avg_partial_sell_and_full_sell_api(client, db_session, pos_user, monkeypatch):
    """Buy 10 @1500 and 10 @1520 -> avg 1510; LTP 1530 -> +400.
    Verifies POST /paper/orders and GET /paper/positions share identical canonical shape,
    partial sell keeps remaining qty only, and full sell removes row from Open Positions
    while preserving final P&L in Today's Trades.
    """
    orig_clock = paper_broker.clock
    test_clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
    test_clock.current_time = datetime(2022, 3, 10, 10, 0, 0)

    monkeypatch.setattr("app.api.main.market_clock", test_clock)
    paper_broker.set_clock(test_clock)

    try:
        # 1. Buy 10 @ 1500
        with patch("app.broker.paper_broker.PaperBroker.get_current_market_price", return_value=1500.0), \
             patch.object(test_clock, "get_current_price", return_value=PriceQuote(1500.0)):
            r1 = client.post("/paper/orders", json={
                "user_id": pos_user.id,
                "symbol": "TEST_OPEN_POS",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": 10,
                "apply_slippage": False,
            })
            assert r1.status_code == 201
            d1 = r1.json()
            p1 = d1["position"]
            assert p1["symbol"] == "TEST_OPEN_POS"
            assert p1["qty"] == 10
            assert p1["avg_price"] == 1500.0
            assert p1["ltp"] == 1500.0
            assert p1["price_status"] == "live"
            assert p1["running_pnl"] == 0.0
            assert p1["running_pnl_pct"] == 0.0
            assert "realized_today" in p1
            assert "net" in p1

        # 2. Buy 10 @ 1520 -> avg 1510
        with patch("app.broker.paper_broker.PaperBroker.get_current_market_price", return_value=1520.0), \
             patch.object(test_clock, "get_current_price", return_value=PriceQuote(1520.0)):
            r2 = client.post("/paper/orders", json={
                "user_id": pos_user.id,
                "symbol": "TEST_OPEN_POS",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": 10,
                "apply_slippage": False,
            })
            assert r2.status_code == 201
            p2 = r2.json()["position"]
            assert p2["qty"] == 20
            assert p2["avg_price"] == 1510.0
            assert p2["ltp"] == 1520.0
            assert p2["running_pnl"] == 200.0  # (1520 - 1510) * 20

        # 3. LTP moves to 1530 -> running_pnl = +400.00 on GET /paper/positions
        with patch.object(test_clock, "get_current_price", return_value=PriceQuote(1530.0)):
            g1 = client.get(f"/paper/positions?user_id={pos_user.id}&open_only=true")
            assert g1.status_code == 200
            positions = g1.json()
            assert len(positions) == 1
            pos = positions[0]
            assert pos["symbol"] == "TEST_OPEN_POS"
            assert pos["qty"] == 20
            assert pos["avg_price"] == 1510.0
            assert pos["ltp"] == 1530.0
            assert pos["price_status"] == "live"
            assert pos["running_pnl"] == 400.0
            assert pos["running_pnl_pct"] == 1.32
            assert pos["realized_today"] == 0.0
            assert pos["net"] == 360.0  # 400 - 40 charges

        # 4. Partial sell: sell 10 @ 1530 -> remaining 10 @ 1520, running_pnl = +100
        with patch("app.broker.paper_broker.PaperBroker.get_current_market_price", return_value=1530.0), \
             patch.object(test_clock, "get_current_price", return_value=PriceQuote(1530.0)):
            r3 = client.post("/paper/orders", json={
                "user_id": pos_user.id,
                "symbol": "TEST_OPEN_POS",
                "side": "SELL",
                "order_type": "MARKET",
                "quantity": 10,
                "apply_slippage": False,
            })
            assert r3.status_code == 201
            p3 = r3.json()["position"]
            assert p3["qty"] == 10
            assert p3["avg_price"] == 1520.0
            assert p3["running_pnl"] == 100.0
            assert p3["running_pnl_pct"] == 0.66
            assert p3["realized_today"] == 300.0
            assert p3["net"] == 340.0  # 300 realized + 100 running - 60 charges

        # 5. Full sell: sell remaining 10 @ 1530 -> leaves Positions, P&L stays in Today's Trades
        with patch("app.broker.paper_broker.PaperBroker.get_current_market_price", return_value=1530.0), \
             patch.object(test_clock, "get_current_price", return_value=PriceQuote(1530.0)):
            r4 = client.post("/paper/orders", json={
                "user_id": pos_user.id,
                "symbol": "TEST_OPEN_POS",
                "side": "SELL",
                "order_type": "MARKET",
                "quantity": 10,
                "apply_slippage": False,
            })
            assert r4.status_code == 201
            p4 = r4.json()["position"]
            assert p4["qty"] == 0

            g2 = client.get(f"/paper/positions?user_id={pos_user.id}&open_only=true")
            assert g2.status_code == 200
            assert g2.json() == []

            t_res = client.get(f"/paper/trades?user_id={pos_user.id}&session_only=true")
            assert t_res.status_code == 200
            trades = t_res.json()
            sell_trades = [t for t in trades if t["symbol"] == "TEST_OPEN_POS" and t["side"] == "SELL"]
            assert len(sell_trades) == 2
            assert sum(t["realized_pnl"] for t in sell_trades) == 400.0
    finally:
        paper_broker.set_clock(orig_clock)


def test_no_fresh_price_returns_null_and_unavailable_never_zero(db_session, pos_user, monkeypatch):
    """When no fresh price exists, ltp/running_pnl/running_pnl_pct are None and price_status is unavailable/last_close (never 0)."""
    clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
    clock.current_time = datetime(2022, 3, 10, 10, 0, 0)
    broker = PaperBroker(clock=clock)

    monkeypatch.setattr(broker, "get_current_market_price", lambda sym, db: 1141.50)
    order = broker.place_order(
        user_id=pos_user.id,
        symbol="NO_PRICE_SYM",
        side=OrderSide.BUY.value,
        order_type=OrderType.MARKET.value,
        quantity=10,
        apply_slippage=False,
        db=db_session,
    )
    assert order.status == OrderStatus.FILLED.value

    # Force clock to have no bar for NO_PRICE_SYM
    monkeypatch.setattr(clock, "get_current_price", lambda sym, session=None: (_ for _ in ()).throw(KeyError("no bar")))
    positions = broker.get_positions(pos_user.id, open_only=True, db=db_session)
    assert len(positions) == 1
    p = positions[0]
    assert p["qty"] == 10
    assert p["avg_price"] == 1141.50
    assert p["ltp"] is None
    assert p["running_pnl"] is None
    assert p["running_pnl_pct"] is None
    assert p["price_status"] == "unavailable"


def test_live_mode_stale_quote_when_market_open_returns_unavailable(db_session, pos_user, monkeypatch):
    """In LIVE mode while market is open, a stale quote must return (None, 'unavailable'), never 0 or stale LTP."""
    import sys

    class FakeSvc:
        def market_is_open(self):
            return True

        def get_price(self, sym):
            return {"ok": True, "symbol": sym, "ltp": 999.0, "stale": True, "source": "db", "market_status": "NORMAL_OPEN"}

    live_router_mod = sys.modules["app.live.router"]
    monkeypatch.setattr(live_router_mod, "get_service", lambda: FakeSvc())
    ltp, status = resolve_ltp_and_status("INFY", "LIVE", None, db_session)
    assert ltp is None
    assert status == "unavailable"


def test_live_mode_closed_market_returns_last_close_not_zero(db_session, pos_user, monkeypatch):
    """In LIVE mode when market is closed, a valid closing quote returns (ltp, 'last_close'), never 0."""
    import sys

    class FakeClosedSvc:
        def market_is_open(self):
            return False

        def get_price(self, sym):
            return {"ok": True, "symbol": sym, "ltp": 1145.0, "stale": False, "source": "db", "market_status": "CLOSED"}

    live_router_mod = sys.modules["app.live.router"]
    monkeypatch.setattr(live_router_mod, "get_service", lambda: FakeClosedSvc())
    ltp, status = resolve_ltp_and_status("INFY", "LIVE", None, db_session)
    assert ltp == 1145.0
    assert status == "last_close"
