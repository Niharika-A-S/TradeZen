import React, { useState, useEffect } from 'react';
import { Clock, AlertCircle, ArrowRight, TrendingUp, TrendingDown } from 'lucide-react';
import { api } from '../../api';
import { fmtNum } from './optionsConfig';

export default function OptionsUnderlyingsView({
  isLiveMode = false,
  onSwitchToLive,
  onSelectUnderlying,
}) {
  const [underlyings, setUnderlyings] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!isLiveMode) return;
    let active = true;
    setLoading(true);
    api.getOptionUnderlyings()
      .then((res) => {
        if (!active) return;
        setUnderlyings(Array.isArray(res?.underlyings) ? res.underlyings : []);
        setError(null);
      })
      .catch((err) => {
        if (active) setError(err.message || 'Failed to load option underlyings.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => { active = false; };
  }, [isLiveMode]);

  if (!isLiveMode) {
    return (
      <div className="bg-[#1A1F29] border border-[#2A313C] rounded-xl p-8 text-center max-w-2xl mx-auto my-8">
        <Clock className="w-10 h-10 text-[#FBBF24] mx-auto mb-3" />
        <h2 className="text-lg font-bold text-[#F9FAFB] mb-2">Options</h2>
        <p className="text-sm text-[#D1D5DB] mb-4">Options are available in Live mode only</p>
        <p className="text-xs text-[#9CA3AF] mb-5">
          Historical replay option chain data is not available. Switch to Live Market mode to view live option chains and trade long calls/puts.
        </p>
        {onSwitchToLive && (
          <button
            onClick={onSwitchToLive}
            className="px-4 py-2 rounded-lg bg-[#064E3B] text-gain border border-[#34D399]/40 hover:bg-[#059669] hover:text-white text-xs font-semibold transition-colors"
          >
            Switch to Live Market
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-bold text-[#F9FAFB]">Options — Select Underlying</h2>
          <p className="text-xs text-[#9CA3AF]">Choose a supported stock to open its live option chain.</p>
        </div>
      </div>

      {error && (
        <div className="bg-[#3A2E0F] border border-[#F59E0B]/40 rounded-lg p-3 flex items-center gap-2 text-xs text-[#FBBF24]">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {loading && underlyings.length === 0 ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          <div className="h-32 bg-[#1A1F29] border border-[#2A313C] rounded-xl animate-pulse" />
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          {underlyings.map((item) => {
            const chg = item.change;
            const chgPct = item.change_pct;
            const isUp = chg != null && chg >= 0;
            return (
              <button
                key={item.symbol}
                onClick={() => onSelectUnderlying && onSelectUnderlying(item.symbol.toLowerCase())}
                className="text-left bg-[#1A1F29] hover:bg-[#1E2532] border border-[#2A313C] hover:border-[#3B82F6]/50 rounded-xl p-4 transition-all flex flex-col justify-between gap-3 group"
              >
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-sm font-bold text-[#F9FAFB] group-hover:text-[#60A5FA] transition-colors">
                      {item.display_name}
                    </div>
                    <div className="text-[11px] font-mono text-[#9CA3AF] mt-0.5">{item.symbol}</div>
                  </div>
                  <span
                    className={`px-2 py-0.5 rounded text-[10px] font-bold uppercase tracking-wider ${
                      item.market_open
                        ? 'bg-[#064E3B] text-gain border border-[#34D399]/30'
                        : 'bg-[#3A2E0F] text-[#FBBF24] border border-[#F59E0B]/40'
                    }`}
                  >
                    {item.market_open ? 'Market Open' : 'Last Close'}
                  </span>
                </div>

                <div className="flex items-end justify-between font-mono">
                  <div>
                    <div className="text-lg font-bold text-[#F9FAFB]">
                      {item.spot_price != null ? `₹${fmtNum(item.spot_price)}` : '-'}
                    </div>
                    {chg != null && (
                      <div className={`text-xs flex items-center gap-1 ${isUp ? 'text-gain' : 'text-loss'}`}>
                        {isUp ? <TrendingUp className="w-3 h-3" /> : <TrendingDown className="w-3 h-3" />}
                        <span>
                          {chg >= 0 ? '+' : ''}₹{fmtNum(chg)}
                          {chgPct != null ? ` (${chgPct >= 0 ? '+' : ''}${fmtNum(chgPct)}%)` : ''}
                        </span>
                      </div>
                    )}
                  </div>
                  <span className="text-xs text-[#60A5FA] flex items-center gap-1 font-sans font-semibold">
                    Option Chain <ArrowRight className="w-3.5 h-3.5" />
                  </span>
                </div>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
