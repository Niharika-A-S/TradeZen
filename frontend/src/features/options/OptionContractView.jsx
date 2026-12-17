import React, { useState, useEffect, useMemo, useCallback } from 'react';
import {
  ArrowLeft,
  AlertCircle,
  Clock,
  ShoppingCart,
  ShieldAlert,
  X,
  BarChart3,
  Activity,
} from 'lucide-react';
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  AreaChart,
  Area,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ReferenceLine,
  Legend,
} from 'recharts';
import CandlestickChart from '../../components/CandlestickChart';
import { api } from '../../api';
import {
  resolveUnderlyingConfig,
  fmtNum,
  fmtCompactOI,
  fmtSignedINR,
  computeDaysToExpiry,
} from './optionsConfig';

export default function OptionContractView({
  underlying = 'reliance',
  contractKey = '',
  expiryHint = '',
  isLiveMode = false,
  onSwitchToLive,
  onBackToChain,
  userId = 1,
  cashAvailable = 1000000,
  positions = [],
  onOrderPlaced,
  onClosePosition,
}) {
  const uConfig = resolveUnderlyingConfig(underlying);
  const [chain, setChain] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [activeChartTab, setActiveChartTab] = useState('premium'); // 'premium' | 'payoff' | 'oi' | 'spot' | 'iv'

  // Candles
  const [spotCandles, setSpotCandles] = useState([]);
  const [spotCandlesReason, setSpotCandlesReason] = useState(null);
  const [optCandles, setOptCandles] = useState([]);
  const [optCandlesReason, setOptCandlesReason] = useState(null);

  // Order ticket state
  const [ticketLots, setTicketLots] = useState(1);
  const [ticketStopLoss, setTicketStopLoss] = useState('');
  const [ticketSubmitting, setTicketSubmitting] = useState(false);
  const [ticketError, setTicketError] = useState(null);
  const [ticketWarnings, setTicketWarnings] = useState(null);
  const [mobileSheetOpen, setMobileSheetOpen] = useState(false);
  const [closing, setClosing] = useState(false);

  const openPosition = useMemo(
    () => (positions || []).find((p) => p.instrument_key === contractKey),
    [positions, contractKey]
  );

  // Load chain for the contract (supports direct URL / refresh)
  const loadChain = useCallback(async (showSpinner = false) => {
    if (!isLiveMode || !uConfig || !contractKey) return;
    if (showSpinner) setLoading(true);
    try {
      const targetExpiry = expiryHint || openPosition?.expiry || undefined;
      const res = await api.getOptionChain(uConfig.symbol, targetExpiry);
      setChain(res);
      if (!res?.ok) {
        setError(res?.detail || res?.reason || 'Option chain unavailable.');
      } else {
        setError(null);
      }
    } catch (err) {
      setError(err.message || 'Failed to load contract details.');
    } finally {
      if (showSpinner) setLoading(false);
    }
  }, [isLiveMode, uConfig?.symbol, contractKey, expiryHint, openPosition?.expiry]);

  useEffect(() => {
    if (!isLiveMode || !uConfig || !contractKey) {
      setLoading(false);
      return;
    }
    loadChain(true);
    const t = setInterval(() => loadChain(false), 5000);
    return () => clearInterval(t);
  }, [isLiveMode, uConfig?.symbol, contractKey, loadChain]);

  // Find the contract leg in the chain
  const contract = useMemo(() => {
    for (const r of chain?.rows || []) {
      if (r.call?.instrument_key === contractKey) return r.call;
      if (r.put?.instrument_key === contractKey) return r.put;
    }
    return null;
  }, [chain?.rows, contractKey]);

  // Load premium candles for this contract
  useEffect(() => {
    if (!isLiveMode || !uConfig || !contractKey) return;
    let active = true;
    const fetchOptCandles = async () => {
      try {
        const res = await api.getOptionCandles(uConfig.symbol, contractKey, '1');
        if (!active) return;
        if (Array.isArray(res?.candles) && res.candles.length > 0) {
          setOptCandles(res.candles);
          setOptCandlesReason(null);
        } else {
          setOptCandles([]);
          setOptCandlesReason(res?.detail || 'No premium candles available yet for this contract.');
        }
      } catch (err) {
        if (active) {
          setOptCandles([]);
          setOptCandlesReason(err.message || 'Option candles unavailable.');
        }
      }
    };
    fetchOptCandles();
    const t = setInterval(fetchOptCandles, 15000);
    return () => { active = false; clearInterval(t); };
  }, [isLiveMode, uConfig?.symbol, contractKey]);

  // Load underlying spot candles
  useEffect(() => {
    if (!isLiveMode || !uConfig) return;
    let active = true;
    const fetchSpotCandles = async () => {
      try {
        const res = await api.getLiveCandles(uConfig.symbol, 300);
        if (!active) return;
        if (Array.isArray(res?.candles) && res.candles.length > 0) {
          setSpotCandles(
            res.candles.map((c) => ({
              ...c,
              timestamp: c.time ? c.time.replace('T', ' ').slice(0, 19) : '',
            }))
          );
          setSpotCandlesReason(null);
        } else {
          setSpotCandles([]);
          setSpotCandlesReason(`No intraday ${uConfig.symbol} spot candles available yet.`);
        }
      } catch (err) {
        if (active) {
          setSpotCandles([]);
          setSpotCandlesReason(err.message || 'Unable to load underlying spot candles.');
        }
      }
    };
    fetchSpotCandles();
    const t = setInterval(fetchSpotCandles, 15000);
    return () => { active = false; clearInterval(t); };
  }, [isLiveMode, uConfig?.symbol]);

  const strikeChartData = useMemo(() => {
    const rows = chain?.rows || [];
    const atmIdx = rows.findIndex((r) => r.is_atm);
    const center = atmIdx >= 0 ? atmIdx : Math.floor(rows.length / 2);
    const sliced = rows.length > 21 ? rows.slice(Math.max(0, center - 10), Math.min(rows.length, center + 11)) : rows;
    return sliced.map((r) => ({
      strike: r.strike_price,
      callOI: r.call?.oi ?? null,
      putOI: r.put?.oi ?? null,
      callIV: r.call?.iv ?? null,
      putIV: r.put?.iv ?? null,
    }));
  }, [chain?.rows]);

  const hasIVData = useMemo(
    () => strikeChartData.some((d) => d.callIV != null || d.putIV != null),
    [strikeChartData]
  );

  const marketOpen = Boolean(chain?.market_open);
  const lotSize = Number(contract?.lot_size || openPosition?.lot_size || chain?.lot_size || 0);
  const ltp = contract ? (contract.ltp ?? contract.close_price) : (openPosition?.ltp ?? null);
  const closePrice = contract?.close_price ?? null;
  const premChange = ltp != null && closePrice != null && closePrice > 0 ? ltp - closePrice : null;
  const premChangePct = premChange != null && closePrice > 0 ? (premChange / closePrice) * 100 : null;
  const dte = computeDaysToExpiry(contract?.expiry || openPosition?.expiry || chain?.expiry);

  const ticketPrem = contract
    ? Number(contract.ask_price > 0 ? contract.ask_price : (contract.ltp ?? contract.close_price ?? 0))
    : Number(openPosition?.ltp ?? openPosition?.avg_price ?? 0);
  const ticketUnits = ticketLots * (lotSize || 0);
  const ticketCost = ticketPrem * ticketUnits;
  const ticketCashLeft = cashAvailable - ticketCost - 20;
  const strikeVal = contract?.strike ?? openPosition?.strike;
  const instType = contract?.instrument_type ?? openPosition?.instrument_type;
  const ticketBreakeven = strikeVal && ticketPrem > 0
    ? (instType === 'CE' ? Number(strikeVal) + ticketPrem : Number(strikeVal) - ticketPrem)
    : null;

  const payoffData = useMemo(() => {
    const K = Number(openPosition?.strike ?? contract?.strike ?? 0);
    const units = Number(openPosition?.qty ?? openPosition?.quantity ?? ticketUnits ?? 0);
    const prem = Number(openPosition ? (openPosition.avg_price ?? openPosition.average_price ?? 0) : ticketPrem);
    const type = openPosition?.instrument_type ?? contract?.instrument_type;
    if (!K || !units || !prem || !type) return null;

    const isCall = type === 'CE';
    const breakeven = isCall ? K + prem : K - prem;
    const spotCenter = chain?.spot_price || K;
    const low = Math.max(100, Math.floor((Math.min(K, spotCenter) * 0.88) / 20) * 20);
    const high = Math.ceil((Math.max(K, spotCenter) * 1.12) / 20) * 20;
    const step = Math.max(10, Math.round((high - low) / 24 / 5) * 5);

    const points = [];
    for (let s = low; s <= high; s += step) {
      const intrinsic = isCall ? Math.max(s - K, 0) : Math.max(K - s, 0);
      points.push({ spot: s, pnl: Number(((intrinsic - prem) * units).toFixed(2)) });
    }
    return { points, breakeven: Number(breakeven.toFixed(2)), maxLoss: Number((prem * units).toFixed(2)) };
  }, [openPosition, contract, ticketUnits, ticketPrem, chain?.spot_price]);

  const submitBuyTicket = async (bypassWarnings = false) => {
    if (!contract) return;
    setTicketError(null);
    if (!marketOpen) {
      setTicketError('Market is closed. Buying is disabled outside market hours.');
      return;
    }
    if (!lotSize || lotSize <= 0 || ticketLots <= 0) {
      setTicketError('Invalid lot size or lot count.');
      return;
    }
    if (ticketPrem <= 0) {
      setTicketError('Option price is unavailable or stale.');
      return;
    }

    const payload = {
      user_id: userId,
      instrument_key: contract.instrument_key,
      symbol: contract.display_name,
      side: 'BUY',
      order_type: 'MARKET',
      lots: Number(ticketLots),
      quantity: ticketUnits,
      product_type: 'CNC',
      stop_loss: ticketStopLoss ? Number(ticketStopLoss) : null,
      apply_slippage: true,
    };

    if (!bypassWarnings) {
      setTicketSubmitting(true);
      try {
        const chk = await api.preCheckOrder(payload);
        if (chk.has_warnings && chk.warnings?.length > 0) {
          setTicketWarnings(chk.warnings);
          setTicketSubmitting(false);
          return;
        }
      } catch {
        // Proceed if pre-check unavailable
      } finally {
        setTicketSubmitting(false);
      }
    }

    setTicketSubmitting(true);
    try {
      const res = await api.placeOrder(payload);
      setTicketWarnings(null);
      setMobileSheetOpen(false);
      if (onOrderPlaced) onOrderPlaced(res);
    } catch (err) {
      setTicketError(err.message || 'Option order failed.');
    } finally {
      setTicketSubmitting(false);
    }
  };

  const handleClose = async () => {
    if (!openPosition || !onClosePosition) return;
    setClosing(true);
    try {
      await onClosePosition(openPosition);
    } finally {
      setClosing(false);
    }
  };

  if (!uConfig) {
    return (
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-xl p-8 text-center max-w-xl mx-auto my-8">
        <AlertCircle className="w-10 h-10 text-loss mx-auto mb-3" />
        <h2 className="text-base font-bold text-[#F9FAFB] mb-2">Unknown Underlying</h2>
        <button onClick={onBackToChain} className="mt-2 px-4 py-2 rounded-lg bg-[#1E3A5F] text-[#60A5FA] text-xs font-semibold">
          Back to Options
        </button>
      </div>
    );
  }

  if (!isLiveMode) {
    return (
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-xl p-8 text-center max-w-2xl mx-auto my-8">
        <Clock className="w-10 h-10 text-[#FBBF24] mx-auto mb-3" />
        <h2 className="text-lg font-bold text-[#F9FAFB] mb-2">{uConfig.display_name} ({uConfig.symbol})</h2>
        <p className="text-sm text-[#D1D5DB] mb-4">Options are available in Live mode only</p>
        <div className="flex items-center justify-center gap-3">
          <button onClick={onBackToChain} className="px-4 py-2 rounded-lg bg-[#0E1116] text-[#D1D5DB] border border-[#2A313C] text-xs font-semibold">
            Back to Chain
          </button>
          {onSwitchToLive && (
            <button onClick={onSwitchToLive} className="px-4 py-2 rounded-lg bg-[#064E3B] text-gain border border-[#34D399]/40 text-xs font-semibold">
              Switch to Live Market
            </button>
          )}
        </div>
      </div>
    );
  }

  if (!loading && !contract && !openPosition) {
    return (
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-xl p-8 text-center max-w-xl mx-auto my-8">
        <AlertCircle className="w-10 h-10 text-[#FBBF24] mx-auto mb-3" />
        <h2 className="text-base font-bold text-[#F9FAFB] mb-2">Contract Not Found or Expired</h2>
        <p className="text-xs text-[#9CA3AF] mb-4">
          {error || `Could not find active contract '${contractKey}' in ${uConfig.display_name} (${uConfig.symbol}).`}
        </p>
        <button
          onClick={onBackToChain}
          className="px-4 py-2 rounded-lg bg-[#1E3A5F] text-[#60A5FA] border border-[#3B82F6]/30 text-xs font-semibold"
        >
          Back to Option Chain
        </button>
      </div>
    );
  }

  const displayName = contract?.display_name || openPosition?.display_name || contractKey;
  const chartTabs = [
    { id: 'premium', label: 'Premium candles' },
    { id: 'payoff', label: 'Payoff at expiry' },
    { id: 'oi', label: 'Open interest by strike' },
    { id: 'spot', label: 'Underlying spot' },
    ...(hasIVData ? [{ id: 'iv', label: 'IV by strike' }] : []),
  ];

  const orderTicketBody = (
    <div className="space-y-3 text-xs font-mono">
      <div className="flex items-center justify-between">
        <label className="text-[#9CA3AF]">Lots (1 lot = {lotSize || '-'} units)</label>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setTicketLots((l) => Math.max(1, l - 1))}
            className="px-2 py-1 rounded bg-[#0E1116] border border-[#2A313C]"
          >-</button>
          <input
            type="number"
            min={1}
            value={ticketLots}
            onChange={(e) => setTicketLots(Math.max(1, parseInt(e.target.value || '1', 10)))}
            className="w-16 text-center bg-[#0E1116] border border-[#2A313C] rounded py-1 text-[#F9FAFB]"
          />
          <button
            onClick={() => setTicketLots((l) => l + 1)}
            className="px-2 py-1 rounded bg-[#0E1116] border border-[#2A313C]"
          >+</button>
        </div>
      </div>

      <div className="flex items-center justify-between">
        <label className="text-[#9CA3AF]">Stop-Loss (Optional)</label>
        <input
          type="number"
          step="0.05"
          placeholder="Optional"
          value={ticketStopLoss}
          onChange={(e) => setTicketStopLoss(e.target.value)}
          className="w-28 text-right bg-[#0E1116] border border-[#2A313C] rounded px-2 py-1 text-[#F9FAFB]"
        />
      </div>

      <div className="bg-[#0E1116] border border-[#2A313C] rounded-lg p-3 space-y-1.5">
        <div className="flex justify-between">
          <span className="text-[#9CA3AF]">Premium ({contract?.ask_price > 0 ? 'Ask' : 'LTP'})</span>
          <span className="text-[#F9FAFB] font-bold">{ticketPrem > 0 ? `₹${ticketPrem.toFixed(2)}` : '-'}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-[#9CA3AF]">Cost (+ ₹20 charge)</span>
          <span className="text-[#F9FAFB] font-bold">₹{(ticketCost + 20).toLocaleString('en-IN', { maximumFractionDigits: 2 })}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-[#9CA3AF]">Max Loss</span>
          <span className="text-loss font-semibold">₹{ticketCost.toLocaleString('en-IN', { maximumFractionDigits: 2 })}</span>
        </div>
        <div className="flex justify-between">
          <span className="text-[#9CA3AF]">Break-even</span>
          <span className="text-[#60A5FA]">{ticketBreakeven != null ? `₹${ticketBreakeven.toFixed(2)}` : '-'}</span>
        </div>
        <div className="flex justify-between border-t border-[#2A313C] pt-1.5">
          <span className="text-[#9CA3AF]">Cash Left</span>
          <span className={ticketCashLeft >= 0 ? 'text-gain font-bold' : 'text-loss font-bold'}>
            ₹{ticketCashLeft.toLocaleString('en-IN', { maximumFractionDigits: 2 })}
          </span>
        </div>
      </div>

      {ticketWarnings && (
        <div className="bg-[#3A2E0F] border border-[#F59E0B]/40 rounded-lg p-2.5 space-y-1.5 text-[#FBBF24]">
          <div className="font-bold flex items-center gap-1.5">
            <ShieldAlert className="w-4 h-4" /> Rule Warning
          </div>
          {ticketWarnings.map((w, idx) => (
            <p key={idx} className="text-[11px]">{w.message}</p>
          ))}
          <div className="flex justify-end gap-2 pt-1">
            <button onClick={() => setTicketWarnings(null)} className="px-2.5 py-1 rounded bg-[#0E1116] text-[#D1D5DB] border border-[#2A313C]">
              Cancel
            </button>
            <button onClick={() => submitBuyTicket(true)} disabled={ticketSubmitting} className="px-2.5 py-1 rounded bg-[#F59E0B] text-black font-bold">
              Confirm & Buy
            </button>
          </div>
        </div>
      )}

      {ticketError && (
        <div className="bg-[#3A2E0F] border border-loss/40 rounded-lg p-2 text-loss">
          {ticketError}
        </div>
      )}

      {!ticketWarnings && (
        <button
          onClick={() => submitBuyTicket(false)}
          disabled={ticketSubmitting || !marketOpen || ticketCashLeft < 0 || ticketPrem <= 0 || !contract}
          className="w-full py-2 rounded-lg bg-[#064E3B] text-gain border border-[#34D399]/40 hover:bg-[#059669] hover:text-white text-xs font-bold flex items-center justify-center gap-1.5 disabled:opacity-40"
        >
          <ShoppingCart className="w-3.5 h-3.5" />
          <span>{ticketSubmitting ? 'Placing...' : marketOpen ? `Buy ${ticketLots} Lot${ticketLots > 1 ? 's' : ''}` : 'Market Closed'}</span>
        </button>
      )}
    </div>
  );

  return (
    <div className="flex flex-col h-full min-h-0 gap-2.5">
      {/* Top Bar */}
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-wrap items-center justify-between gap-3 shrink-0 font-mono">
        <div className="flex items-center gap-2.5">
          <button
            onClick={onBackToChain}
            className="p-1.5 rounded bg-[#0E1116] border border-[#2A313C] text-[#D1D5DB] hover:text-white hover:border-[#3B82F6] flex items-center gap-1 text-xs font-sans"
          >
            <ArrowLeft className="w-4 h-4" />
            <span className="hidden sm:inline">Back to Chain</span>
          </button>
          <div>
            <div className="flex items-center gap-2 flex-wrap font-sans">
              <h2 className="text-sm font-bold text-[#F9FAFB]">{displayName}</h2>
              <span className="text-[10px] text-[#9CA3AF]">{uConfig.display_name} ({uConfig.symbol})</span>
            </div>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-[#9CA3AF] mt-0.5">
              <span>
                LTP: <strong className="text-[#F9FAFB]">{ltp != null ? `₹${fmtNum(ltp)}` : '-'}</strong>
                {premChange != null && (
                  <span className={`ml-1 ${premChange >= 0 ? 'text-gain' : 'text-loss'}`}>
                    {premChange >= 0 ? '+' : ''}{fmtNum(premChange)} ({premChangePct >= 0 ? '+' : ''}{fmtNum(premChangePct)}%)
                  </span>
                )}
              </span>
              <span>Bid/Ask: <strong className="text-[#D1D5DB]">{fmtNum(contract?.bid_price)} / {fmtNum(contract?.ask_price)}</strong></span>
              <span>OI: <strong className="text-[#D1D5DB]">{fmtCompactOI(contract?.oi)}</strong></span>
              <span>IV: <strong className="text-[#D1D5DB]">{contract?.iv != null ? `${fmtNum(contract.iv, 1)}%` : '-'}</strong></span>
              <span>Delta: <strong className="text-[#D1D5DB]">{fmtNum(contract?.delta, 2)}</strong></span>
              <span>Lot: <strong className="text-[#D1D5DB]">{lotSize || '-'}</strong></span>
              <span>DTE: <strong className="text-[#D1D5DB]">{dte != null ? `${dte}d` : '-'}</strong></span>
            </div>
          </div>
        </div>
      </div>

      {/* Main Content Area: 2 columns on desktop (>= 1024px) fitting without page scroll */}
      <div className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 gap-3 pb-14 lg:pb-0">
        {/* Left: ONE chart at a time with tab strip */}
        <div className="lg:col-span-8 bg-[#1A1F29] border border-[#2A313C] rounded-lg flex flex-col min-h-[340px] lg:min-h-0 overflow-hidden">
          <div className="px-3 py-2 bg-[#11161F] border-b border-[#2A313C] flex items-center gap-1.5 overflow-x-auto shrink-0">
            {chartTabs.map((tab) => (
              <button
                key={tab.id}
                onClick={() => setActiveChartTab(tab.id)}
                className={`px-2.5 py-1 rounded text-[11px] font-semibold whitespace-nowrap transition-colors ${
                  activeChartTab === tab.id
                    ? 'bg-[#1E3A5F] text-[#60A5FA] border border-[#3B82F6]/30'
                    : 'text-[#9CA3AF] hover:text-[#F9FAFB]'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="flex-1 min-h-0 p-3 flex flex-col">
            {activeChartTab === 'premium' && (
              optCandles.length > 0 ? (
                <div className="flex-1 min-h-0">
                  <CandlestickChart
                    bars={optCandles}
                    symbol={`${displayName} Premium`}
                    currentPrice={ltp}
                    isLiveMode={true}
                  />
                </div>
              ) : (
                <div className="flex-1 flex flex-col items-center justify-center text-center p-4">
                  <Activity className="w-7 h-7 text-[#FBBF24] mb-2" />
                  <div className="text-xs font-semibold text-[#F9FAFB] mb-1">Premium Candles</div>
                  <div className="text-xs text-[#9CA3AF]">{optCandlesReason || 'No premium candles available yet.'}</div>
                </div>
              )
            )}

            {activeChartTab === 'payoff' && (
              payoffData ? (
                <div className="flex-1 min-h-0 flex flex-col">
                  <div className="text-[11px] font-mono text-[#D1D5DB] mb-2 flex justify-between">
                    <span>Payoff at Expiry</span>
                    <span>BE: ₹{payoffData.breakeven} | Max Loss: ₹{payoffData.maxLoss.toLocaleString('en-IN')}</span>
                  </div>
                  <div className="flex-1 min-h-[240px]">
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={payoffData.points}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#2A313C" />
                        <XAxis dataKey="spot" stroke="#9CA3AF" fontSize={10} />
                        <YAxis stroke="#9CA3AF" fontSize={10} />
                        <Tooltip
                          contentStyle={{ backgroundColor: '#11161F', borderColor: '#2A313C', fontSize: 11 }}
                          formatter={(val) => [`₹${Number(val).toFixed(2)}`, 'P&L at Expiry']}
                          labelFormatter={(lbl) => `${uConfig.symbol} @ ₹${lbl}`}
                        />
                        <ReferenceLine y={0} stroke="#9CA3AF" strokeDasharray="3 3" />
                        <Area type="monotone" dataKey="pnl" stroke="#3B82F6" fill="#3B82F6" fillOpacity={0.2} />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              ) : (
                <div className="flex-1 flex items-center justify-center text-xs text-[#9CA3AF]">
                  Payoff data unavailable for this contract.
                </div>
              )
            )}

            {activeChartTab === 'oi' && (
              strikeChartData.length > 0 ? (
                <div className="flex-1 min-h-[240px]">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={strikeChartData}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#2A313C" />
                      <XAxis dataKey="strike" stroke="#9CA3AF" fontSize={10} />
                      <YAxis stroke="#9CA3AF" fontSize={10} tickFormatter={fmtCompactOI} />
                      <Tooltip contentStyle={{ backgroundColor: '#11161F', borderColor: '#2A313C', fontSize: 11 }} />
                      <Legend wrapperStyle={{ fontSize: 11 }} />
                      {chain?.atm_strike != null && (
                        <ReferenceLine x={chain.atm_strike} stroke="#60A5FA" strokeDasharray="4 4" label={{ value: 'ATM', fill: '#60A5FA', fontSize: 10 }} />
                      )}
                      <Bar dataKey="callOI" name="Call OI" fill="#34D399" />
                      <Bar dataKey="putOI" name="Put OI" fill="#F87171" />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              ) : (
                <div className="flex-1 flex items-center justify-center text-xs text-[#9CA3AF]">No OI data available.</div>
              )
            )}

            {activeChartTab === 'spot' && (
              spotCandles.length > 0 ? (
                <div className="flex-1 min-h-0">
                  <CandlestickChart
                    bars={spotCandles}
                    symbol={`${uConfig.symbol} Spot`}
                    currentPrice={chain?.spot_price}
                    isLiveMode={true}
                  />
                </div>
              ) : (
                <div className="flex-1 flex flex-col items-center justify-center text-center p-4">
                  <BarChart3 className="w-7 h-7 text-[#60A5FA] mb-2" />
                  <div className="text-xs font-semibold text-[#F9FAFB] mb-1">{uConfig.display_name} Spot Candles</div>
                  <div className="text-xs text-[#9CA3AF]">{spotCandlesReason || 'No intraday spot candles available yet.'}</div>
                </div>
              )
            )}

            {activeChartTab === 'iv' && hasIVData && (
              <div className="flex-1 min-h-[240px]">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={strikeChartData}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#2A313C" />
                    <XAxis dataKey="strike" stroke="#9CA3AF" fontSize={10} />
                    <YAxis stroke="#9CA3AF" fontSize={10} />
                    <Tooltip contentStyle={{ backgroundColor: '#11161F', borderColor: '#2A313C', fontSize: 11 }} />
                    <Legend wrapperStyle={{ fontSize: 11 }} />
                    {chain?.atm_strike != null && (
                      <ReferenceLine x={chain.atm_strike} stroke="#60A5FA" strokeDasharray="4 4" />
                    )}
                    <Line type="monotone" dataKey="callIV" name="Call IV %" stroke="#34D399" dot={false} connectNulls />
                    <Line type="monotone" dataKey="putIV" name="Put IV %" stroke="#F87171" dot={false} connectNulls />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            )}
          </div>
        </div>

        {/* Right (Desktop >= 1024px): Order Ticket + Open Position */}
        <div className="hidden lg:flex lg:col-span-4 flex-col gap-3 min-h-0 overflow-y-auto">
          <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-4">
            <h3 className="text-xs font-bold uppercase tracking-wider text-[#F9FAFB] mb-3 pb-2 border-b border-[#2A313C]">
              Buy Option (Long Only)
            </h3>
            {orderTicketBody}
          </div>

          {openPosition && (
            <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-4 space-y-2.5 text-xs font-mono">
              <div className="flex items-center justify-between border-b border-[#2A313C] pb-2">
                <span className="font-sans font-bold text-[#F9FAFB]">Your Open Position</span>
                <button
                  onClick={handleClose}
                  disabled={closing}
                  className="px-2.5 py-1 rounded text-[11px] font-semibold bg-[#3A2E0F] text-loss border border-loss/40 hover:bg-[#EF4444] hover:text-white disabled:opacity-50"
                >
                  {closing ? 'Closing...' : 'Close'}
                </button>
              </div>
              <div className="flex justify-between">
                <span className="text-[#9CA3AF]">Lots / Qty</span>
                <span className="text-[#F9FAFB]">{openPosition.lots} ({openPosition.qty ?? openPosition.quantity})</span>
              </div>
              <div className="flex justify-between">
                <span className="text-[#9CA3AF]">Avg Premium</span>
                <span className="text-[#F9FAFB]">₹{fmtNum(openPosition.avg_price ?? openPosition.average_price)}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-[#9CA3AF]">Running P&L</span>
                <span className={`font-bold ${openPosition.running_pnl > 0 ? 'text-gain' : openPosition.running_pnl < 0 ? 'text-loss' : 'text-textTertiary'}`}>
                  {openPosition.running_pnl != null
                    ? `${fmtSignedINR(openPosition.running_pnl)} (${openPosition.running_pnl_pct >= 0 ? '+' : ''}${fmtNum(openPosition.running_pnl_pct)}%)`
                    : '-'}
                </span>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Phone/Tablet (< 1024px): Open Position card + sticky Buy button + bottom sheet */}
      {openPosition && (
        <div className="lg:hidden bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3.5 mb-14 text-xs font-mono flex items-center justify-between gap-3">
          <div>
            <div className="font-sans font-bold text-[#F9FAFB]">Open Position: {openPosition.lots} lot ({openPosition.qty ?? openPosition.quantity})</div>
            <div className={openPosition.running_pnl > 0 ? 'text-gain font-semibold' : openPosition.running_pnl < 0 ? 'text-loss font-semibold' : 'text-textTertiary'}>
              Running P&L: {openPosition.running_pnl != null ? fmtSignedINR(openPosition.running_pnl) : '-'}
            </div>
          </div>
          <button
            onClick={handleClose}
            disabled={closing}
            className="px-3 py-1.5 rounded text-xs font-semibold bg-[#3A2E0F] text-loss border border-loss/40"
          >
            {closing ? 'Closing...' : 'Close'}
          </button>
        </div>
      )}

      <div className="lg:hidden fixed bottom-0 left-0 right-0 z-30 bg-[#11161F] border-t border-[#2A313C] p-3 flex items-center justify-between gap-3">
        <div className="text-xs font-mono">
          <div className="text-[#9CA3AF]">Premium</div>
          <div className="font-bold text-[#F9FAFB]">{ticketPrem > 0 ? `₹${ticketPrem.toFixed(2)}` : '-'}</div>
        </div>
        <button
          onClick={() => setMobileSheetOpen(true)}
          disabled={!marketOpen || ticketPrem <= 0}
          className="px-5 py-2 rounded-lg bg-[#064E3B] text-gain border border-[#34D399]/40 text-xs font-bold disabled:opacity-40"
        >
          {marketOpen ? 'Buy Option' : 'Market Closed'}
        </button>
      </div>

      {mobileSheetOpen && (
        <div className="lg:hidden fixed inset-0 z-50 bg-black/70 flex items-end">
          <div className="bg-[#1A1F29] border-t border-[#2A313C] rounded-t-2xl w-full p-4 max-h-[85vh] overflow-y-auto space-y-3">
            <div className="flex items-center justify-between border-b border-[#2A313C] pb-2.5">
              <h3 className="text-sm font-bold text-[#F9FAFB]">Buy {displayName}</h3>
              <button onClick={() => setMobileSheetOpen(false)} className="text-[#9CA3AF] p-1">
                <X className="w-4 h-4" />
              </button>
            </div>
            {orderTicketBody}
          </div>
        </div>
      )}
    </div>
  );
}
