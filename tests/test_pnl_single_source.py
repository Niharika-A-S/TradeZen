"""Step 3: Automated tests for single source of truth P&L, FIFO, and session persistence."""
from datetime import datetime, date, timezone, timedelta
import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch

from app.database import SessionLocal
from app.models.user import User, UserProfile
from app.models.paper import (
    Account,
    Order,
    Trade,
    Position,
    OrderSide,
    OrderType,
    ProductType,
    OrderStatus,
    INITIAL_PAPER_CASH,
    ORDER_CHARGES,
)
from app.broker.paper_broker import PaperBroker
from app.broker.pnl import (
    get_full_pnl,
    get_current_session_date,
    calculate_running_pnl,
)
from app.clock.market_clock import MarketClock, ClockMode, PriceQuote
from app.api.main import app


@pytest.fixture
def pnl_user(db_session):
    """Creates an isolated test user and account for P&L tests."""
    username = f"pnl_trader_{int(datetime.now().timestamp() * 1000)}"
    user = User(username=username, email=f"{username}@tradezen.local")
    profile = UserProfile(user=user)
    account = Account(user=user, cash_balance=INITIAL_PAPER_CASH, initial_cash=INITIAL_PAPER_CASH)
    db_session.add_all([user, profile, account])
    db_session.commit()
    db_session.refresh(user)
    db_session.refresh(account)
    return user


def test_fifo_avg_price_running_pnl_and_realized_pnl(db_session, pnl_user, monkeypatch):
    """Test A & B from Step 3:
    Automated tests with slippage off and flat charges (Rs 20 per executed order):
    - Buy 10 @ 1500, buy 10 @ 1520, LTP moves to 1530:
      avg_price = 1510.00
      running_pnl = +400.00 (+1.32%)
    - Sell 10 @ 1530:
      realized_pnl on this trade = +300.00 (gross), +260.00 (after 2 x 20 charges)
      still open = 10 @ 1520
      running_pnl = +100.00 (+0.66%)
      charges total = 60.00 (3 orders)
      net_total_pnl = +340.00
    """
    clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
    clock.current_time = datetime(2022, 3, 10, 10, 0, 0)

    broker = PaperBroker(clock=clock)

    # 1. Buy 10 @ 1500 (slippage off)
    monkeypatch.setattr(broker, "get_current_market_price", lambda sym, db: 1500.0)
    order1 = broker.place_order(
        user_id=pnl_user.id,
        symbol="TEST_FIFO",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10,
        apply_slippage=False,
        db=db_session,
    )
    assert order1.status == OrderStatus.FILLED
    assert order1.average_fill_price == 1500.0

    # 2. Buy 10 @ 1520 (slippage off)
    monkeypatch.setattr(broker, "get_current_market_price", lambda sym, db: 1520.0)
    order2 = broker.place_order(
        user_id=pnl_user.id,
        symbol="TEST_FIFO",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10,
        apply_slippage=False,
        db=db_session,
    )
    assert order2.status == OrderStatus.FILLED
    assert order2.average_fill_price == 1520.0

    # Price moves to 1530
    monkeypatch.setattr(broker, "get_current_market_price", lambda sym, db: 1530.0)
    monkeypatch.setattr(clock, "get_current_price", lambda sym, session=None: PriceQuote(1530.0))

    # Check positions and P&L
    positions = broker.get_positions(pnl_user.id, include_pnl=True, db=db_session)
    assert len(positions) == 1
    pos = positions[0]
    assert pos["quantity"] == 20
    assert pytest.approx(pos["average_price"], 0.01) == 1510.00
    assert pytest.approx(pos["running_pnl"], 0.01) == 400.00
    assert pytest.approx(pos["running_pnl_pct"], 0.01) == 1.32

    # 3. Sell 10 @ 1530
    order3 = broker.place_order(
        user_id=pnl_user.id,
        symbol="TEST_FIFO",
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        quantity=10,
        apply_slippage=False,
        db=db_session,
    )
    assert order3.status == OrderStatus.FILLED
    assert order3.average_fill_price == 1530.0

    # Verify order3 returned realized P&L
    assert pytest.approx(order3.this_order_realized_pnl, 0.01) == 300.00
    assert pytest.approx(order3.this_order_net_realized_pnl, 0.01) == 280.00
    assert pytest.approx(order3.round_trip_realized_pnl, 0.01) == 260.00

    # Check state after sale:
    # Still open = 10 @ 1520
    positions_after = broker.get_positions(pnl_user.id, include_pnl=True, db=db_session)
    assert len(positions_after) == 1
    pos_after = positions_after[0]
    assert pos_after["quantity"] == 10
    assert pytest.approx(pos_after["average_price"], 0.01) == 1520.00
    assert pytest.approx(pos_after["running_pnl"], 0.01) == 100.00
    assert pytest.approx(pos_after["running_pnl_pct"], 0.01) == 0.66

    # Totals check
    full_pnl = get_full_pnl(pnl_user.id, db_session, clock)
    totals = full_pnl["totals"]
    assert pytest.approx(totals["realized"], 0.01) == 300.00
    assert pytest.approx(totals["running"], 0.01) == 100.00
    assert pytest.approx(totals["charges"], 0.01) == 60.00
    assert pytest.approx(totals["net_total"], 0.01) == 340.00
    assert pytest.approx(totals["day_net"], 0.01) == 340.00


def test_percentage_and_pnl_formula_exact(db_session, pnl_user, monkeypatch):
    """Test C from Step 3:
    10 shares of a stock bought at 1141.50:
    LTP 1145.00 -> Running P&L +Rs 35.00 (+0.31%)
    LTP 1138.00 -> Running P&L -Rs 35.00 (-0.31%)
    """
    clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
    clock.current_time = datetime(2022, 3, 10, 10, 0, 0)

    broker = PaperBroker(clock=clock)

    monkeypatch.setattr(broker, "get_current_market_price", lambda sym, db: 1141.50)
    order = broker.place_order(
        user_id=pnl_user.id,
        symbol="EXACT_CALC",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10,
        apply_slippage=False,
        db=db_session,
    )
    assert order.status == OrderStatus.FILLED
    assert pytest.approx(order.average_fill_price, 0.01) == 1141.50

    # LTP = 1145.00
    pnl_1145, pct_1145 = calculate_running_pnl(open_qty=10, avg_price=1141.50, ltp=1145.00)
    assert pytest.approx(pnl_1145, 0.01) == 35.00
    assert pytest.approx(pct_1145, 0.01) == 0.31

    # LTP = 1138.00
    pnl_1138, pct_1138 = calculate_running_pnl(open_qty=10, avg_price=1141.50, ltp=1138.00)
    assert pytest.approx(pnl_1138, 0.01) == -35.00
    assert pytest.approx(pct_1138, 0.01) == -0.31

    # LTP unavailable / None
    pnl_none, pct_none = calculate_running_pnl(open_qty=10, avg_price=1141.50, ltp=None)
    assert pnl_none is None
    assert pct_none is None


def test_backend_restart_persistence_new_client(db_session, pnl_user, monkeypatch, client):
    """Test D from Step 3:
    Backend restart + new API client: numbers returned are identical to the penny;
    no new order was placed.
    """
    user_id = pnl_user.id
    clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
    clock.current_time = datetime(2022, 3, 10, 10, 0, 0)

    broker1 = PaperBroker(clock=clock)
    monkeypatch.setattr(broker1, "get_current_market_price", lambda sym, db: 2000.0)
    monkeypatch.setattr(clock, "get_current_price", lambda sym, session=None: PriceQuote(2000.0))

    # Buy 5 @ 2000
    broker1.place_order(
        user_id=user_id,
        symbol="RESTART_SYM",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5,
        apply_slippage=False,
        db=db_session,
    )

    # Before restart: fetch full P&L
    pnl_before = get_full_pnl(user_id, db_session, clock)

    # Commit db_session so fresh_session can see the committed rows
    db_session.commit()

    # Simulate backend restart: new DB session, new PaperBroker instance, new clock
    fresh_session = SessionLocal()
    try:
        fresh_clock = MarketClock(mode=ClockMode.REPLAY, replay_date=date(2022, 3, 10))
        fresh_clock.current_time = datetime(2022, 3, 10, 10, 0, 0)
        monkeypatch.setattr(fresh_clock, "get_current_price", lambda sym, session=None: PriceQuote(2000.0))

        pnl_after = get_full_pnl(user_id, fresh_session, fresh_clock)

        # Numbers must be identical to the penny
        assert pnl_before["totals"]["running"] == pnl_after["totals"]["running"]
        assert pnl_before["totals"]["realized"] == pnl_after["totals"]["realized"]
        assert pnl_before["totals"]["charges"] == pnl_after["totals"]["charges"]
        assert pnl_before["totals"]["net_total"] == pnl_after["totals"]["net_total"]
        assert pnl_before["account"]["cash"] == pnl_after["account"]["cash"]
        assert pnl_before["account"]["equity"] == pnl_after["account"]["equity"]

        # Call API client to verify GET /paper/pnl directly
        res = client.get(f"/paper/pnl?user_id={user_id}")
        assert res.status_code == 200
        data = res.json()
        assert pytest.approx(data["totals"]["charges"], 0.01) == 20.0
        assert len(data["per_symbol"]) == 1
        assert data["per_symbol"][0]["symbol"] == "RESTART_SYM"
        assert data["per_symbol"][0]["open_qty"] == 5
        assert pytest.approx(data["per_symbol"][0]["avg_price"], 0.01) == 2000.0
    finally:
        fresh_session.close()


def test_replay_session_persistence_and_filtering(db_session, pnl_user, monkeypatch):
    """Test E from Step 3:
    REPLAY session on date D: today's trades still returns them after simulated refresh (same D);
    a trade on real-world date 2026-04-18 does NOT appear in today's trades when session is 2022-03-10.
    """
    user_id = pnl_user.id
    session_d = date(2022, 3, 10)
    clock = MarketClock(mode=ClockMode.REPLAY, replay_date=session_d)
    clock.current_time = datetime(2022, 3, 10, 10, 30, 0)

    broker = PaperBroker(clock=clock)
    monkeypatch.setattr(broker, "get_current_market_price", lambda sym, db: 500.0)

    # Place a trade in session D
    order_in_session = broker.place_order(
        user_id=user_id,
        symbol="SYM_D",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=10,
        apply_slippage=False,
        db=db_session,
    )
    assert order_in_session.status == OrderStatus.FILLED

    # Also directly insert an out-of-session trade on date 2026-04-18
    out_of_session_date = date(2026, 4, 18)
    out_trade = Trade(
        order_id=order_in_session.id,
        user_id=user_id,
        symbol="SYM_OUT",
        side=OrderSide.BUY,
        quantity=5,
        price=700.0,
        mode="LIVE",
        session_date=out_of_session_date,
        executed_at=datetime(2026, 4, 18, 11, 0, 0),
    )
    db_session.add(out_trade)
    db_session.commit()

    # Query trades for current session D
    session_trades = broker.get_trades(user_id, session_only=True, db=db_session)
    session_symbols = [t["symbol"] for t in session_trades]

    assert "SYM_D" in session_symbols
    assert "SYM_OUT" not in session_symbols, "Out-of-session trade must not appear in today's trades"

    # Query all trades (session_only=False)
    all_trades = broker.get_trades(user_id, session_only=False, db=db_session)
    all_symbols = [t["symbol"] for t in all_trades]
    assert "SYM_D" in all_symbols
    assert "SYM_OUT" in all_symbols


def test_trade_placed_at_midnight_ist_lands_in_correct_session_date(db_session, pnl_user):
    """Test F from Step 3:
    A trade placed at 00:10 IST lands in the correct trading session date (today, not yesterday).
    E.g. UTC 18:40 on day T (which is 00:10 IST on day T+1) has session_date = day T+1.
    """
    # 18:40 UTC on 2026-05-10 corresponds to 00:10 IST on 2026-05-11
    utc_dt = datetime(2026, 5, 10, 18, 40, 0, tzinfo=timezone.utc)
    ist_date = get_current_session_date(mode="LIVE", clock=None, current_utc=utc_dt)
    assert ist_date == date(2026, 5, 11)


def test_post_orders_api_returns_pnl_and_totals(client, pnl_user, monkeypatch):
    """Verify that POST /paper/orders returns the full response structure:
    order, position, realized_pnl, net_realized_pnl, totals, account.
    """
    payload = {
        "user_id": pnl_user.id,
        "symbol": "API_PNL_TEST",
        "side": "BUY",
        "order_type": "MARKET",
        "quantity": 5,
        "apply_slippage": False,
    }
    with patch("app.broker.paper_broker.PaperBroker.get_current_market_price", return_value=100.0):
        res = client.post("/paper/orders", json=payload)
        assert res.status_code in (200, 201)
        data = res.json()
        assert "order" in data
        assert "position" in data
        assert "realized_pnl" in data
        assert "totals" in data
        assert "account" in data
        assert data["order"]["symbol"] == "API_PNL_TEST"
        assert data["position"]["quantity"] == 5
        assert data["totals"]["trades_today"] == 1
