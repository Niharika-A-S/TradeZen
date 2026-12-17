import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import { ArrowLeft, AlertCircle, Clock, RefreshCw, Layers } from 'lucide-react';
import { api } from '../../api';
import {
  resolveUnderlyingConfig,
  formatTimeIST,
  fmtNum,
  fmtCompactOI,
  computeDaysToExpiry,
} from './optionsConfig';

export default function OptionChainView({
  underlying = 'reliance',
  isLiveMode = false,
  onSwitchToLive,
  onBack,
  onSelectContract,
}) {
  const uConfig = resolveUnderlyingConfig(underlying);
  const [expiries, setExpiries] = useState([]);
  const [selectedExpiry, setSelectedExpiry] = useState('');
  const [chain, setChain] = useState(null);
  const [chainLoading, setChainLoading] = useState(false);
  const [chainError, setChainError] = useState(null);
  const [showAllStrikes, setShowAllStrikes] = useState(false);

  const atmRowRef = useRef(null);
  const scrollContainerRef = useRef(null);

  useEffect(() => {
    if (!isLiveMode || !uConfig) return;
    let active = true;
    api.getOptionExpiries(uConfig.symbol)
      .then((res) => {
        if (!active) return;
        const list = Array.isArray(res?.expiries) ? res.expiries : [];
        setExpiries(list);
        if (list.length > 0 && (!selectedExpiry || !list.includes(selectedExpiry))) {
          setSelectedExpiry(list[0]);
        }
        if (!res?.ok && res?.detail) {
          setChainError(res.detail);
        }
      })
      .catch((err) => {
        if (active) setChainError(err.message || 'Failed to load option expiries.');
      });
    return () => { active = false; };
  }, [isLiveMode, uConfig?.symbol]);

  const loadChain = useCallback(async (expiryToLoad, showSpinner = false) => {
    if (!isLiveMode || !uConfig) return;
    if (showSpinner) setChainLoading(true);
    try {
      const res = await api.getOptionChain(uConfig.symbol, expiryToLoad || undefined);
      setChain(res);
      if (Array.isArray(res?.expiries) && res.expiries.length > 0) {
        setExpiries(res.expiries);
        if (!expiryToLoad && res.expiry) {
          setSelectedExpiry(res.expiry);
        }
      }
      if (!res?.ok) {
        setChainError(res?.detail || res?.reason || 'Option chain unavailable.');
      } else {
        setChainError(null);
      }
    } catch (err) {
      setChainError(err.message || 'Failed to fetch option chain.');
    } finally {
      if (showSpinner) setChainLoading(false);
    }
  }, [isLiveMode, uConfig?.symbol]);

  useEffect(() => {
    if (!isLiveMode || !uConfig) return;
    loadChain(selectedExpiry, true);
    const timer = setInterval(() => loadChain(selectedExpiry, false), 5000);
    return () => clearInterval(timer);
  }, [isLiveMode, uConfig?.symbol, selectedExpiry, loadChain]);

  const visibleRows = useMemo(() => {
    const rows = chain?.rows || [];
    if (showAllStrikes || rows.length <= 21) return rows;
    const atmIdx = rows.findIndex((r) => r.is_atm);
    const center = atmIdx >= 0 ? atmIdx : Math.floor(rows.length / 2);
    const start = Math.max(0, center - 10);
    const end = Math.min(rows.length, center + 11);
    return rows.slice(start, end);
  }, [chain?.rows, showAllStrikes]);

  // Auto-centre on ATM row on load and when expiry changes
  useEffect(() => {
    if (atmRowRef.current && scrollContainerRef.current) {
      const container = scrollContainerRef.current;
      const rowEl = atmRowRef.current;
      const offsetTop = rowEl.offsetTop - container.clientHeight / 2 + rowEl.clientHeight / 2;
      container.scrollTo({ top: Math.max(0, offsetTop), behavior: 'auto' });
    }
  }, [chain?.expiry, visibleRows.length]);

  if (!uConfig) {
    return (
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-xl p-8 text-center max-w-xl mx-auto my-8">
        <AlertCircle className="w-10 h-10 text-loss mx-auto mb-3" />
        <h2 className="text-base font-bold text-[#F9FAFB] mb-2">Unknown Underlying</h2>
        <p className="text-xs text-[#9CA3AF] mb-4">The requested option underlying is not supported.</p>
        {onBack && (
          <button
            onClick={onBack}
            className="px-4 py-2 rounded-lg bg-[#1E3A5F] text-[#60A5FA] border border-[#3B82F6]/30 text-xs font-semibold"
          >
            Back to Options
          </button>
        )}
      </div>
    );
  }

  if (!isLiveMode) {
    return (
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-xl p-8 text-center max-w-2xl mx-auto my-8">
        <Clock className="w-10 h-10 text-[#FBBF24] mx-auto mb-3" />
        <h2 className="text-lg font-bold text-[#F9FAFB] mb-2">{uConfig.display_name} ({uConfig.symbol})</h2>
        <p className="text-sm text-[#D1D5DB] mb-4">Options are available in Live mode only</p>
        <p className="text-xs text-[#9CA3AF] mb-5">
          Historical replay option chain data is not available. Switch to Live Market mode to view the live option chain.
        </p>
        <div className="flex items-center justify-center gap-3">
          {onBack && (
            <button
              onClick={onBack}
              className="px-4 py-2 rounded-lg bg-[#0E1116] text-[#D1D5DB] border border-[#2A313C] text-xs font-semibold"
            >
              Back
            </button>
          )}
          {onSwitchToLive && (
            <button
              onClick={onSwitchToLive}
              className="px-4 py-2 rounded-lg bg-[#064E3B] text-gain border border-[#34D399]/40 hover:bg-[#059669] hover:text-white text-xs font-semibold transition-colors"
            >
              Switch to Live Market
            </button>
          )}
        </div>
      </div>
    );
  }

  const marketOpen = Boolean(chain?.market_open);
  const priceStatus = chain?.price_status || 'unavailable';
  const dte = computeDaysToExpiry(chain?.expiry || selectedExpiry);
  const lotSize = chain?.lot_size;

  return (
    <div className="flex flex-col h-full min-h-0 gap-2.5">
      {/* Compact Header */}
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg p-3 flex flex-wrap items-center justify-between gap-3 shrink-0 font-mono">
        <div className="flex items-center gap-2.5">
          {onBack && (
            <button
              onClick={onBack}
              className="p-1.5 rounded bg-[#0E1116] border border-[#2A313C] text-[#D1D5DB] hover:text-white hover:border-[#3B82F6]"
              title="Back to Options"
            >
              <ArrowLeft className="w-4 h-4" />
            </button>
          )}
          <div>
            <div className="flex items-center gap-2 flex-wrap font-sans">
              <h2 className="text-sm font-bold text-[#F9FAFB]">{uConfig.display_name}</h2>
              <span className="text-[11px] font-mono px-1.5 py-0.5 rounded bg-[#0E1116] text-[#9CA3AF] border border-[#2A313C]">
                {uConfig.symbol}
              </span>
              <span
                className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider ${
                  marketOpen
                    ? 'bg-[#064E3B] text-gain border border-[#34D399]/30'
                    : 'bg-[#3A2E0F] text-[#FBBF24] border border-[#F59E0B]/40'
                }`}
              >
                {marketOpen ? 'Market Open' : 'Last Close'}
              </span>
            </div>
            <div className="text-[11px] text-[#9CA3AF] mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5">
              <span>
                Spot:{' '}
                <strong className="text-[#F9FAFB]">
                  {chain?.spot_price != null ? `₹${fmtNum(chain.spot_price)}` : '-'}
                </strong>
              </span>
              <span>
                PCR: <strong className="text-[#60A5FA]">{chain?.pcr != null ? fmtNum(chain.pcr, 3) : '-'}</strong>
              </span>
              <span>
                DTE: <strong className="text-[#F9FAFB]">{dte !== null ? `${dte}d` : '-'}</strong>
                {lotSize ? ` (Lot ${lotSize})` : ''}
              </span>
              <span>Updated: {formatTimeIST(chain?.last_updated)}</span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <select
            aria-label="Expiry"
            value={selectedExpiry}
            onChange={(e) => setSelectedExpiry(e.target.value)}
            className="bg-[#0E1116] text-[#F9FAFB] border border-[#2A313C] rounded px-2.5 py-1.5 text-xs focus:outline-none focus:border-[#3B82F6]"
          >
            {expiries.length === 0 ? (
              <option value="">No expiries</option>
            ) : (
              expiries.map((exp) => (
                <option key={exp} value={exp}>{exp}</option>
              ))
            )}
          </select>

          {(chain?.rows?.length || 0) > 21 && (
            <button
              onClick={() => setShowAllStrikes((v) => !v)}
              className="px-2.5 py-1.5 text-[11px] rounded bg-[#0E1116] text-[#60A5FA] border border-[#3B82F6]/30 hover:bg-[#1E3A5F]"
            >
              {showAllStrikes ? 'ATM ± 10' : `Show more (${chain.rows.length})`}
            </button>
          )}

          <button
            onClick={() => loadChain(selectedExpiry, true)}
            className="p-1.5 rounded bg-[#0E1116] border border-[#2A313C] text-[#9CA3AF] hover:text-white"
            title="Refresh Option Chain"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${chainLoading ? 'animate-spin' : ''}`} />
          </button>
        </div>
      </div>

      {chainError && (
        <div className="bg-[#3A2E0F] border border-[#F59E0B]/40 rounded-lg p-2.5 flex items-center gap-2 text-xs text-[#FBBF24] shrink-0">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{chainError}</span>
        </div>
      )}

      {/* Option Chain Table — fills remaining viewport height and scrolls inside itself */}
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-lg overflow-hidden flex-1 min-h-0 flex flex-col">
        <div className="px-3.5 py-2 bg-[#11161F] border-b border-[#2A313C] flex items-center justify-between shrink-0">
          <div className="flex items-center gap-2">
            <Layers className="w-3.5 h-3.5 text-[#60A5FA]" />
            <span className="text-[11px] font-semibold uppercase tracking-wider text-[#F9FAFB]">
              Option Chain — Calls | Strike | Puts
            </span>
            {priceStatus === 'last_close' && (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-[#3A2E0F] text-[#FBBF24]">Last close</span>
            )}
          </div>
          <span className="text-[11px] text-[#9CA3AF] hidden sm:inline">
            Click any Call or Put row to open contract & charts
          </span>
        </div>

        <div ref={scrollContainerRef} className="flex-1 min-h-0 overflow-auto">
          {chainLoading && !chain ? (
            <div className="p-6 space-y-2.5">
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-full" />
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-5/6" />
              <div className="h-5 bg-[#2A313C]/40 rounded animate-pulse w-full" />
            </div>
          ) : visibleRows.length === 0 ? (
            <div className="p-8 text-center text-xs text-[#9CA3AF] font-mono">
              {chainError || 'No option chain rows available.'}
            </div>
          ) : (
            <table className="w-full text-[11px] font-mono border-collapse min-w-[900px]">
              <thead className="sticky top-0 z-20 bg-[#0E1116]">
                <tr className="text-[#9CA3AF] border-b border-[#2A313C] text-[10px] uppercase">
                  <th colSpan={7} className="py-1.5 px-2 text-center text-gain border-r border-[#2A313C]">CALLS (CE)</th>
                  <th className="py-1.5 px-2 text-center text-[#F9FAFB] border-r border-[#2A313C] sticky left-0 z-30 bg-[#0E1116]">STRIKE</th>
                  <th colSpan={7} className="py-1.5 px-2 text-center text-loss">PUTS (PE)</th>
                </tr>
                <tr className="bg-[#11161F] text-[#9CA3AF] border-b border-[#2A313C] text-[10px]">
                  <th className="py-2 px-2 text-right">OI</th>
                  <th className="py-2 px-2 text-right">Vol</th>
                  <th className="py-2 px-2 text-right">IV</th>
                  <th className="py-2 px-2 text-right">Delta</th>
                  <th className="py-2 px-2 text-right">Bid</th>
                  <th className="py-2 px-2 text-right">Ask</th>
                  <th className="py-2 px-2 text-right border-r border-[#2A313C]">LTP</th>
                  <th className="py-2 px-3 text-center border-r border-[#2A313C] sticky left-0 z-30 bg-[#11161F]">Strike</th>
                  <th className="py-2 px-2 text-left">LTP</th>
                  <th className="py-2 px-2 text-right">Bid</th>
                  <th className="py-2 px-2 text-right">Ask</th>
                  <th className="py-2 px-2 text-right">Delta</th>
                  <th className="py-2 px-2 text-right">IV</th>
                  <th className="py-2 px-2 text-right">Vol</th>
                  <th className="py-2 px-2 text-right">OI</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#2A313C]">
                {visibleRows.map((row) => {
                  const ce = row.call;
                  const pe = row.put;
                  const ceItmBg = ce?.itm ? 'bg-[#1E3A5F]/20' : '';
                  const peItmBg = pe?.itm ? 'bg-[#1E3A5F]/20' : '';
                  const ceLtp = ce?.ltp ?? ce?.close_price;
                  const peLtp = pe?.ltp ?? pe?.close_price;

                  return (
                    <tr
                      key={row.strike_price}
                      ref={row.is_atm ? atmRowRef : null}
                      className={row.is_atm ? 'bg-[#3B82F6]/15 border-y border-[#3B82F6]/50' : 'hover:bg-[#0E1116]/40'}
                    >
                      {/* CALLS */}
                      <td onClick={() => ce && onSelectContract(ce)} className={`py-2 px-2 text-right text-[#9CA3AF] cursor-pointer ${ceItmBg}`}>{fmtCompactOI(ce?.oi)}</td>
                      <td onClick={() => ce && onSelectContract(ce)} className={`py-2 px-2 text-right text-[#9CA3AF] cursor-pointer ${ceItmBg}`}>{fmtCompactOI(ce?.volume)}</td>
                      <td onClick={() => ce && onSelectContract(ce)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${ceItmBg}`}>{ce?.iv != null ? `${fmtNum(ce.iv, 1)}%` : '-'}</td>
                      <td onClick={() => ce && onSelectContract(ce)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${ceItmBg}`}>{fmtNum(ce?.delta, 2)}</td>
                      <td onClick={() => ce && onSelectContract(ce)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${ceItmBg}`}>{fmtNum(ce?.bid_price)}</td>
                      <td onClick={() => ce && onSelectContract(ce)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${ceItmBg}`}>{fmtNum(ce?.ask_price)}</td>
                      <td
                        onClick={() => ce && onSelectContract(ce)}
                        className={`py-2 px-2 text-right border-r border-[#2A313C] cursor-pointer font-semibold text-[#F9FAFB] hover:text-[#60A5FA] ${ceItmBg}`}
                      >
                        {ceLtp != null ? `₹${fmtNum(ceLtp)}` : '-'}
                      </td>

                      {/* STICKY STRIKE */}
                      <td className="py-2 px-3 text-center font-bold text-[#F9FAFB] bg-[#0E1116] border-r border-[#2A313C] sticky left-0 z-10">
                        <span>{row.strike_price}</span>
                        {row.is_atm && (
                          <span className="ml-1 text-[9px] px-1 py-0.2 rounded bg-[#3B82F6] text-white">ATM</span>
                        )}
                      </td>

                      {/* PUTS */}
                      <td
                        onClick={() => pe && onSelectContract(pe)}
                        className={`py-2 px-2 text-left cursor-pointer font-semibold text-[#F9FAFB] hover:text-[#60A5FA] ${peItmBg}`}
                      >
                        {peLtp != null ? `₹${fmtNum(peLtp)}` : '-'}
                      </td>
                      <td onClick={() => pe && onSelectContract(pe)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${peItmBg}`}>{fmtNum(pe?.bid_price)}</td>
                      <td onClick={() => pe && onSelectContract(pe)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${peItmBg}`}>{fmtNum(pe?.ask_price)}</td>
                      <td onClick={() => pe && onSelectContract(pe)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${peItmBg}`}>{fmtNum(pe?.delta, 2)}</td>
                      <td onClick={() => pe && onSelectContract(pe)} className={`py-2 px-2 text-right text-[#D1D5DB] cursor-pointer ${peItmBg}`}>{pe?.iv != null ? `${fmtNum(pe.iv, 1)}%` : '-'}</td>
                      <td onClick={() => pe && onSelectContract(pe)} className={`py-2 px-2 text-right text-[#9CA3AF] cursor-pointer ${peItmBg}`}>{fmtCompactOI(pe?.volume)}</td>
                      <td onClick={() => pe && onSelectContract(pe)} className={`py-2 px-2 text-right text-[#9CA3AF] cursor-pointer ${peItmBg}`}>{fmtCompactOI(pe?.oi)}</td>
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
