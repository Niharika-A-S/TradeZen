import { useCallback, useSyncExternalStore } from 'react';
import { api } from './api';

// Initial state
const initialState = {
  account: null, // { cash, equity, starting_capital }
  totals: null,  // { realized, running, charges, net_total, day_net, trades_today, closed_trades, avg_pnl_per_closed_trade }
  perSymbol: [],
  positions: [],
  trades: [],
  isLoading: false,
  hasLoaded: false,
  error: null,
  lastOrderToast: null, // { orderId, side, symbol, quantity, fillPrice, newAvgPrice, charges, isSell, realizedPnl, netRealizedPnl }
};

let state = { ...initialState };
const listeners = new Set();

function emitChange() {
  for (const listener of listeners) {
    try {
      listener();
    } catch (e) {
      console.warn('Listener error:', e);
    }
  }
}

export const paperStore = {
  getState() {
    return state;
  },

  subscribe(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },

  setLastOrderToast(toast) {
    state = { ...state, lastOrderToast: toast };
    emitChange();
  },

  clearLastOrderToast() {
    state = { ...state, lastOrderToast: null };
    emitChange();
  },

  clear() {
    state = { ...initialState };
    emitChange();
  },

  async fetchAll(userId = null) {
    state = {
      ...state,
      isLoading: !state.hasLoaded ? true : state.isLoading,
      error: null,
    };
    emitChange();

    try {
      const [pnlData, positions, trades] = await Promise.all([
        api.getPnl(userId),
        api.getPositions(userId, true),
        api.getTrades(userId, null, true),
      ]);

      state = {
        ...state,
        account: pnlData?.account || null,
        totals: pnlData?.totals || null,
        perSymbol: Array.isArray(pnlData?.per_symbol) ? pnlData.per_symbol : [],
        positions: Array.isArray(positions) ? positions : [],
        trades: Array.isArray(trades) ? trades : [],
        isLoading: false,
        hasLoaded: true,
        error: null,
      };
      emitChange();
      return state;
    } catch (err) {
      console.error('Failed to fetch paper trading data:', err);
      state = {
        ...state,
        isLoading: false,
        error: err.message || 'Failed to load paper trading data',
      };
      emitChange();
      throw err;
    }
  },

  handleOrderResult(orderResponse, userId = null) {
    if (!orderResponse) return;
    const order = orderResponse.order || orderResponse;
    const position = orderResponse.position;
    const realizedPnl = orderResponse.realized_pnl ?? 0;
    const netRealizedPnl = orderResponse.net_realized_pnl ?? (realizedPnl - (order?.charges ?? 20));
    const totals = orderResponse.totals;
    const account = orderResponse.account;

    const fillPrice = order?.average_fill_price || order?.price || 0;
    const side = order?.side || 'BUY';
    const symbol = order?.symbol || position?.symbol || '';
    const quantity = order?.filled_quantity || order?.quantity || 0;
    const newAvg = position?.avg_price ?? position?.average_price ?? 0;
    const charges = order?.charges ?? 20;

    // Build toast notification payload
    const toast = {
      orderId: order?.order_id || order?.id,
      side,
      symbol,
      quantity,
      fillPrice,
      newAvgPrice: newAvg,
      charges,
      isSell: side === 'SELL',
      realizedPnl,
      netRealizedPnl,
    };

    // Update positions immediately from canonical orderResponse.position (same shape as GET /paper/positions)
    let updatedPositions = [...state.positions];
    const posQty = position?.qty ?? position?.quantity ?? 0;
    const posProductType = position?.product_type || order?.product_type;
    const posIkey = position?.instrument_key || order?.instrument_key;
    const matchesPosition = (p) => {
      if (posIkey && p.instrument_key) {
        return p.instrument_key === posIkey && (!p.product_type || !posProductType || p.product_type === posProductType);
      }
      return p.symbol === symbol && (!p.product_type || !posProductType || p.product_type === posProductType);
    };

    if (position && posQty > 0) {
      const idx = updatedPositions.findIndex(matchesPosition);
      const existing = idx >= 0 ? updatedPositions[idx] : {};
      const ltp = position.ltp !== undefined ? position.ltp : existing.ltp ?? null;
      const avg = position.avg_price ?? position.average_price ?? 0;
      const priceStatus = position.price_status || (ltp !== null && ltp !== undefined ? 'live' : 'unavailable');
      const running =
        position.running_pnl !== undefined
          ? position.running_pnl
          : ltp !== null && ltp !== undefined
            ? Number(((ltp - avg) * posQty).toFixed(2))
            : null;
      const cost = avg * posQty;
      const runningPct =
        position.running_pnl_pct !== undefined
          ? position.running_pnl_pct
          : running !== null && cost > 0
            ? Number(((running / cost) * 100).toFixed(2))
            : null;
      const realizedToday = position.realized_today ?? existing.realized_today ?? 0;
      const posCharges = position.charges ?? existing.charges ?? 0;
      const net =
        position.net !== undefined
          ? position.net
          : Number((realizedToday + (running ?? 0) - posCharges).toFixed(2));

      const updatedPos = {
        ...existing,
        ...position,
        symbol,
        qty: posQty,
        quantity: posQty,
        avg_price: avg,
        average_price: avg,
        ltp,
        current_price: ltp,
        price_status: priceStatus,
        running_pnl: running,
        unrealized_pnl: running,
        running_pnl_pct: runningPct,
        realized_today: realizedToday,
        charges: posCharges,
        net,
      };
      if (idx >= 0) {
        updatedPositions[idx] = updatedPos;
      } else {
        updatedPositions = [updatedPos, ...updatedPositions];
      }
    } else if (side === 'SELL' && position && posQty === 0) {
      // Full sell: row leaves Open Positions, final P&L stays in Today's Trades
      updatedPositions = updatedPositions.filter((p) => !matchesPosition(p));
    }

    // Update Today's Trades immediately when filled
    let updatedTrades = [...state.trades];
    const createdTrade = orderResponse.trade;
    if (createdTrade && createdTrade.trade_id) {
      const alreadyExists = updatedTrades.some((t) => (t.trade_id || t.id) === createdTrade.trade_id);
      if (!alreadyExists) {
        updatedTrades = [createdTrade, ...updatedTrades];
      }
    }

    state = {
      ...state,
      account: account || state.account,
      totals: totals || state.totals,
      positions: updatedPositions,
      trades: updatedTrades,
      lastOrderToast: toast,
    };
    emitChange();

    // Re-fetch in background to ensure 100% sync across account, totals, positions, and trades
    paperStore.fetchAll(userId).catch(console.warn);
  },

  updateLivePrices(livePrices) {
    if (!livePrices || Object.keys(livePrices).length === 0) return;
    if (!state.positions || state.positions.length === 0) return;

    let hasChanges = false;
    let runningSum = 0;
    let holdingsEquity = 0;

    const updatedPositions = state.positions.map((pos) => {
      // Equity live price updates apply to EQ positions; options use updateOptionQuotes()
      if (pos.instrument_type === 'CE' || pos.instrument_type === 'PE') {
        const qty = pos.qty ?? pos.quantity ?? 0;
        const avg = pos.avg_price ?? pos.average_price ?? 0;
        if (pos.running_pnl !== null && pos.running_pnl !== undefined) {
          runningSum += pos.running_pnl;
        }
        holdingsEquity += (pos.ltp !== null && pos.ltp !== undefined ? Number(pos.ltp) : avg) * qty;
        return pos;
      }
      const live = livePrices[pos.symbol];
      const qty = pos.qty ?? pos.quantity ?? 0;
      const avg = pos.avg_price ?? pos.average_price ?? 0;
      const realizedToday = pos.realized_today ?? 0;
      const charges = pos.charges ?? 0;

      if (!live || !live.ok || live.ltp === null || live.ltp === undefined) {
        // Keep last_close if market is closed and we already have a closing price
        if (live?.reason === 'market_closed' && pos.price_status === 'last_close' && pos.ltp !== null && pos.ltp !== undefined) {
          if (pos.running_pnl !== null && pos.running_pnl !== undefined) {
            runningSum += pos.running_pnl;
          }
          holdingsEquity += Number(pos.ltp) * qty;
          return pos;
        }
        holdingsEquity += avg * qty;
        const unavailableNet = Number((realizedToday - charges).toFixed(2));
        if (pos.ltp !== null || pos.running_pnl !== null || pos.price_status !== 'unavailable' || pos.net !== unavailableNet) {
          hasChanges = true;
        }
        return {
          ...pos,
          ltp: null,
          current_price: null,
          price_status: 'unavailable',
          running_pnl: null,
          unrealized_pnl: null,
          running_pnl_pct: null,
          net: unavailableNet,
        };
      }

      const isMarketClosed = Boolean(live.market_status && live.market_status !== 'NORMAL_OPEN');
      if (live.stale && !isMarketClosed) {
        holdingsEquity += avg * qty;
        const unavailableNet = Number((realizedToday - charges).toFixed(2));
        if (pos.ltp !== null || pos.running_pnl !== null || pos.price_status !== 'unavailable' || pos.net !== unavailableNet) {
          hasChanges = true;
        }
        return {
          ...pos,
          ltp: null,
          current_price: null,
          price_status: 'unavailable',
          running_pnl: null,
          unrealized_pnl: null,
          running_pnl_pct: null,
          net: unavailableNet,
        };
      }

      const ltp = Number(Number(live.ltp).toFixed(2));
      const priceStatus = isMarketClosed || live.source === 'db' ? 'last_close' : 'live';
      const running = Number(((ltp - avg) * qty).toFixed(2));
      const cost = avg * qty;
      const runningPct = cost > 0 ? Number(((running / cost) * 100).toFixed(2)) : 0;
      const net = Number((realizedToday + running - charges).toFixed(2));

      runningSum += running;
      holdingsEquity += ltp * qty;

      if (
        pos.ltp !== ltp ||
        pos.running_pnl !== running ||
        pos.net !== net ||
        pos.price_status !== priceStatus
      ) {
        hasChanges = true;
      }

      return {
        ...pos,
        ltp,
        current_price: ltp,
        price_status: priceStatus,
        running_pnl: running,
        unrealized_pnl: running,
        running_pnl_pct: runningPct,
        net,
      };
    });

    if (hasChanges) {
      const roundedRunningSum = Number(runningSum.toFixed(2));
      const newTotals = state.totals
        ? {
            ...state.totals,
            running: roundedRunningSum,
            net_total: Number(((state.totals.realized || 0) + roundedRunningSum - (state.totals.charges || 0)).toFixed(2)),
            day_net: Number(((state.totals.realized_today ?? state.totals.realized ?? 0) + roundedRunningSum - (state.totals.charges_today ?? state.totals.charges ?? 0)).toFixed(2)),
          }
        : null;
      const newAccount = state.account
        ? {
            ...state.account,
            equity: Number(((state.account.cash || 0) + holdingsEquity).toFixed(2)),
          }
        : null;

      state = {
        ...state,
        account: newAccount || state.account,
        positions: updatedPositions,
        totals: newTotals || state.totals,
      };
      emitChange();
    }
  },

  updateOptionQuotes(quotesMap) {
    if (!quotesMap || Object.keys(quotesMap).length === 0) return;
    if (!state.positions || state.positions.length === 0) return;

    let hasChanges = false;
    let runningSum = 0;
    let holdingsEquity = 0;

    const updatedPositions = state.positions.map((pos) => {
      const isOption = pos.instrument_type === 'CE' || pos.instrument_type === 'PE';
      const qty = pos.qty ?? pos.quantity ?? 0;
      const avg = pos.avg_price ?? pos.average_price ?? 0;

      if (!isOption) {
        if (pos.running_pnl !== null && pos.running_pnl !== undefined) {
          runningSum += pos.running_pnl;
        }
        holdingsEquity += (pos.ltp !== null && pos.ltp !== undefined ? Number(pos.ltp) : avg) * qty;
        return pos;
      }

      const q = quotesMap[pos.instrument_key];
      const realizedToday = pos.realized_today ?? 0;
      const charges = pos.charges ?? 0;

      if (!q || q.ltp === null || q.ltp === undefined) {
        holdingsEquity += avg * qty;
        const pStatus = pos.settlement_status === 'settlement_pending' ? 'settlement_pending' : 'unavailable';
        const unavailNet = Number((realizedToday - charges).toFixed(2));
        if (pos.ltp !== null || pos.running_pnl !== null || pos.price_status !== pStatus || pos.net !== unavailNet) {
          hasChanges = true;
        }
        return {
          ...pos,
          ltp: null,
          current_price: null,
          price_status: pStatus,
          running_pnl: null,
          unrealized_pnl: null,
          running_pnl_pct: null,
          net: unavailNet,
        };
      }

      const ltp = Number(Number(q.ltp).toFixed(2));
      const priceStatus = q.price_status || 'live';
      const running = Number(((ltp - avg) * qty).toFixed(2));
      const cost = avg * qty;
      const runningPct = cost > 0 ? Number(((running / cost) * 100).toFixed(2)) : 0;
      const net = Number((realizedToday + running - charges).toFixed(2));

      runningSum += running;
      holdingsEquity += ltp * qty;

      if (pos.ltp !== ltp || pos.running_pnl !== running || pos.net !== net || pos.price_status !== priceStatus) {
        hasChanges = true;
      }

      return {
        ...pos,
        ltp,
        current_price: ltp,
        price_status: priceStatus,
        running_pnl: running,
        unrealized_pnl: running,
        running_pnl_pct: runningPct,
        net,
      };
    });

    if (hasChanges) {
      const roundedRunningSum = Number(runningSum.toFixed(2));
      const newTotals = state.totals
        ? {
            ...state.totals,
            running: roundedRunningSum,
            net_total: Number(((state.totals.realized || 0) + roundedRunningSum - (state.totals.charges || 0)).toFixed(2)),
            day_net: Number(((state.totals.realized_today ?? state.totals.realized ?? 0) + roundedRunningSum - (state.totals.charges_today ?? state.totals.charges ?? 0)).toFixed(2)),
          }
        : null;
      const newAccount = state.account
        ? {
            ...state.account,
            equity: Number(((state.account.cash || 0) + holdingsEquity).toFixed(2)),
          }
        : null;

      state = {
        ...state,
        account: newAccount || state.account,
        positions: updatedPositions,
        totals: newTotals || state.totals,
      };
      emitChange();
    }
  },
};

export function usePaperTrading(userId = null) {
  const storeState = useSyncExternalStore(
    paperStore.subscribe,
    paperStore.getState,
    paperStore.getState
  );

  const refresh = useCallback(() => {
    return paperStore.fetchAll(userId);
  }, [userId]);

  return {
    ...storeState,
    refresh,
    clearToast: paperStore.clearLastOrderToast,
    handleOrderResult: paperStore.handleOrderResult,
  };
}
