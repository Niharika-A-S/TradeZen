"""Paper-trading brokerage engine for TradeZen.

Handles fake-money accounts, orders (MARKET with slippage, LIMIT),
position management with average pricing, charges (flat Rs 20),
realized & unrealized P&L tracking, intraday (MIS) square-off at 15:15,
and short-selling / insufficient funds prevention.
"""
from datetime import datetime, date, time, timezone
import logging
from typing import Optional, List, Dict, Any, Tuple

from sqlalchemy.orm import Session
from sqlalchemy import select, and_, func, desc, or_

from app.database import SessionLocal
from app.models.price_bar import PriceBar
from app.models.paper import (
    Account,
    Order,
    Trade,
    Position,
    ReplaySession,
    OrderSide,
    OrderType,
    ProductType,
    OrderStatus,
    INITIAL_PAPER_CASH,
    ORDER_CHARGES,
    SLIPPAGE_RATE,
)
from app.models.user import User, UserProfile
from app.clock.market_clock import MarketClock, get_price
from app.live.parsing import IST

logger = logging.getLogger(__name__)

DEFAULT_INTRADAY_CUTOFF = time(15, 15)


class PaperBroker:
    def __init__(self, clock: Optional[MarketClock] = None):
        self.clock = clock

    def set_clock(self, clock: MarketClock):
        self.clock = clock

    def get_or_create_account(self, user_id: int, db: Session) -> Account:
        """Retrieves or creates the paper trading account for a user with 10L cash."""
        account = db.query(Account).filter_by(user_id=user_id).first()
        if not account:
            account = Account(
                user_id=user_id,
                cash_balance=INITIAL_PAPER_CASH,
                initial_cash=INITIAL_PAPER_CASH
            )
            db.add(account)
            db.commit()
            db.refresh(account)
        return account

    def get_current_market_price(self, symbol: str, db: Session) -> float:
        """Retrieves current market price for symbol using market clock or latest DB bar."""
        sym = symbol.strip().upper()
        if self.clock is not None:
            quote = self.clock.get_current_price(sym, session=db)
            return float(quote.close)

        stmt = (
            select(PriceBar)
            .where(PriceBar.symbol == sym)
            .order_by(desc(PriceBar.timestamp))
            .limit(1)
        )
        bar = db.execute(stmt).scalar_one_or_none()
        if bar is not None:
            return float(bar.close)

        raise KeyError(f"No price data available for symbol '{sym}'")

    def calculate_slippage_price(self, side: str, market_price: float) -> float:
        """Applies 0.05% slippage in the unfavorable direction for MARKET orders.
        
        - BUY: pays more (+0.05%)
        - SELL: receives less (-0.05%)
        """
        if side.upper() == OrderSide.BUY.value:
            return round(market_price * (1.0 + SLIPPAGE_RATE), 2)
        else:
            return round(market_price * (1.0 - SLIPPAGE_RATE), 2)

    def place_order(
        self,
        user_id: int,
        symbol: Optional[str] = None,
        side: str = "BUY",
        order_type: str = "MARKET",
        quantity: Optional[int] = None,
        price: Optional[float] = None,
        product_type: str = "MIS",
        stop_loss: Optional[float] = None,
        apply_slippage: bool = True,
        execution_price: Optional[float] = None,
        instrument_key: Optional[str] = None,
        lots: Optional[int] = None,
        db: Optional[Session] = None
    ) -> Order:
        """Places and processes a paper order (equity 'EQ' or Reliance option 'CE'/'PE').
        
        Rejects orders that:
        - Are option orders outside LIVE mode, past expiry, closed market, or stale/missing price
        - Exceed available cash (BUY)
        - Exceed owned quantity / sell to open (SELL - no short selling)
        """
        side_norm = side.strip().upper()
        otype_norm = order_type.strip().upper()
        ptype_norm = product_type.strip().upper()
        ikey_norm = instrument_key.strip() if instrument_key else None
        is_option = bool(ikey_norm and ikey_norm.startswith("NSE_FO|"))

        def _execute(session: Session) -> Order:
            account = self.get_or_create_account(user_id, session)

            current_mode = self.clock.mode.value if self.clock else "REPLAY"
            if current_mode == "LIVE":
                session_dt = datetime.now(IST).date()
                order_created_at = datetime.now(timezone.utc)
            else:
                from app.broker.pnl import get_current_session_date
                session_dt = get_current_session_date(current_mode, clock=self.clock)
                order_created_at = self.clock.current_time if self.clock else datetime.now(timezone.utc)

            # Resolve instrument metadata
            inst_type = "EQ"
            underlying = None
            strike_val = None
            expiry_date = None
            lot_sz = 1
            display_name = None
            effective_qty = int(quantity) if quantity is not None else 0
            sym = (symbol or "").strip().upper()
            eff_ikey = ikey_norm

            if is_option:
                from app.options.service import options_service
                from app.options.settlement import is_position_past_expiry

                contract = options_service.get_contract(ikey_norm)
                if not contract:
                    # Reject cleanly with a persisted REJECTED order record
                    rej = Order(
                        user_id=user_id,
                        symbol=sym or ikey_norm,
                        instrument_key=ikey_norm,
                        instrument_type="CE",
                        side=side_norm,
                        order_type=otype_norm,
                        product_type=ptype_norm,
                        quantity=max(1, effective_qty or (int(lots or 1))),
                        price=price,
                        stop_loss=stop_loss,
                        mode=current_mode,
                        session_date=session_dt,
                        status=OrderStatus.REJECTED.value,
                        rejection_reason=f"Option contract not found for instrument key '{ikey_norm}'.",
                        created_at=order_created_at,
                    )
                    session.add(rej)
                    session.commit()
                    return rej

                inst_type = contract["instrument_type"]
                underlying = contract.get("underlying")
                strike_val = contract.get("strike")
                lot_sz = int(contract.get("lot_size") or 1)
                display_name = contract.get("display_name") or sym or ikey_norm
                sym = display_name[:80]
                if contract.get("expiry"):
                    expiry_date = datetime.strptime(str(contract["expiry"])[:10], "%Y-%m-%d").date()

                if lots is not None:
                    if int(lots) <= 0:
                        raise ValueError("Option lots must be greater than 0.")
                    effective_qty = int(lots) * lot_sz
                elif effective_qty > 0:
                    if lot_sz > 1 and effective_qty % lot_sz != 0:
                        raise ValueError(f"Option quantity {effective_qty} must be a multiple of lot_size {lot_sz}.")
                else:
                    raise ValueError("Option order requires lots > 0.")
            else:
                if not sym:
                    raise ValueError("Symbol is required for equity orders.")
                if effective_qty <= 0:
                    raise ValueError("Order quantity must be greater than 0.")
                eff_ikey = f"EQ|{sym}"
                underlying = sym
                display_name = sym

            order = Order(
                user_id=user_id,
                symbol=sym,
                instrument_key=eff_ikey,
                instrument_type=inst_type,
                underlying=underlying,
                strike=strike_val,
                expiry=expiry_date,
                lot_size=lot_sz,
                display_name=display_name,
                side=side_norm,
                order_type=otype_norm,
                product_type=ptype_norm,
                quantity=effective_qty,
                price=price,
                stop_loss=stop_loss,
                mode=current_mode,
                session_date=session_dt,
                status=OrderStatus.PENDING.value,
                created_at=order_created_at
            )
            session.add(order)
            session.flush()

            # Option-specific pre-trade gates
            option_ask: Optional[float] = None
            option_bid: Optional[float] = None
            if is_option:
                from app.options.service import options_service
                from app.options.settlement import is_position_past_expiry

                if current_mode != "LIVE":
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = "Options are available in LIVE mode only."
                    session.commit()
                    return order

                if expiry_date and is_position_past_expiry(expiry_date, datetime.now(IST)):
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = f"Contract {display_name} expired on {expiry_date.isoformat()}."
                    session.commit()
                    return order

            # Validation 1: SELL (No short selling / selling to open allowed)
            if side_norm == OrderSide.SELL.value:
                pos = (
                    session.query(Position)
                    .filter_by(user_id=user_id, instrument_key=eff_ikey, product_type=ptype_norm)
                    .first()
                )
                if pos is None and not is_option:
                    pos = (
                        session.query(Position)
                        .filter_by(user_id=user_id, symbol=sym, product_type=ptype_norm)
                        .first()
                    )
                owned_qty = pos.quantity if pos else 0
                if is_option and owned_qty <= 0:
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = "Selling to open is not allowed for options (long-only: buy to open, sell only to close)."
                    session.commit()
                    logger.warning("Order %d rejected: %s", order.id, order.rejection_reason)
                    return order
                if owned_qty < effective_qty:
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = f"No short selling allowed: owned {owned_qty}, requested {effective_qty}"
                    session.commit()
                    logger.warning("Order %d rejected: %s", order.id, order.rejection_reason)
                    return order

            # Determine market price / bid / ask to evaluate
            if execution_price is not None:
                current_price = execution_price
            elif is_option:
                q = options_service.get_leg_quote_from_chain_or_ltp(
                    eff_ikey,
                    expiry_hint=expiry_date.isoformat() if expiry_date else None,
                )
                if not q.get("market_open"):
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = "Market is closed. Options trading is open only during market hours."
                    session.commit()
                    return order
                if q.get("price_status") != "live":
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = q.get("detail") or f"Option price is stale or unavailable for {display_name}."
                    session.commit()
                    return order
                option_ask = q.get("ask_price")
                option_bid = q.get("bid_price")
                ltp_opt = q.get("ltp")
                if ltp_opt is None or float(ltp_opt) <= 0:
                    if side_norm == OrderSide.BUY.value and option_ask and float(option_ask) > 0:
                        ltp_opt = float(option_ask)
                    elif side_norm == OrderSide.SELL.value and option_bid and float(option_bid) > 0:
                        ltp_opt = float(option_bid)
                    else:
                        order.status = OrderStatus.REJECTED.value
                        order.rejection_reason = f"Option price missing or unavailable for {display_name}."
                        session.commit()
                        return order
                current_price = float(ltp_opt)
            else:
                try:
                    current_price = self.get_current_market_price(sym, session)
                except Exception as e:
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = f"Price lookup failed: {str(e)}"
                    session.commit()
                    return order

            # Determine fill price
            if otype_norm == OrderType.MARKET.value:
                if execution_price is not None:
                    fill_price = execution_price
                elif is_option and side_norm == OrderSide.BUY.value and option_ask is not None and float(option_ask) > 0:
                    fill_price = round(float(option_ask), 2)
                elif is_option and side_norm == OrderSide.SELL.value and option_bid is not None and float(option_bid) > 0:
                    fill_price = round(float(option_bid), 2)
                elif apply_slippage:
                    fill_price = self.calculate_slippage_price(side_norm, current_price)
                else:
                    fill_price = current_price
                should_fill = True
            elif otype_norm == OrderType.LIMIT.value:
                if execution_price is not None:
                    fill_price = execution_price
                    should_fill = True
                else:
                    if side_norm == OrderSide.BUY.value and current_price <= price:
                        fill_price = price
                        should_fill = True
                    elif side_norm == OrderSide.SELL.value and current_price >= price:
                        fill_price = price
                        should_fill = True
                    else:
                        should_fill = False
            else:
                order.status = OrderStatus.REJECTED.value
                order.rejection_reason = f"Unknown order type: {otype_norm}"
                session.commit()
                return order

            # Validation 2: BUY (Check available cash)
            if should_fill and side_norm == OrderSide.BUY.value:
                required_funds = (effective_qty * fill_price) + ORDER_CHARGES
                if account.cash_balance < required_funds:
                    order.status = OrderStatus.REJECTED.value
                    order.rejection_reason = (
                        f"Insufficient funds: required Rs {required_funds:,.2f}, "
                        f"available Rs {account.cash_balance:,.2f}"
                    )
                    session.commit()
                    logger.warning("Order %d rejected: %s", order.id, order.rejection_reason)
                    return order

            if should_fill:
                self._fill_order(order, fill_price, account, session)
            else:
                session.commit()

            return order

        if db is not None:
            return _execute(db)
        with SessionLocal() as session:
            res = _execute(session)
            session.expunge_all()
            return res

    def _fill_order(self, order: Order, fill_price: float, account: Account, db: Session):
        """Executes fill logic, position adjustments, trade record, and cash balance updates."""
        user_id = order.user_id
        symbol = order.symbol
        quantity = order.quantity
        side = order.side
        product_type = order.product_type
        charges = ORDER_CHARGES
        mode_val = getattr(order, "mode", None) or (self.clock.mode.value if self.clock else "REPLAY")
        if mode_val == "LIVE":
            exec_time = datetime.now(timezone.utc)
        else:
            exec_time = self.clock.current_time if self.clock else datetime.now(timezone.utc)

        eff_ikey = getattr(order, "instrument_key", None) or f"EQ|{symbol}"
        position = (
            db.query(Position)
            .filter_by(user_id=user_id, instrument_key=eff_ikey, product_type=product_type)
            .first()
        )
        if not position and getattr(order, "instrument_type", "EQ") == "EQ":
            position = (
                db.query(Position)
                .filter_by(user_id=user_id, symbol=symbol, product_type=product_type)
                .first()
            )
            if position and not position.instrument_key:
                position.instrument_key = eff_ikey

        if not position:
            position = Position(
                user_id=user_id,
                symbol=symbol,
                instrument_key=eff_ikey,
                instrument_type=getattr(order, "instrument_type", "EQ") or "EQ",
                underlying=getattr(order, "underlying", None) or symbol,
                strike=getattr(order, "strike", None),
                expiry=getattr(order, "expiry", None),
                lot_size=getattr(order, "lot_size", 1) or 1,
                display_name=getattr(order, "display_name", None) or symbol,
                product_type=product_type,
                quantity=0,
                average_price=0.0,
                cumulative_realized_pnl=0.0
            )
            db.add(position)
            db.flush()

        gross_realized_pnl = 0.0
        net_realized_pnl = -charges

        if side == OrderSide.BUY.value:
            # Append lot for FIFO realized P&L matching
            lots = list(position.lots or [])
            lots.append({"quantity": quantity, "price": fill_price, "charges": charges})
            position.lots = lots

            total_cost = (quantity * fill_price) + charges
            account.cash_balance -= total_cost

            # Update average price: (old_qty * old_avg + new_qty * fill_price) / total_qty
            if position.quantity > 0:
                new_avg = ((position.quantity * position.average_price) + (quantity * fill_price)) / (position.quantity + quantity)
                position.average_price = round(new_avg, 4)
                position.quantity += quantity
            else:
                position.quantity = quantity
                position.average_price = round(fill_price, 4)

        elif side == OrderSide.SELL.value:
            # FIFO lot matching for realized P&L
            lots = list(position.lots or [])
            remaining_to_sell = quantity
            gross_realized_pnl = 0.0
            matched_entry_charges = 0.0
            updated_lots = []

            for lot in lots:
                if remaining_to_sell > 0:
                    lot_qty = lot["quantity"]
                    lot_price = lot["price"]
                    lot_charges = lot.get("charges", ORDER_CHARGES)
                    matched_qty = min(remaining_to_sell, lot_qty)
                    gross_realized_pnl += (fill_price - lot_price) * matched_qty
                    if lot_qty > 0:
                        matched_entry_charges += (matched_qty / lot_qty) * lot_charges
                    remaining_to_sell -= matched_qty
                    leftover_qty = lot_qty - matched_qty
                    if leftover_qty > 0:
                        leftover_charges = lot_charges - ((matched_qty / lot_qty) * lot_charges)
                        updated_lots.append({"quantity": leftover_qty, "price": lot_price, "charges": leftover_charges})
                else:
                    updated_lots.append(lot)

            # Fallback if lots were empty
            if not lots and position.quantity > 0:
                gross_realized_pnl = (fill_price - position.average_price) * quantity
                matched_entry_charges = ORDER_CHARGES

            position.lots = updated_lots
            net_realized_pnl = gross_realized_pnl - charges
            round_trip_realized_pnl = gross_realized_pnl - (matched_entry_charges + charges)
            cash_received = (fill_price * quantity) - charges
            account.cash_balance += cash_received

            position.quantity -= quantity
            position.cumulative_realized_pnl += gross_realized_pnl
            if position.quantity == 0:
                position.average_price = 0.0
                position.lots = []
            elif updated_lots and position.quantity > 0:
                total_open_cost = sum(lot["quantity"] * lot["price"] for lot in updated_lots)
                position.average_price = round(total_open_cost / position.quantity, 4)

        # Mark order filled
        order.status = OrderStatus.FILLED.value
        order.filled_quantity = quantity
        order.average_fill_price = fill_price
        order.charges = charges
        order.filled_at = exec_time

        # Create trade record
        trade = Trade(
            order_id=order.id,
            user_id=user_id,
            symbol=symbol,
            instrument_key=eff_ikey,
            instrument_type=getattr(order, "instrument_type", "EQ") or "EQ",
            underlying=getattr(order, "underlying", None) or symbol,
            strike=getattr(order, "strike", None),
            expiry=getattr(order, "expiry", None),
            lot_size=getattr(order, "lot_size", 1) or 1,
            display_name=getattr(order, "display_name", None) or symbol,
            is_settlement=False,
            side=side,
            product_type=product_type,
            quantity=quantity,
            price=fill_price,
            charges=charges,
            mode=getattr(order, "mode", "REPLAY"),
            session_date=getattr(order, "session_date", None),
            realized_pnl=gross_realized_pnl,
            net_realized_pnl=net_realized_pnl,
            executed_at=exec_time
        )
        db.add(trade)
        db.commit()
        db.refresh(order)
        logger.info("Order %d FILLED: %s %d %s @ %.2f (Gross PnL: %.2f)", order.id, side, quantity, symbol, fill_price, gross_realized_pnl)

        # Attach real-time execution feedback for this order
        order.this_order_realized_pnl = gross_realized_pnl if side == OrderSide.SELL.value else 0.0
        order.this_order_net_realized_pnl = net_realized_pnl if side == OrderSide.SELL.value else 0.0
        order.round_trip_realized_pnl = round_trip_realized_pnl if side == OrderSide.SELL.value else 0.0
        order.created_trade = trade.to_dict()
        order.updated_position = self.build_position_dict(position, db)

        # Trigger rule engine detectors and persist any generated alerts
        from app.rules.rule_engine import evaluate_and_persist_alerts
        alerts = evaluate_and_persist_alerts(trade, order, user_id, db, clock=self.clock)
        order.generated_alerts = alerts

    def cancel_order(self, order_id: int, user_id: int, db: Session) -> Order:
        """Cancels a pending order."""
        order = db.query(Order).filter_by(id=order_id, user_id=user_id).first()
        if not order:
            raise KeyError(f"Order #{order_id} not found.")

        if order.status != OrderStatus.PENDING.value:
            raise ValueError(f"Cannot cancel order with status '{order.status}'. Only PENDING orders can be cancelled.")

        order.status = OrderStatus.CANCELLED.value
        order.cancelled_at = self.clock.current_time if self.clock else datetime.now(timezone.utc)
        db.commit()
        db.refresh(order)
        return order

    def process_pending_orders(self, db: Session) -> List[Order]:
        """Scans and fills pending limit orders if current market price meets condition."""
        pending_orders = db.query(Order).filter_by(status=OrderStatus.PENDING.value).all()
        filled = []
        for order in pending_orders:
            try:
                cur_price = self.get_current_market_price(order.symbol, db)
            except Exception:
                continue

            should_fill = False
            if order.side == OrderSide.BUY.value and cur_price <= order.price:
                should_fill = True
            elif order.side == OrderSide.SELL.value and cur_price >= order.price:
                should_fill = True

            if should_fill:
                account = self.get_or_create_account(order.user_id, db)
                self._fill_order(order, order.price, account, db)
                filled.append(order)

        return filled

    def auto_square_off_intraday(
        self,
        user_id: Optional[int] = None,
        cutoff_time: Optional[time] = None,
        db: Optional[Session] = None
    ) -> List[Order]:
        """Automatically squares off all open MIS positions at or after cutoff time (default 15:15)."""
        cutoff = cutoff_time or DEFAULT_INTRADAY_CUTOFF
        cur_dt = self.clock.current_time if self.clock else datetime.now()

        # Check user profile rule if available
        def _check_and_square(session: Session) -> List[Order]:
            query = session.query(Position).filter(
                Position.product_type == ProductType.MIS.value,
                Position.quantity > 0,
                Position.instrument_type == "EQ",
            )
            if user_id is not None:
                query = query.filter(Position.user_id == user_id)

            open_mis = query.all()
            squared_orders = []

            for pos in open_mis:
                # Check user profile cutoff if configured
                user_cutoff = cutoff
                profile = session.query(UserProfile).filter_by(user_id=pos.user_id).first()
                if profile and profile.rules_json and "intraday_cutoff_time" in profile.rules_json:
                    try:
                        h, m = map(int, profile.rules_json["intraday_cutoff_time"].split(":"))
                        user_cutoff = time(h, m)
                    except Exception:
                        pass

                if cur_dt.time() >= user_cutoff:
                    logger.info("Auto-squaring off MIS position: %s %d units for user %d", pos.symbol, pos.quantity, pos.user_id)
                    order = self.place_order(
                        user_id=pos.user_id,
                        symbol=pos.symbol,
                        side=OrderSide.SELL.value,
                        order_type=OrderType.MARKET.value,
                        quantity=pos.quantity,
                        product_type=ProductType.MIS.value,
                        apply_slippage=True,
                        db=session
                    )
                    squared_orders.append(order)

            return squared_orders

        if db is not None:
            return _check_and_square(db)
        with SessionLocal() as session:
            return _check_and_square(session)

    def build_position_dict(
        self,
        position: Position,
        session: Session,
        session_dt: Optional[date] = None,
        today_trades: Optional[List[Trade]] = None,
    ) -> Dict[str, Any]:
        """Builds the canonical position payload shared by GET /paper/positions and POST /paper/orders."""
        from app.broker.pnl import (
            resolve_instrument_ltp_and_status,
            calculate_running_pnl,
            get_current_session_date,
            is_trade_in_session,
            compute_open_lots_avg_price,
        )

        mode = self.clock.mode.value if self.clock else "REPLAY"
        if session_dt is None:
            session_dt = get_current_session_date(mode, clock=self.clock)

        if today_trades is None:
            user_trades = session.query(Trade).filter(Trade.user_id == position.user_id).all()
            today_trades = [t for t in user_trades if is_trade_in_session(t, session_dt)]

        qty = int(position.quantity or 0)
        avg_price_exact = compute_open_lots_avg_price(position)
        ikey = getattr(position, "instrument_key", None) or f"EQ|{position.symbol}"
        itype = getattr(position, "instrument_type", "EQ") or "EQ"
        lot_sz = int(getattr(position, "lot_size", 1) or 1)
        display_name = getattr(position, "display_name", None) or position.symbol

        ltp, price_status = resolve_instrument_ltp_and_status(
            position.symbol, ikey, itype, mode, self.clock, session
        )
        running_pnl, running_pnl_pct = calculate_running_pnl(qty, avg_price_exact, ltp)

        settlement_status = None
        days_to_expiry = None
        if itype in ("CE", "PE") and getattr(position, "expiry", None):
            days_to_expiry = max(0, (position.expiry - datetime.now(IST).date()).days)
            from app.options.settlement import is_position_past_expiry
            if qty > 0 and is_position_past_expiry(position.expiry):
                settlement_status = "settlement_pending"
                if price_status == "unavailable":
                    price_status = "settlement_pending"

        sym_trades = [
            t for t in today_trades
            if (getattr(t, "instrument_key", None) and t.instrument_key == ikey) or t.symbol == position.symbol
        ]
        realized_today = sum(float(t.realized_pnl or 0.0) for t in sym_trades)
        charges_today = sum(float(t.charges or 0.0) for t in sym_trades)
        net = realized_today + (running_pnl if running_pnl is not None else 0.0) - charges_today

        avg_rounded = round(avg_price_exact, 2)
        ltp_rounded = round(ltp, 2) if ltp is not None else None
        lots_count = (qty // lot_sz) if lot_sz > 1 else qty

        return {
            "position_id": position.id,
            "user_id": position.user_id,
            "symbol": position.symbol,
            "instrument_key": ikey,
            "instrument_type": itype,
            "underlying": getattr(position, "underlying", None) or position.symbol,
            "strike": getattr(position, "strike", None),
            "expiry": position.expiry.isoformat() if getattr(position, "expiry", None) else None,
            "lot_size": lot_sz,
            "lots": lots_count,
            "display_name": display_name,
            "days_to_expiry": days_to_expiry,
            "settlement_status": settlement_status,
            "product_type": position.product_type,
            "qty": qty,
            "quantity": qty,
            "avg_price": avg_rounded,
            "average_price": avg_rounded,
            "current_price": ltp_rounded,
            "ltp": ltp_rounded,
            "price_status": price_status,
            "running_pnl": running_pnl,
            "unrealized_pnl": running_pnl,  # backward-compat alias
            "running_pnl_pct": running_pnl_pct,
            "realized_today": round(realized_today, 2),
            "realized_pnl": round(float(position.cumulative_realized_pnl or 0.0), 2),
            "charges": round(charges_today, 2),
            "net": round(net, 2),
            "updated_at": position.updated_at.isoformat() if position.updated_at else None,
        }

    def get_positions(
        self,
        user_id: int,
        open_only: bool = True,
        include_pnl: bool = True,
        db: Optional[Session] = None,
    ) -> List[Dict[str, Any]]:
        """Retrieves user positions with current price, status, running P&L, and day metrics."""
        def _get(session: Session) -> List[Dict[str, Any]]:
            from app.broker.pnl import get_current_session_date, is_trade_in_session
            mode = self.clock.mode.value if self.clock else "REPLAY"
            session_dt = get_current_session_date(mode, clock=self.clock)

            query = session.query(Position).filter_by(user_id=user_id)
            if open_only:
                query = query.filter(Position.quantity > 0)
            positions = query.order_by(desc(Position.updated_at), desc(Position.id)).all()

            user_trades = session.query(Trade).filter(Trade.user_id == user_id).all()
            today_trades = [t for t in user_trades if is_trade_in_session(t, session_dt)]

            return [
                self.build_position_dict(p, session, session_dt=session_dt, today_trades=today_trades)
                for p in positions
            ]

        if db is not None:
            return _get(db)
        with SessionLocal() as session:
            return _get(session)

    def get_account_summary(self, user_id: int, db: Optional[Session] = None) -> Dict[str, Any]:
        """Calculates cash balance, realized P&L, running P&L, and total portfolio value via Single Source of Truth."""
        def _summary(session: Session) -> Dict[str, Any]:
            from app.broker.pnl import get_full_pnl
            pnl_data = get_full_pnl(user_id, session, clock=self.clock)
            account = pnl_data["account"]
            totals = pnl_data["totals"]
            open_count = sum(1 for p in pnl_data["per_symbol"] if p["open_qty"] > 0)

            return {
                "user_id": user_id,
                "cash_balance": account["cash"],
                "initial_cash": account["starting_capital"],
                "holdings_value": round(account["equity"] - account["cash"], 2),
                "portfolio_value": account["equity"],
                "equity": account["equity"],
                "realized_pnl": totals["realized"],
                "net_realized_pnl": totals["net_total"],
                "total_charges": totals["charges"],
                "unrealized_pnl": totals["running"] if totals["running"] is not None else 0.0,
                "running_pnl": totals["running"],
                "day_net_pnl": totals["day_net"],
                "open_positions_count": open_count,
            }

        if db is not None:
            return _summary(db)
        with SessionLocal() as session:
            return _summary(session)

    def get_trades(
        self,
        user_id: int,
        symbol: Optional[str] = None,
        session_only: bool = True,
        db: Optional[Session] = None
    ) -> List[Dict[str, Any]]:
        """Retrieves trade execution history for the current session (or all history)."""
        def _get(session: Session) -> List[Dict[str, Any]]:
            from app.broker.pnl import get_current_session_date
            mode = self.clock.mode.value if self.clock else "REPLAY"
            session_dt = get_current_session_date(mode, clock=self.clock)

            query = session.query(Trade).filter_by(user_id=user_id)
            if symbol:
                query = query.filter_by(symbol=symbol.strip().upper())

            if session_only:
                trades_all = query.order_by(Trade.executed_at.desc()).all()
                filtered = []
                for t in trades_all:
                    if t.session_date is not None:
                        if t.session_date == session_dt:
                            filtered.append(t)
                    elif t.executed_at:
                        t_dt = t.executed_at
                        t_date = t_dt.astimezone(IST).date() if t_dt.tzinfo else t_dt.date()
                        if t_date == session_dt:
                            filtered.append(t)
                return [t.to_dict() for t in filtered]

            return [t.to_dict() for t in query.order_by(Trade.executed_at.desc()).all()]

        if db is not None:
            return _get(db)
        with SessionLocal() as session:
            return _get(session)

    def reset_account(self, user_id: int, db: Session) -> Dict[str, Any]:
        """Explicitly resets the paper trading account: restores cash to initial 10L, clears open positions and trades."""
        account = self.get_or_create_account(user_id, db)
        account.cash_balance = INITIAL_PAPER_CASH
        account.initial_cash = INITIAL_PAPER_CASH

        # Delete open positions, orders, trades
        db.query(Position).filter_by(user_id=user_id).delete()
        db.query(Trade).filter_by(user_id=user_id).delete()
        db.query(Order).filter_by(user_id=user_id).delete()

        # Reset replay session to default
        rep = db.query(ReplaySession).filter_by(user_id=user_id).first()
        if rep:
            rep.mode = "REPLAY"
            rep.replay_date = date(2022, 3, 10)
            rep.current_time = datetime.combine(date(2022, 3, 10), time(9, 15))
            rep.speed = 1

        db.commit()
        db.refresh(account)
        logger.info("Paper trading account for user %d explicitly reset.", user_id)
        return account.to_dict()
