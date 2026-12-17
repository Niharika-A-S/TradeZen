"""Idempotent Option Expiry Cash-Settlement Job.

After 15:30 IST on expiry date, cash-settles open option positions at intrinsic value
using Reliance's last spot price:
- CE: max(S - K, 0)
- PE: max(K - S, 0)

Writes a Trade flagged with is_settlement=True, credits intrinsic payout to cash,
realizes FIFO P&L, and closes the position (quantity=0).
If no reliable price exists, leaves position open ("settlement pending"), never guesses.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, time, timezone
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.live.parsing import IST
from app.models.paper import (
    Account,
    Order,
    OrderSide,
    OrderStatus,
    Position,
    Trade,
)
from app.options.service import options_service, resolve_underlying, RELIANCE_SYMBOL, RELIANCE_UNDERLYING_KEY

logger = logging.getLogger(__name__)

EXPIRY_CUTOFF_TIME = time(15, 30)


def is_position_past_expiry(expiry_date: Optional[Any], now_ist: Optional[datetime] = None) -> bool:
    """Returns True if now_ist is at or after 15:30 IST on expiry_date."""
    if expiry_date is None:
        return False
    ref = now_ist or datetime.now(IST)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=IST)
    else:
        ref = ref.astimezone(IST)
    cutoff = datetime.combine(expiry_date, EXPIRY_CUTOFF_TIME, tzinfo=IST)
    return ref >= cutoff


def settle_expired_options(
    db: Optional[Session] = None,
    now_ist: Optional[datetime] = None,
    spot_price_override: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """Checks and cash-settles all open expired option positions. Idempotent."""
    ref_ist = now_ist or datetime.now(IST)
    if ref_ist.tzinfo is None:
        ref_ist = ref_ist.replace(tzinfo=IST)
    else:
        ref_ist = ref_ist.astimezone(IST)

    def _run(session: Session) -> List[Dict[str, Any]]:
        open_options = (
            session.query(Position)
            .filter(
                Position.quantity > 0,
                Position.instrument_type.in_(["CE", "PE"]),
            )
            .all()
        )
        results: List[Dict[str, Any]] = []

        for pos in open_options:
            if not is_position_past_expiry(pos.expiry, ref_ist):
                continue

            # Idempotency double-check: re-check inside session before mutating
            if pos.quantity <= 0:
                continue

            u_meta = resolve_underlying(getattr(pos, "underlying", None)) or {
                "symbol": getattr(pos, "underlying", None) or RELIANCE_SYMBOL,
                "instrument_key": RELIANCE_UNDERLYING_KEY,
            }
            spot_s = (
                float(spot_price_override)
                if spot_price_override is not None
                else options_service.get_underlying_spot_for_expiry(
                    u_meta["symbol"],
                    u_meta["instrument_key"],
                    pos.expiry,
                    db=session,
                )
            )
            if spot_s is None or spot_s <= 0:
                logger.warning(
                    "Settlement pending for position %s (user=%s, expiry=%s): no reliable spot price.",
                    pos.instrument_key or pos.symbol,
                    pos.user_id,
                    pos.expiry,
                )
                results.append({
                    "position_id": pos.id,
                    "instrument_key": pos.instrument_key,
                    "display_name": pos.display_name or pos.symbol,
                    "status": "settlement_pending",
                })
                continue

            strike_k = float(pos.strike or 0.0)
            if pos.instrument_type == "CE":
                intrinsic = round(max(spot_s - strike_k, 0.0), 4)
            else:
                intrinsic = round(max(strike_k - spot_s, 0.0), 4)

            qty = int(pos.quantity)
            lots = list(pos.lots or [])
            if lots:
                gross_pnl = sum((intrinsic - float(l["price"])) * float(l["quantity"]) for l in lots)
            else:
                gross_pnl = (intrinsic - float(pos.average_price or 0.0)) * qty

            gross_pnl = round(gross_pnl, 2)
            payout = round(intrinsic * qty, 2)

            account = session.query(Account).filter_by(user_id=pos.user_id).first()
            if account:
                account.cash_balance = round(float(account.cash_balance) + payout, 2)

            pos.cumulative_realized_pnl = round(float(pos.cumulative_realized_pnl or 0.0) + gross_pnl, 2)
            pos.quantity = 0
            pos.average_price = 0.0
            pos.lots = []

            exec_utc = ref_ist.astimezone(timezone.utc)
            lot_sz = int(getattr(pos, "lot_size", 1) or 1)
            settle_order = Order(
                user_id=pos.user_id,
                symbol=pos.symbol,
                instrument_key=pos.instrument_key,
                instrument_type=pos.instrument_type,
                underlying=pos.underlying,
                strike=pos.strike,
                expiry=pos.expiry,
                lot_size=lot_sz,
                display_name=pos.display_name or pos.symbol,
                side=OrderSide.SELL.value,
                order_type="SETTLEMENT",
                product_type=pos.product_type,
                quantity=qty,
                filled_quantity=qty,
                price=intrinsic,
                average_fill_price=intrinsic,
                charges=0.0,
                mode="LIVE",
                session_date=ref_ist.date(),
                status=OrderStatus.FILLED.value,
                created_at=exec_utc,
                filled_at=exec_utc,
            )
            session.add(settle_order)
            session.flush()

            settle_trade = Trade(
                order_id=settle_order.id,
                user_id=pos.user_id,
                symbol=pos.symbol,
                instrument_key=pos.instrument_key,
                instrument_type=pos.instrument_type,
                underlying=pos.underlying,
                strike=pos.strike,
                expiry=pos.expiry,
                lot_size=lot_sz,
                display_name=pos.display_name or pos.symbol,
                is_settlement=True,
                side=OrderSide.SELL.value,
                product_type=pos.product_type,
                quantity=qty,
                price=intrinsic,
                charges=0.0,
                mode="LIVE",
                session_date=ref_ist.date(),
                realized_pnl=gross_pnl,
                net_realized_pnl=gross_pnl,
                executed_at=exec_utc,
            )
            session.add(settle_trade)
            session.commit()

            logger.info(
                "Settled expired option %s for user=%d: qty=%d spot=%.2f strike=%.2f intrinsic=%.2f pnl=%.2f",
                pos.display_name or pos.symbol,
                pos.user_id,
                qty,
                spot_s,
                strike_k,
                intrinsic,
                gross_pnl,
            )
            results.append({
                "position_id": pos.id,
                "instrument_key": pos.instrument_key,
                "display_name": pos.display_name or pos.symbol,
                "status": "settled",
                "spot_price": spot_s,
                "settlement_price": intrinsic,
                "realized_pnl": gross_pnl,
                "trade_id": settle_trade.id,
            })
        return results

    if db is not None:
        return _run(db)
    with SessionLocal() as session:
        return _run(session)


async def run_settlement_background_loop(interval_seconds: float = 60.0) -> None:
    """Periodic background settlement task."""
    while True:
        try:
            await asyncio.to_thread(settle_expired_options)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Background option expiry settlement check failed: %s", exc)
        await asyncio.sleep(interval_seconds)
