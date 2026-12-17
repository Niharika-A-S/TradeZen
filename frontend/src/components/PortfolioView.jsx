import React, { useState } from 'react';
import {
  Wallet,
  TrendingUp,
  TrendingDown,
  PieChart,
  DollarSign,
  Receipt,
  Clock,
  RotateCcw,
  AlertCircle,
  X,
  CheckCircle2,
} from 'lucide-react';
import { api } from '../api';

const formatCurrency = (val, prefix = '₹') => {
  if (val === null || val === undefined || isNaN(val)) return '-';
  const num = Number(val);
  const sign = num > 0 ? '+' : num < 0 ? '-' : '';
  const absVal = Math.abs(num).toLocaleString('en-IN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${sign}${prefix}${absVal}`;
};

const formatSignedINR = (val) => {
  if (val === null || val === undefined || isNaN(val)) return '-';
  const num = Number(val);
  const sign = num > 0 ? '+Rs ' : num < 0 ? '-Rs ' : 'Rs ';
  const absVal = Math.abs(num).toFixed(2);
  return `${sign}${absVal}`;
};

const getPnlColorClass = (val) => {
  if (val === null || val === undefined || isNaN(val) || Number(val) === 0) {
    return 'text-textTertiary';
  }
  return Number(val) > 0 ? 'text-gain' : 'text-loss';
};

const formatRunningPnlWithPct = (runningPnlVal, runningPctVal, avgPrice, qty) => {
  if (runningPnlVal === null || runningPnlVal === undefined || isNaN(runningPnlVal)) {
    return '-';
  }
  const num = Number(runningPnlVal);
  const cost = Number(avgPrice || 0) * Number(qty || 0);
  const pct =
    runningPctVal !== null && runningPctVal !== undefined && !isNaN(runningPctVal)
      ? Number(runningPctVal)
      : cost > 0
        ? (num / cost) * 100
        : null;
  const pnlText = formatSignedINR(num);
  if (pct === null) return pnlText;
  const pctSign = pct > 0 ? '+' : '';
  return `${pnlText} (${pctSign}${pct.toFixed(2)}%)`;
};

const formatTimeIST = (rawTime) => {
  if (!rawTime) return '--:--:-- IST';
  try {
    const d = new Date(rawTime);
    if (!isNaN(d.getTime())) {
      return d.toLocaleTimeString('en-IN', { hour12: false, timeZone: 'Asia/Kolkata' }) + ' IST';
    }
    const str = String(rawTime);
    return str.includes('T') ? str.split('T')[1].slice(0, 8) + ' IST' : str.slice(11, 19) + ' IST';
  } catch {
    return String(rawTime).slice(11, 19) + ' IST';
  }
};

export default function PortfolioView({
  account,
  totals,
  positions = [],
  trades = [],
  isLoading = false,
  hasLoaded = true,
  error = null,
  onRefreshPortfolio,
  onClosePosition,
  onOpenOptionContract,
  lastOrderToast = null,
  onClearToast,
}) {
  const [isSquaringOff, setIsSquaringOff] = useState(false);
  const [closingKey, setClosingKey] = useState(null);

  const handleCloseOptionPosition = async (pos) => {
    if (!onClosePosition) return;
    const key = pos.instrument_key || pos.symbol;
    setClosingKey(key);
    try {
      await onClosePosition(pos);
    } finally {
      setClosingKey(null);
    }
  };

  const handleSquareOffAll = async () => {
    if (!window.confirm('Are you sure you want to square off all intraday (MIS) positions?')) return;
    setIsSquaringOff(true);
    try {
      await api.squareOff();
      if (onRefreshPortfolio) onRefreshPortfolio();
    } catch (e) {
      alert(`Square-off error: ${e.message}`);
    } finally {
      setIsSquaringOff(false);
    }
  };

  const cash = account?.cash ?? 1000000;
  const equity = account?.equity ?? cash;
  const realizedPnl = totals?.realized ?? 0;
  const runningPnl = totals?.running ?? 0;
  const charges = totals?.charges ?? 0;
  const netTotal = totals?.net_total ?? (realizedPnl + runningPnl - charges);
  const dayNet = totals?.day_net ?? 0;

  return (
    <div className="flex flex-col gap-4">
      {/* Toast / Result Panel after Buy/Sell Order */}
      {lastOrderToast && (
        <div className="bg-[#11161F] border border-[#3B82F6]/50 rounded-lg p-3.5 flex items-start justify-between shadow-lg shadow-[#1E3A5F]/30 animate-fadeIn">
          <div className="flex items-start gap-3">
            <div className={`p-2 rounded-lg ${lastOrderToast.isSell ? 'bg-[#3A2E0F]' : 'bg-[#064E3B]'}`}>
              <CheckCircle2 className={`w-5 h-5 ${lastOrderToast.isSell ? 'text-[#F87171]' : 'text-[#34D399]'}`} />
            </div>
            <div className="flex flex-col gap-1 text-xs font-mono">
              <div className="font-bold text-sm text-[#F9FAFB] flex items-center gap-2">
                <span>Order Filled: {lastOrderToast.side} {lastOrderToast.quantity} {lastOrderToast.symbol}</span>
                <span className="text-[#9CA3AF] text-xs font-normal">@ ₹{Number(lastOrderToast.fillPrice).toFixed(2)}</span>
              </div>
              <div className="text-[#D1D5DB] flex flex-wrap gap-x-4 gap-y-1">
                <span>New Avg Price: <strong className="text-white">₹{Number(lastOrderToast.newAvgPrice).toFixed(2)}</strong></span>
                <span>Charges: <strong className="text-white">₹{Number(lastOrderToast.charges).toFixed(2)}</strong></span>
                {lastOrderToast.isSell && (
                  <span className="font-semibold text-[#60A5FA]">
                    Realized P&L on this sale: {formatSignedINR(lastOrderToast.realizedPnl)} (after charges: {formatSignedINR(lastOrderToast.netRealizedPnl)})
                  </span>
                )}
              </div>
            </div>
          </div>
          {onClearToast && (
            <button
              onClick={onClearToast}
              className="text-[#9CA3AF] hover:text-white p-1 rounded transition-colors"
              title="Dismiss"
            >
              <X className="w-4 h-4" />
            </button>
          )}
        </div>
      )}

      {/* Inline Retry Banner on Error */}
      {error && (
        <div className="bg-[#3A2E0F] border border-[#F59E0B]/50 rounded-lg p-3 flex items-center justify-between text-xs font-mono text-[#FBBF24]">
          <div className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4" />
            <span>Could not refresh portfolio: {error}</span>
          </div>
          <button
            onClick={onRefreshPortfolio}
            className="px-3 py-1 bg-[#1A1F29] hover:bg-[#2A313C] text-[#F9FAFB] border border-[#2A313C] rounded flex items-center gap-1.5 transition-colors"
          >
            <RotateCcw className="w-3 h-3" />
            <span>Retry</span>
          </button>
        </div>
      )}

      {/* Account KPI Metrics / Summary Bar: Cash, Equity, Realized, Running P&L, Charges, Net P&L, Day P&L */}
      <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-7 gap-2.5">
        {/* 1. Cash */}
        <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-col justify-between">
          <div className="flex items-center justify-between text-[#9CA3AF] text-[11px]">
            <span className="font-mono uppercase tracking-wider">Cash</span>
            <Wallet className="w-3.5 h-3.5 text-[#3B82F6]" />
          </div>
          <div className="mt-1.5">
            {isLoading && !hasLoaded ? (
              <div className="h-6 w-20 bg-[#2A313C]/60 rounded animate-pulse" />
            ) : (
              <div className="text-base font-bold font-mono text-[#F9FAFB]">
                ₹{cash.toLocaleString('en-IN', { maximumFractionDigits: 2 })}
              </div>
            )}
            <span className="text-[10px] text-[#9CA3AF]">Available</span>
          </div>
        </div>

        {/* 2. Equity */}
        <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-col justify-between">
          <div className="flex items-center justify-between text-[#9CA3AF] text-[11px]">
            <span className="font-mono uppercase tracking-wider">Equity</span>
            <PieChart className="w-3.5 h-3.5 text-[#60A5FA]" />
          </div>
          <div className="mt-1.5">
            {isLoading && !hasLoaded ? (
              <div className="h-6 w-20 bg-[#2A313C]/60 rounded animate-pulse" />
            ) : (
              <div className="text-base font-bold font-mono text-[#F9FAFB]">
                ₹{equity.toLocaleString('en-IN', { maximumFractionDigits: 2 })}
              </div>
            )}
            <span className="text-[10px] text-[#9CA3AF]">Cash + Holdings</span>
          </div>
        </div>

        {/* 3. Realized */}
        <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-col justify-between">
          <div className="flex items-center justify-between text-[#9CA3AF] text-[11px]">
            <span className="font-mono uppercase tracking-wider">Realized</span>
            {realizedPnl >= 0 ? (
              <TrendingUp className="w-3.5 h-3.5 text-[#34D399]" />
            ) : (
              <TrendingDown className="w-3.5 h-3.5 text-[#F87171]" />
            )}
          </div>
          <div className="mt-1.5">
            {isLoading && !hasLoaded ? (
              <div className="h-6 w-20 bg-[#2A313C]/60 rounded animate-pulse" />
            ) : (
              <div
                className={`text-base font-bold font-mono ${
                  realizedPnl > 0 ? 'text-[#34D399]' : realizedPnl < 0 ? 'text-[#F87171]' : 'text-[#9CA3AF]'
                }`}
              >
                {formatCurrency(realizedPnl)}
              </div>
            )}
            <span className="text-[10px] text-[#9CA3AF]">Gross closed P&L</span>
          </div>
        </div>

        {/* 4. Running P&L */}
        <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-col justify-between" title="Running P&L on open positions">
          <div className="flex items-center justify-between text-[#9CA3AF] text-[11px]">
            <span className="font-mono uppercase tracking-wider">Running P&L</span>
            {runningPnl >= 0 ? (
              <TrendingUp className="w-3.5 h-3.5 text-[#34D399]" />
            ) : (
              <TrendingDown className="w-3.5 h-3.5 text-[#F87171]" />
            )}
          </div>
          <div className="mt-1.5">
            {isLoading && !hasLoaded ? (
              <div className="h-6 w-20 bg-[#2A313C]/60 rounded animate-pulse" />
            ) : (
              <div
                className={`text-base font-bold font-mono ${
                  runningPnl > 0 ? 'text-[#34D399]' : runningPnl < 0 ? 'text-[#F87171]' : 'text-[#9CA3AF]'
                }`}
              >
                {formatCurrency(runningPnl)}
              </div>
            )}
            <span className="text-[10px] text-[#9CA3AF]">Live Open P&L</span>
          </div>
        </div>

        {/* 5. Charges */}
        <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-col justify-between">
          <div className="flex items-center justify-between text-[#9CA3AF] text-[11px]">
            <span className="font-mono uppercase tracking-wider">Charges</span>
            <Receipt className="w-3.5 h-3.5 text-[#FBBF24]" />
          </div>
          <div className="mt-1.5">
            {isLoading && !hasLoaded ? (
              <div className="h-6 w-16 bg-[#2A313C]/60 rounded animate-pulse" />
            ) : (
              <div className="text-base font-bold font-mono text-[#F9FAFB]">
                ₹{charges.toLocaleString('en-IN', { maximumFractionDigits: 2 })}
              </div>
            )}
            <span className="text-[10px] text-[#9CA3AF]">₹20 / order</span>
          </div>
        </div>

        {/* 6. Net P&L */}
        <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-col justify-between" title="Net Total P&L = Realized + Running - Charges">
          <div className="flex items-center justify-between text-[#9CA3AF] text-[11px]">
            <span className="font-mono uppercase tracking-wider">Net P&L</span>
            {netTotal >= 0 ? (
              <TrendingUp className="w-3.5 h-3.5 text-[#34D399]" />
            ) : (
              <TrendingDown className="w-3.5 h-3.5 text-[#F87171]" />
            )}
          </div>
          <div className="mt-1.5">
            {isLoading && !hasLoaded ? (
              <div className="h-6 w-20 bg-[#2A313C]/60 rounded animate-pulse" />
            ) : (
              <div
                className={`text-base font-bold font-mono ${
                  netTotal > 0 ? 'text-[#34D399]' : netTotal < 0 ? 'text-[#F87171]' : 'text-[#9CA3AF]'
                }`}
              >
                {formatCurrency(netTotal)}
              </div>
            )}
            <span className="text-[10px] text-[#9CA3AF]">All time net</span>
          </div>
        </div>

        {/* 7. Day P&L */}
        <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-col justify-between" title="Day Net P&L = Session Realized + Running - Session Charges">
          <div className="flex items-center justify-between text-[#9CA3AF] text-[11px]">
            <span className="font-mono uppercase tracking-wider">Day P&L</span>
            {dayNet >= 0 ? (
              <TrendingUp className="w-3.5 h-3.5 text-[#34D399]" />
            ) : (
              <TrendingDown className="w-3.5 h-3.5 text-[#F87171]" />
            )}
          </div>
          <div className="mt-1.5">
            {isLoading && !hasLoaded ? (
              <div className="h-6 w-20 bg-[#2A313C]/60 rounded animate-pulse" />
            ) : (
              <div
                className={`text-base font-bold font-mono ${
                  dayNet > 0 ? 'text-[#34D399]' : dayNet < 0 ? 'text-[#F87171]' : 'text-[#9CA3AF]'
                }`}
              >
                {formatCurrency(dayNet)}
              </div>
            )}
            <span className="text-[10px] text-[#9CA3AF]">Current session</span>
          </div>
        </div>
      </div>

      {/* Open Positions Card (always rendered) */}
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg overflow-hidden flex flex-col">
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 sm:px-4 py-2.5 border-b border-[#2A313C] bg-[#11161F]">
          <div className="flex items-center gap-2">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-[#F9FAFB]">
              Open Positions ({positions.length})
            </h3>
          </div>

          {positions.length > 0 && (
            <button
              onClick={handleSquareOffAll}
              disabled={isSquaringOff}
              className="px-2.5 py-1 text-xs font-mono font-medium rounded bg-[#0E1116] text-loss border border-loss/40 hover:bg-[#EF4444] hover:text-[#0E1116] disabled:opacity-50 transition-colors"
            >
              {isSquaringOff ? 'Squaring off...' : 'Square Off All (MIS)'}
            </button>
          )}
        </div>

        <div>
          {isLoading && !hasLoaded ? (
            <div className="p-8 space-y-3">
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-full" />
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-3/4" />
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-5/6" />
            </div>
          ) : positions.length === 0 ? (
            <div className="p-6 text-center text-[#9CA3AF] text-xs font-mono">
              No open positions
            </div>
          ) : (
            <>
              {/* Phone (< 640px) responsive stacked cards */}
              <div className="sm:hidden divide-y divide-[#2A313C] font-mono text-xs">
                {positions.map((pos) => {
                  const isOption = pos.instrument_type === 'CE' || pos.instrument_type === 'PE';
                  const qty = pos.qty ?? pos.quantity ?? 0;
                  const lots = pos.lots ?? (pos.lot_size > 1 ? Math.floor(qty / pos.lot_size) : qty);
                  const displayName = pos.display_name || pos.symbol;
                  const avgPrice = pos.avg_price ?? pos.average_price ?? 0;
                  const ltp = pos.ltp ?? pos.current_price;
                  const hasLtp = ltp !== null && ltp !== undefined && !isNaN(ltp);
                  const runningPnlVal = pos.running_pnl ?? pos.unrealized_pnl;
                  const runningPctVal = pos.running_pnl_pct;
                  const realizedTodayVal = pos.realized_today ?? 0;
                  const netVal = pos.net ?? (realizedTodayVal + (runningPnlVal || 0) - (pos.charges || 0));
                  const priceStatus = pos.price_status || (hasLtp ? 'live' : 'unavailable');
                  const itemKey = pos.instrument_key || pos.symbol;

                  return (
                    <div
                      key={pos.position_id || pos.id || `${itemKey}-${pos.product_type || 'MIS'}`}
                      onClick={() => isOption && onOpenOptionContract && onOpenOptionContract(pos)}
                      className={`p-3.5 space-y-2 ${isOption && onOpenOptionContract ? 'cursor-pointer hover:bg-[#0E1116]/50' : ''}`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span className="font-bold text-sm text-[#F9FAFB]">{displayName}</span>
                          <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#0E1116] text-[#9CA3AF] border border-[#2A313C]">
                            {isOption ? `${lots} lot (${qty})` : `Qty ${qty}`}
                          </span>
                          {isOption && pos.days_to_expiry !== null && pos.days_to_expiry !== undefined && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#1E3A5F]/60 text-[#60A5FA]">
                              {pos.days_to_expiry}d DTE
                            </span>
                          )}
                          {pos.settlement_status === 'settlement_pending' && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#3A2E0F] text-[#FBBF24]">
                              Settlement pending
                            </span>
                          )}
                        </div>
                        <span className={`font-semibold text-right ${getPnlColorClass(runningPnlVal)}`}>
                          {formatRunningPnlWithPct(runningPnlVal, runningPctVal, avgPrice, qty)}
                        </span>
                      </div>
                      <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-[11px]">
                        <div className="flex justify-between text-[#9CA3AF]">
                          <span>{isOption ? 'Avg Prem' : 'Avg Price'}</span>
                          <span className="text-[#D1D5DB]">₹{Number(avgPrice).toFixed(2)}</span>
                        </div>
                        <div className="flex justify-between text-[#9CA3AF]">
                          <span>LTP</span>
                          <span className="text-[#D1D5DB]">
                            {hasLtp ? (
                              <>
                                ₹{Number(ltp).toFixed(2)}
                                {priceStatus === 'last_close' && <span className="text-[9px] text-textTertiary ml-1">(last close)</span>}
                              </>
                            ) : (
                              <span className="text-textTertiary">- ({priceStatus === 'settlement_pending' ? 'settlement pending' : priceStatus === 'last_close' ? 'last close' : 'unavailable'})</span>
                            )}
                          </span>
                        </div>
                        <div className="flex justify-between text-[#9CA3AF]">
                          <span>Realized today</span>
                          <span className={`font-medium ${getPnlColorClass(realizedTodayVal)}`}>{formatSignedINR(realizedTodayVal)}</span>
                        </div>
                        <div className="flex justify-between text-[#9CA3AF]">
                          <span>Net</span>
                          <span className={`font-bold ${getPnlColorClass(netVal)}`}>{formatSignedINR(netVal)}</span>
                        </div>
                      </div>
                      {isOption && onClosePosition && (
                        <div className="pt-1 flex justify-end">
                          <button
                            onClick={() => handleCloseOptionPosition(pos)}
                            disabled={closingKey === itemKey}
                            className="px-2.5 py-1 rounded text-[11px] font-semibold bg-[#3A2E0F] text-loss border border-loss/40 hover:bg-[#EF4444] hover:text-white disabled:opacity-50 transition-colors"
                          >
                            {closingKey === itemKey ? 'Closing...' : 'Close'}
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>

              {/* Tablet & Desktop (>= 640px) full table */}
              <div className="hidden sm:block overflow-x-auto">
                <table className="w-full text-left text-xs font-mono">
                  <thead className="bg-[#0E1116] text-[#9CA3AF] border-b border-[#2A313C] uppercase text-[10px]">
                    <tr>
                      <th className="py-2.5 px-3 md:px-4">Symbol</th>
                      <th className="py-2.5 px-2.5 md:px-3 text-right">Qty</th>
                      <th className="py-2.5 px-2.5 md:px-3 text-right">Avg Price</th>
                      <th className="py-2.5 px-2.5 md:px-3 text-right">LTP</th>
                      <th className="py-2.5 px-3 md:px-4 text-right">Running P&L</th>
                      <th className="py-2.5 px-2.5 md:px-3 text-right">Realized today</th>
                      <th className="py-2.5 px-3 md:px-4 text-right">Net</th>
                      {positions.some((p) => p.instrument_type === 'CE' || p.instrument_type === 'PE') && (
                        <th className="py-2.5 px-2.5 text-right">Action</th>
                      )}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#2A313C]">
                    {positions.map((pos) => {
                      const isOption = pos.instrument_type === 'CE' || pos.instrument_type === 'PE';
                      const qty = pos.qty ?? pos.quantity ?? 0;
                      const lots = pos.lots ?? (pos.lot_size > 1 ? Math.floor(qty / pos.lot_size) : qty);
                      const displayName = pos.display_name || pos.symbol;
                      const avgPrice = pos.avg_price ?? pos.average_price ?? 0;
                      const ltp = pos.ltp ?? pos.current_price;
                      const hasLtp = ltp !== null && ltp !== undefined && !isNaN(ltp);
                      const runningPnlVal = pos.running_pnl ?? pos.unrealized_pnl;
                      const runningPctVal = pos.running_pnl_pct;
                      const realizedTodayVal = pos.realized_today ?? 0;
                      const netVal = pos.net ?? (realizedTodayVal + (runningPnlVal || 0) - (pos.charges || 0));
                      const priceStatus = pos.price_status || (hasLtp ? 'live' : 'unavailable');
                      const itemKey = pos.instrument_key || pos.symbol;
                      const hasAnyOptionRow = positions.some((p) => p.instrument_type === 'CE' || p.instrument_type === 'PE');

                      return (
                        <tr
                          key={pos.position_id || pos.id || `${itemKey}-${pos.product_type || 'MIS'}`}
                          onClick={() => isOption && onOpenOptionContract && onOpenOptionContract(pos)}
                          className={`hover:bg-[#0E1116]/50 transition-colors ${isOption && onOpenOptionContract ? 'cursor-pointer' : ''}`}
                        >
                          <td className="py-3 px-3 md:px-4 font-bold text-[#F9FAFB]">
                            <div className="flex items-center gap-1.5 flex-wrap">
                              <span>{displayName}</span>
                              {isOption && pos.days_to_expiry !== null && pos.days_to_expiry !== undefined && (
                                <span className="text-[9px] font-normal px-1.5 py-0.5 rounded bg-[#1E3A5F]/60 text-[#60A5FA]">
                                  {pos.days_to_expiry}d DTE
                                </span>
                              )}
                              {pos.settlement_status === 'settlement_pending' && (
                                <span className="text-[9px] font-normal px-1.5 py-0.5 rounded bg-[#3A2E0F] text-[#FBBF24]">
                                  Settlement pending
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="py-3 px-2.5 md:px-3 text-right text-[#F9FAFB]">
                            {isOption ? `${lots}L (${qty})` : qty}
                          </td>
                          <td className="py-3 px-2.5 md:px-3 text-right text-[#D1D5DB]">₹{Number(avgPrice).toFixed(2)}</td>
                          <td className="py-3 px-2.5 md:px-3 text-right text-[#D1D5DB]">
                            {hasLtp ? (
                              <>
                                ₹{Number(ltp).toFixed(2)}
                                {priceStatus === 'last_close' && (
                                  <span className="text-textTertiary text-[9px] ml-1">(last close)</span>
                                )}
                              </>
                            ) : (
                              <span className="text-textTertiary text-[10px]" title={priceStatus === 'last_close' ? 'Market closed — last close' : 'Price unavailable'}>
                                - <span className="text-[9px]">({priceStatus === 'settlement_pending' ? 'settlement pending' : priceStatus === 'last_close' ? 'last close' : 'unavailable'})</span>
                              </span>
                            )}
                          </td>
                          <td className="py-3 px-3 md:px-4 text-right font-semibold whitespace-nowrap">
                            <span className={getPnlColorClass(runningPnlVal)}>
                              {formatRunningPnlWithPct(runningPnlVal, runningPctVal, avgPrice, qty)}
                            </span>
                          </td>
                          <td className="py-3 px-2.5 md:px-3 text-right font-medium whitespace-nowrap">
                            <span className={getPnlColorClass(realizedTodayVal)}>
                              {formatSignedINR(realizedTodayVal)}
                            </span>
                          </td>
                          <td className="py-3 px-3 md:px-4 text-right font-bold whitespace-nowrap">
                            <span className={getPnlColorClass(netVal)}>
                              {formatSignedINR(netVal)}
                            </span>
                          </td>
                          {hasAnyOptionRow && (
                            <td className="py-3 px-2.5 text-right">
                              {isOption && onClosePosition ? (
                                <button
                                  onClick={(e) => { e.stopPropagation(); handleCloseOptionPosition(pos); }}
                                  disabled={closingKey === itemKey}
                                  className="px-2 py-1 rounded text-[10px] font-semibold bg-[#3A2E0F] text-loss border border-loss/40 hover:bg-[#EF4444] hover:text-white disabled:opacity-50 transition-colors"
                                >
                                  {closingKey === itemKey ? '...' : 'Close'}
                                </button>
                              ) : (
                                <span className="text-textTertiary">-</span>
                              )}
                            </td>
                          )}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      </div>

      {/* Today's Trades Card (always rendered) */}
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg overflow-hidden flex flex-col">
        <div className="flex items-center justify-between px-3 sm:px-4 py-2.5 border-b border-[#2A313C] bg-[#11161F]">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-[#F9FAFB]">
            Today's Trades ({trades.length})
          </h3>
        </div>
        <div className="overflow-x-auto">
          {isLoading && !hasLoaded ? (
            <div className="p-8 space-y-3">
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-full" />
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-3/4" />
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-5/6" />
            </div>
          ) : trades.length === 0 ? (
            <div className="p-6 text-center text-[#9CA3AF] text-xs font-mono">
              No trades yet today
            </div>
          ) : (
            <table className="w-full text-left text-xs font-mono">
              <thead className="bg-[#0E1116] text-[#9CA3AF] border-b border-[#2A313C] uppercase text-[10px]">
                <tr>
                  <th className="py-2.5 px-3 sm:px-4">Time (IST)</th>
                  <th className="py-2.5 px-2.5 sm:px-3">Symbol</th>
                  <th className="py-2.5 px-2.5 sm:px-3">Side</th>
                  <th className="py-2.5 px-2.5 sm:px-3 text-right">Qty</th>
                  <th className="py-2.5 px-2.5 sm:px-3 text-right">Price</th>
                  <th className="py-2.5 px-2.5 sm:px-3 text-right">Charges</th>
                  <th className="py-2.5 px-3 sm:px-4 text-right">Realized P&L</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#2A313C]">
                {trades.map((t) => {
                  const isBuy = t.side === 'BUY';
                  const rawTime = t.executed_at || t.timestamp || '';
                  const timeStr = formatTimeIST(rawTime);
                  const realPnl = t.realized_pnl;

                  return (
                    <tr key={t.trade_id || t.id} className="hover:bg-[#0E1116]/50 transition-colors">
                      <td className="py-3 px-3 sm:px-4 text-[#9CA3AF] text-[11px] whitespace-nowrap">{timeStr}</td>
                      <td className="py-3 px-2.5 sm:px-3 font-bold text-[#F9FAFB]">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <span>{t.display_name || t.symbol}</span>
                          {t.is_settlement && (
                            <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#1E3A5F] text-[#60A5FA] border border-[#3B82F6]/30">
                              SETTLED
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3 px-2.5 sm:px-3">
                        <span
                          className={`px-1.5 py-0.5 rounded text-[10px] font-bold ${
                            isBuy
                              ? 'bg-[#064E3B] text-gain border border-[#34D399]/30'
                              : 'bg-[#3A2E0F] text-loss border border-[#F87171]/30'
                          }`}
                        >
                          {t.side}
                        </span>
                      </td>
                      <td className="py-3 px-2.5 sm:px-3 text-right text-[#F9FAFB]">{t.quantity}</td>
                      <td className="py-3 px-2.5 sm:px-3 text-right text-[#D1D5DB]">₹{Number(t.price).toFixed(2)}</td>
                      <td className="py-3 px-2.5 sm:px-3 text-right text-[#9CA3AF]">₹{Number(t.charges || 20).toFixed(2)}</td>
                      <td className="py-3 px-3 sm:px-4 text-right font-semibold whitespace-nowrap">
                        {realPnl !== null && realPnl !== undefined && !isBuy ? (
                          <span className={getPnlColorClass(realPnl)}>
                            {formatSignedINR(realPnl)}
                          </span>
                        ) : (
                          <span className="text-textTertiary">-</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
