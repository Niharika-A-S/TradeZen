"""Single Source of Truth for P&L Calculations and Trading Sessions in TradeZen.

Definitions & Formulas:
-----------------------
- avg_price:
    Weighted average price of the still-open lots.
    avg_price = sum(lot_qty * lot_price) / sum(lot_qty) for open lots.

- running_pnl (API field unrealized_pnl):
    Unrealized profit or loss on open positions based on live or replay LTP.
    running_pnl = (ltp - avg_price) * open_qty

- realized_pnl:
    Gross P&L on closed quantity matched strictly via FIFO (First-In, First-Out).
    realized_pnl = sum((sell_fill_price - matched_lot_buy_price) * matched_qty)

- charges:
    Sum of brokerage on executed orders (flat Rs 20 per executed order; slippage
    is already factored into the execution fill price).
    charges = sum(order_charges) for executed orders / trades.

- net_total_pnl:
    realized + running + (minus) charges, i.e.:
    net_total_pnl = realized + running - charges

- day_net_pnl:
    The same net calculation for the current trading session only:
    day_net_pnl = day_realized + running - day_charges

Trading Session Rules:
----------------------
- LIVE mode: Current IST date (Asia/Kolkata timezone: datetime.now(IST).date()).
  A trade executed at 00:10 IST lands squarely in the correct IST session date.
- REPLAY mode: The replay date of the user's replay session (e.g. 2022-03-10).
- Orders and trades store `mode` and `session_date` upon execution.
- User replay sessions (mode, replay_date, current_time, speed) are persisted in PostgreSQL.
- LTP resolution for open positions:
  * LIVE mode: app.live get_service().get_price(symbol).
    If fresh -> price_status = "live", ltp = float(ltp).
    If market closed -> use last known price, price_status = "last_close".
    If no fresh quote -> ltp = None, running_pnl = None, price_status = "stale" or "unavailable".
  * REPLAY mode: current market clock price bar.
    If bar found -> price_status = "live", ltp = float(bar.close).
    If bar not found -> ltp = None, running_pnl = None, price_status = "unavailable".
  * Never return 0 or guess prices when real price data is absent.
"""
from datetime import datetime, date, time, timedelta, timezone
import logging
from typing import Optional, List, Dict, Any, Tuple

from sqlalchemy import select, and_, func, or_
from sqlalchemy.orm import Session

from app.models.paper import (
    Account,
    Order,
    Trade,
    Position,
    ReplaySession,
    INITIAL_PAPER_CASH,
    ORDER_CHARGES,
)
from app.models.price_bar import PriceBar
from app.live.parsing import IST, is_trading_window

logger = logging.getLogger(__name__)


def get_current_session_date(
    mode: str = "LIVE",
    clock: Optional[Any] = None,
    current_utc: Optional[datetime] = None,
) -> date:
    """Returns the active trading session date:
    - LIVE mode: Current calendar date in Indian Standard Time (IST).
    - REPLAY mode: Active replay date from market clock or fallback default.
    """
    mode_upper = (mode or "REPLAY").strip().upper()
    if mode_upper == "LIVE":
        now_dt = current_utc or datetime.now(timezone.utc)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        return now_dt.astimezone(IST).date()

    if clock is not None and getattr(clock, "_replay_date", None):
        return clock._replay_date

    return date(2022, 3, 10)


def get_or_create_replay_session(user_id: int, db: Session, clock: Optional[Any] = None) -> ReplaySession:
    """Retrieves or initializes a user's persisted replay session state."""
    session = db.query(ReplaySession).filter_by(user_id=user_id).first()
    if not session:
        default_date = clock._replay_date if (clock and getattr(clock, "_replay_date", None)) else date(2022, 3, 10)
        mode = clock.mode.value if (clock and getattr(clock, "mode", None)) else "REPLAY"
        cur_time = clock.current_time if clock else datetime.combine(default_date, time(9, 15))
        session = ReplaySession(
            user_id=user_id,
            mode=mode,
            replay_date=default_date,
            current_time=cur_time,
            speed=1,
        )
        db.add(session)
        db.commit()
        db.refresh(session)
    return session


def update_replay_session(
    user_id: int,
    db: Session,
    mode: Optional[str] = None,
    replay_date: Optional[date] = None,
    current_time: Optional[datetime] = None,
    speed: Optional[int] = None,
) -> ReplaySession:
    """Updates and persists the user's replay session in PostgreSQL."""
    session = get_or_create_replay_session(user_id, db)
    if mode is not None:
        session.mode = mode.strip().upper()
    if replay_date is not None:
        session.replay_date = replay_date
    if current_time is not None:
        session.current_time = current_time
    if speed is not None:
        session.speed = speed
    db.commit()
    db.refresh(session)
    return session


def is_trade_in_session(trade: Any, session_dt: date) -> bool:
    """Returns True if the trade belongs to session_dt (using session_date or IST executed_at date)."""
    t_sdate = getattr(trade, "session_date", None)
    if t_sdate is not None:
        return t_sdate == session_dt
    executed_at = getattr(trade, "executed_at", None)
    if executed_at:
        t_ist_date = executed_at.astimezone(IST).date() if executed_at.tzinfo else executed_at.date()
        return t_ist_date == session_dt
    return False


def compute_open_lots_avg_price(position: Any) -> float:
    """Computes weighted average entry price strictly from open FIFO lots when available."""
    qty = int(getattr(position, "quantity", 0) or 0)
    if qty <= 0:
        return 0.0
    lots = getattr(position, "lots", None) or []
    if lots:
        total_lot_qty = sum(int(lot.get("quantity", 0) or 0) for lot in lots)
        if total_lot_qty == qty and total_lot_qty > 0:
            total_cost = sum(float(lot.get("quantity", 0) or 0) * float(lot.get("price", 0.0) or 0.0) for lot in lots)
            return total_cost / total_lot_qty
    return float(getattr(position, "average_price", 0.0) or 0.0)


def resolve_ltp_and_status(
    symbol: str,
    mode: str,
    clock: Optional[Any],
    db: Session,
) -> Tuple[Optional[float], str]:
    """Resolves the Last Traded Price (LTP) and status for a symbol without guessing:
    - LIVE mode:
        1. Fresh live price from app.live service -> (ltp, "live").
        2. Market closed with last close -> (ltp, "last_close").
        3. No fresh quote / unavailable -> (None, "unavailable").
    - REPLAY mode:
        1. Historical bar at current clock time -> (ltp, "live").
        2. Bar unavailable -> (None, "unavailable").
    Never returns 0 or guesses prices when real price data is absent.
    """
    sym = symbol.strip().upper()
    mode_upper = (mode or "REPLAY").strip().upper()

    if mode_upper == "LIVE":
        svc = None
        market_open = is_trading_window(datetime.now(IST))
        try:
            from app.live.router import get_service
            svc = get_service()
            if svc is not None:
                if hasattr(svc, "market_is_open"):
                    market_open = bool(svc.market_is_open())
                quote = svc.get_price(sym)
                if quote and quote.get("ltp") is not None:
                    ltp_val = float(quote["ltp"])
                    is_stale = bool(quote.get("stale", False))
                    source = quote.get("source")
                    mkt_st = quote.get("market_status")
                    quote_closed = (mkt_st is not None and mkt_st != "NORMAL_OPEN")

                    if is_stale and market_open and not quote_closed:
                        # Market is open but cached quote/DB bar is stale: no fresh price
                        return None, "unavailable"
                    if quote_closed or (not market_open and source == "db"):
                        return ltp_val, "last_close"
                    if not market_open and source in ("ws", "rest"):
                        return ltp_val, "last_close"
                    return ltp_val, "live"
        except Exception as e:
            logger.debug("Live quote lookup exception for %s: %s", sym, e)

        # Fallback: check last bar in DB only if market is closed
        if not market_open:
            stmt = (
                select(PriceBar)
                .where(PriceBar.symbol == sym)
                .order_by(PriceBar.timestamp.desc())
                .limit(1)
            )
            bar = db.execute(stmt).scalar_one_or_none()
            if bar is not None and bar.close is not None:
                return float(bar.close), "last_close"

        return None, "unavailable"

    # REPLAY mode
    if clock is not None:
        try:
            quote = clock.get_current_price(sym, session=db)
            if quote is not None and getattr(quote, "close", None) is not None:
                return float(quote.close), "live"
        except Exception:
            pass

    # Fallback to direct DB bar lookup at clock time if clock available
    if clock is not None and getattr(clock, "_current_time", None):
        target_time = clock._current_time
        stmt = (
            select(PriceBar)
            .where(and_(PriceBar.symbol == sym, PriceBar.timestamp <= target_time))
            .order_by(PriceBar.timestamp.desc())
            .limit(1)
        )
        bar = db.execute(stmt).scalar_one_or_none()
        if bar is not None and bar.close is not None:
            return float(bar.close), "live"

    return None, "unavailable"


def resolve_instrument_ltp_and_status(
    symbol: str,
    instrument_key: Optional[str],
    instrument_type: Optional[str],
    mode: str,
    clock: Optional[Any],
    db: Session,
) -> Tuple[Optional[float], str]:
    """Resolves LTP and price_status for either equity ('EQ') or option ('CE'/'PE') contracts."""
    itype = (instrument_type or "EQ").strip().upper()
    if itype in ("CE", "PE") or (instrument_key and instrument_key.startswith("NSE_FO|")):
        if (mode or "REPLAY").strip().upper() != "LIVE":
            return None, "unavailable"
        try:
            from app.options.service import options_service
            quotes_res = options_service.get_ltp_quotes([instrument_key])
            q = (quotes_res.get("quotes") or {}).get(instrument_key, {})
            ltp_val = q.get("ltp")
            pstatus = q.get("price_status") or "unavailable"
            if ltp_val is not None and float(ltp_val) > 0:
                return float(ltp_val), pstatus
            return None, "unavailable"
        except Exception as exc:
            logger.debug("Option LTP lookup failed for %s: %s", instrument_key, exc)
            return None, "unavailable"

    return resolve_ltp_and_status(symbol, mode, clock, db)


def calculate_running_pnl(
    open_qty: int,
    avg_price: float,
    ltp: Optional[float]
) -> Tuple[Optional[float], Optional[float]]:
    """Calculates running P&L and percentage return on open cost.
    
    running_pnl = (ltp - avg_price) * open_qty
    running_pnl_pct = (running_pnl / (avg_price * open_qty)) * 100.0
    
    Returns (None, None) if LTP is unavailable.
    """
    if open_qty <= 0 or avg_price <= 0:
        return 0.0, 0.0

    if ltp is None:
        return None, None

    running = (ltp - avg_price) * open_qty
    cost = avg_price * open_qty
    pct = (running / cost) * 100.0 if cost > 0 else 0.0
    return round(running, 2), round(pct, 2)


def get_full_pnl(
    user_id_or_db: Any,
    db_or_user_id: Any,
    clock: Optional[Any] = None,
) -> Dict[str, Any]:
    """Computes comprehensive Single-Source-of-Truth P&L directly from PostgreSQL.
    
    Guarantees that numbers are completely identical after backend restarts and
    browser refreshes.
    
    Returns:
    {
        "account": {"cash": float, "equity": float, "starting_capital": float},
        "totals": {
            "realized": float,
            "running": float | None,
            "charges": float,
            "net_total": float,
            "day_net": float,
            "trades_today": int,
            "closed_trades": int,
            "avg_pnl_per_closed_trade": float,
        },
        "per_symbol": [
            {
                "symbol": str,
                "open_qty": int,
                "avg_price": float,
                "ltp": float | None,
                "price_status": "live" | "stale" | "unavailable" | "last_close",
                "running_pnl": float | None,
                "running_pnl_pct": float | None,
                "realized_today": float,
                "charges": float,
                "net": float,
            }
        ]
    }
    """
    if isinstance(user_id_or_db, Session) or hasattr(user_id_or_db, "query"):
        db = user_id_or_db
        user_id = int(db_or_user_id)
    else:
        user_id = int(user_id_or_db)
        db = db_or_user_id
    account = db.query(Account).filter_by(user_id=user_id).first()
    cash = float(account.cash_balance) if account else INITIAL_PAPER_CASH
    initial_cash = float(account.initial_cash) if account else INITIAL_PAPER_CASH

    # Active session mode & date
    mode = clock.mode.value if (clock and getattr(clock, "mode", None)) else "REPLAY"
    session_dt = get_current_session_date(mode, clock=clock)

    # 1. Realized gross P&L and total charges (all time)
    all_trades = db.query(Trade).filter_by(user_id=user_id).all()
    total_realized_all_time = sum(float(t.realized_pnl or 0.0) for t in all_trades)
    total_charges_all_time = sum(float(t.charges or 0.0) for t in all_trades)

    # 2. Session specific trades
    session_trades = [t for t in all_trades if is_trade_in_session(t, session_dt)]

    realized_today = sum(float(t.realized_pnl or 0.0) for t in session_trades)
    charges_today = sum(float(t.charges or 0.0) for t in session_trades)
    closed_trades_today = sum(1 for t in session_trades if t.side == "SELL")
    trades_today_count = len(session_trades)
    avg_pnl_per_closed = (realized_today / closed_trades_today) if closed_trades_today > 0 else 0.0

    # 3. Open positions & per-symbol breakdown
    open_positions = db.query(Position).filter(
        Position.user_id == user_id,
        Position.quantity > 0
    ).all()

    # Collect all relevant symbols (open positions + symbols traded today)
    symbols = set(p.symbol for p in open_positions)
    for t in session_trades:
        symbols.add(t.symbol)

    per_symbol_list: List[Dict[str, Any]] = []
    total_running_pnl = 0.0
    has_unavailable_running = False
    holdings_equity = 0.0

    for sym in sorted(symbols):
        pos = next((p for p in open_positions if p.symbol == sym), None)
        t_sample = next((t for t in session_trades if t.symbol == sym), None)
        open_qty = pos.quantity if pos else 0
        avg_price = compute_open_lots_avg_price(pos) if pos else 0.0
        ikey = getattr(pos, "instrument_key", None) or getattr(t_sample, "instrument_key", None)
        itype = getattr(pos, "instrument_type", None) or getattr(t_sample, "instrument_type", None) or "EQ"

        ltp, price_status = resolve_instrument_ltp_and_status(sym, ikey, itype, mode, clock, db)
        running, running_pct = calculate_running_pnl(open_qty, avg_price, ltp)

        if open_qty > 0:
            if running is not None:
                total_running_pnl += running
                holdings_equity += (ltp * open_qty)
            else:
                has_unavailable_running = True
                # When LTP unavailable, hold at cost basis for equity estimation
                holdings_equity += (avg_price * open_qty)

        # Symbol session metrics
        sym_trades_today = [t for t in session_trades if t.symbol == sym]
        sym_realized_today = sum(float(t.realized_pnl or 0.0) for t in sym_trades_today)
        sym_charges_today = sum(float(t.charges or 0.0) for t in sym_trades_today)

        # Net for symbol: realized + running - charges
        sym_running_val = running if running is not None else 0.0
        sym_net = sym_realized_today + sym_running_val - sym_charges_today

        per_symbol_list.append({
            "symbol": sym,
            "open_qty": open_qty,
            "avg_price": round(avg_price, 2),
            "ltp": round(ltp, 2) if ltp is not None else None,
            "price_status": price_status,
            "running_pnl": running,
            "running_pnl_pct": running_pct,
            "realized_today": round(sym_realized_today, 2),
            "charges": round(sym_charges_today, 2),
            "net": round(sym_net, 2),
        })

    # Portfolio Equity = Available Cash + Current Holdings Equity
    portfolio_equity = cash + holdings_equity

    # net_total = realized (all time) + running - charges (all time)
    net_total = total_realized_all_time + total_running_pnl - total_charges_all_time
    # day_net = realized_today + running - charges_today
    day_net = realized_today + total_running_pnl - charges_today

    return {
        "account": {
            "cash": round(cash, 2),
            "equity": round(portfolio_equity, 2),
            "starting_capital": round(initial_cash, 2),
        },
        "totals": {
            "realized": round(total_realized_all_time, 2),
            "realized_today": round(realized_today, 2),
            "running": round(total_running_pnl, 2),
            "charges": round(total_charges_all_time, 2),
            "charges_today": round(charges_today, 2),
            "net_total": round(net_total, 2),
            "day_net": round(day_net, 2),
            "trades_today": trades_today_count,
            "closed_trades": closed_trades_today,
            "avg_pnl_per_closed_trade": round(avg_pnl_per_closed, 2),
        },
        "per_symbol": per_symbol_list,
    }
