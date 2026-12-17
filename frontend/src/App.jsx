import React, { useState, useEffect, useCallback } from 'react';
import Header from './components/Header';
import TradingView from './components/TradingView';
import PortfolioView from './components/PortfolioView';
import AlertsPanel from './components/AlertsPanel';
import RulesModal from './components/RulesModal';
import AuthModal from './components/AuthModal';
import DynamicAuthPage from './components/DynamicAuthPage';
import ErrorBoundary from './components/ErrorBoundary';
import { ChatFeature } from './features/chat';
import { ScenarioPracticeView } from './features/scenarios';
import {
  OptionsUnderlyingsView,
  OptionChainView,
  OptionContractView,
} from './features/options';
import { useAlerts } from './useAlerts';
import { api } from './api';
import { usePaperTrading, paperStore } from './paperTradingStore';

function parseAppRoute(pathname = window.location.pathname, search = window.location.search) {
  const clean = pathname.replace(/\/+$/, '') || '/';
  if (clean === '/scenarios') {
    return { mainTab: 'scenarios', underlying: null, contract: null, expiry: '' };
  }
  if (clean === '/options') {
    return { mainTab: 'options', underlying: null, contract: null, expiry: '' };
  }
  const optMatch = clean.match(/^\/options\/([^/]+)(?:\/(.+))?$/);
  if (optMatch) {
    const underlying = decodeURIComponent(optMatch[1]);
    const contract = optMatch[2] ? decodeURIComponent(optMatch[2]) : null;
    const params = new URLSearchParams(search || '');
    const expiry = params.get('expiry') || '';
    return { mainTab: 'options', underlying, contract, expiry };
  }
  return { mainTab: 'paper', underlying: null, contract: null, expiry: '' };
}

export default function App() {
  const [currentUser, setCurrentUser] = useState(null);
  const [isAuthChecking, setIsAuthChecking] = useState(true);
  const [isAuthModalOpen, setIsAuthModalOpen] = useState(false);
  const [routeState, setRouteState] = useState(() => parseAppRoute());
  const activeMainTab = routeState.mainTab;

  const navigateTo = useCallback((path) => {
    if (window.location.pathname + window.location.search !== path) {
      window.history.pushState({}, '', path);
    }
    setRouteState(parseAppRoute(window.location.pathname, window.location.search));
  }, []);

  useEffect(() => {
    const onPopState = () => {
      setRouteState(parseAppRoute(window.location.pathname, window.location.search));
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const setActiveMainTab = useCallback((tab) => {
    if (tab === 'options') navigateTo('/options');
    else if (tab === 'scenarios') navigateTo('/scenarios');
    else navigateTo('/');
  }, [navigateTo]);

  const [symbols, setSymbols] = useState(['INFY', 'RELIANCE', 'TCS', 'HDFCBANK', 'SBIN']);
  const [selectedSymbol, setSelectedSymbol] = useState('INFY');
  const [clockStatus, setClockStatus] = useState(null);
  const [isLoadingClock, setIsLoadingClock] = useState(false);
  const [currentPrice, setCurrentPrice] = useState(null);
  const [bars, setBars] = useState([]);
  const [livePrices, setLivePrices] = useState({});
  const [userRules, setUserRules] = useState(null);

  const [isRulesModalOpen, setIsRulesModalOpen] = useState(false);
  const [aiScanning, setAiScanning] = useState(false);

  // Active user ID (dynamic based on logged in user or default 1)
  const activeUserId = currentUser ? currentUser.id : 1;

  // Single Source of Truth Paper Trading Store
  const {
    account,
    totals,
    positions,
    trades,
    isLoading: isPortfolioLoading,
    hasLoaded: hasPortfolioLoaded,
    error: portfolioError,
    lastOrderToast,
    refresh: refreshPortfolio,
    clearToast,
    handleOrderResult,
  } = usePaperTrading(activeUserId);

  // WebSocket hook for live alerts
  const { alerts, status: wsStatus, clearAlerts, dismissAlert } = useAlerts(activeUserId);

  // Check saved authentication session on mount (refresh must NOT log user out)
  useEffect(() => {
    const savedUserStr = localStorage.getItem('tradezen_user');
    const token = localStorage.getItem('tradezen_token');
    if (savedUserStr && token) {
      try {
        const parsed = JSON.parse(savedUserStr);
        setCurrentUser(parsed);
        // Verify with /auth/me (only clear session on 401/unauthorized, never on transient network errors)
        api.getMe()
          .then((res) => {
            if (res.user) {
              setCurrentUser(res.user);
              localStorage.setItem('tradezen_user', JSON.stringify(res.user));
            }
            if (res.rules) setUserRules(res.rules);
          })
          .catch((err) => {
            const msg = String(err?.message || '').toLowerCase();
            if (msg.includes('401') || msg.includes('unauthorized') || msg.includes('authentication required')) {
              localStorage.removeItem('tradezen_token');
              localStorage.removeItem('tradezen_user');
              paperStore.clear();
              setCurrentUser(null);
            }
          })
          .finally(() => {
            setIsAuthChecking(false);
          });
      } catch (e) {
        console.warn('Error reading saved user session:', e);
        setIsAuthChecking(false);
      }
    } else {
      setIsAuthChecking(false);
    }
  }, []);

  // Fetch tradable symbols
  useEffect(() => {
    api.getSymbols()
      .then((data) => {
        if (Array.isArray(data) && data.length > 0) setSymbols(data);
      })
      .catch((err) => console.warn('Could not fetch symbols:', err));
  }, []);

  // Fetch user rules for active user
  useEffect(() => {
    if (!currentUser) return;
    api.getRules(activeUserId)
      .then((rules) => setUserRules(rules))
      .catch((err) => console.warn('Could not fetch rules:', err));
  }, [activeUserId, currentUser]);

  // Refresh clock state
  const refreshClock = useCallback(async () => {
    try {
      const clockData = await api.getClock();
      setClockStatus(clockData);
      return clockData;
    } catch (err) {
      console.warn('Clock fetch error:', err);
      return null;
    }
  }, []);

  // Refresh market data for selected symbol & time
  const refreshMarketData = useCallback(async (sym = selectedSymbol, clock = clockStatus) => {
    try {
      if (clock?.mode === 'LIVE') {
        // In LIVE mode: candles come from GET /live/candles
        try {
          const candleData = await api.getLiveCandles(sym, 300);
          if (candleData?.candles) {
            const mappedBars = candleData.candles.map((c) => ({
              ...c,
              timestamp: c.time ? c.time.replace('T', ' ').slice(0, 19) : '',
            }));
            setBars(mappedBars);
          } else {
            setBars([]);
          }
        } catch (candleErr) {
          console.warn('Live candles fetch error:', candleErr);
          setBars([]);
        }

        try {
          const livePriceData = await api.getLivePrice(sym);
          if (livePriceData?.ok && livePriceData?.ltp) {
            setCurrentPrice({
              symbol: sym,
              close: livePriceData.ltp,
              open: livePriceData.open || livePriceData.ltp,
              high: livePriceData.high || livePriceData.ltp,
              low: livePriceData.low || livePriceData.ltp,
              volume: livePriceData.volume || 0,
              timestamp: livePriceData.last_trade_time || livePriceData.ltt,
            });
          } else {
            setCurrentPrice(null);
          }
        } catch {
          setCurrentPrice(null);
        }
        return;
      }

      // In REPLAY mode: fetch historical price and bars
      const priceQuote = await api.getPrice(sym);
      setCurrentPrice(priceQuote);

      const currentTimeStr = clock?.current_time || '2022-03-10 15:30:00';
      const replayDate = clock?.replay_date || currentTimeStr.split(' ')[0] || '2022-03-10';
      const startTime = `${replayDate} 09:15`;
      const endTime = currentTimeStr.slice(0, 16);

      const barList = await api.getBars(sym, startTime, endTime, 500);
      setBars(barList);
    } catch (err) {
      console.warn('Market data fetch error:', err);
    }
  }, [selectedSymbol, clockStatus]);

  // LIVE mode only: poll GET /live/prices every 2.5 seconds (updates Watchlist & open positions)
  useEffect(() => {
    if (clockStatus?.mode !== 'LIVE') return;

    let isMounted = true;
    const pollLivePrices = async () => {
      try {
        const prices = await api.getLivePrices();
        if (!isMounted) return;
        setLivePrices(prices || {});
        if (paperStore.getState().positions.length > 0) {
          paperStore.updateLivePrices(prices || {});
        }

        const selectedLive = prices?.[selectedSymbol];
        if (selectedLive?.ok && selectedLive?.ltp) {
          setCurrentPrice({
            symbol: selectedSymbol,
            close: selectedLive.ltp,
            open: selectedLive.open || selectedLive.ltp,
            high: selectedLive.high || selectedLive.ltp,
            low: selectedLive.low || selectedLive.ltp,
            volume: selectedLive.volume || 0,
            timestamp: selectedLive.last_trade_time || selectedLive.ltt || new Date().toISOString(),
          });
        } else if (selectedLive && !selectedLive.ok) {
          setCurrentPrice(null);
        }
      } catch (err) {
        console.warn('Live prices poll error:', err);
      }
    };

    pollLivePrices();
    const interval = setInterval(pollLivePrices, 2500);
    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, [clockStatus?.mode, selectedSymbol]);

  // LIVE mode only: poll GET /options/reliance/quotes every 3 seconds while open option positions exist
  useEffect(() => {
    if (clockStatus?.mode !== 'LIVE' || !clockStatus?.is_market_open) return;
    const optionKeys = (positions || [])
      .filter((p) => (p.instrument_type === 'CE' || p.instrument_type === 'PE') && p.instrument_key)
      .map((p) => p.instrument_key);
    if (optionKeys.length === 0) return;

    let isMounted = true;
    const pollOptionQuotes = async () => {
      try {
        const res = await api.getRelianceOptionQuotes(optionKeys);
        if (!isMounted) return;
        if (res?.quotes) {
          paperStore.updateOptionQuotes(res.quotes);
        }
      } catch (err) {
        console.warn('Option quotes poll error:', err);
      }
    };

    pollOptionQuotes();
    const interval = setInterval(pollOptionQuotes, 3000);
    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, [clockStatus?.mode, clockStatus?.is_market_open, positions]);

  // Refresh on window focus to ensure P&L and positions stay fresh
  useEffect(() => {
    const handleFocus = () => {
      refreshPortfolio();
    };
    window.addEventListener('focus', handleFocus);
    return () => window.removeEventListener('focus', handleFocus);
  }, [refreshPortfolio]);

  // Auth event handlers
  const handleAuthSuccess = (user) => {
    paperStore.clear();
    setCurrentUser(user);
    if (user?.id) {
      api.getRules(user.id).then(setUserRules).catch(console.warn);
      refreshClock().then((clock) => {
        refreshMarketData(selectedSymbol, clock);
        paperStore.fetchAll(user.id).catch(console.warn);
      });
    }
  };

  const handleLogout = () => {
    api.logout().catch(() => {});
    localStorage.removeItem('tradezen_token');
    localStorage.removeItem('tradezen_user');
    paperStore.clear();
    setCurrentUser(null);
  };

  // Initial load & login load: restore clock mode/replay time before fetching portfolio & market bars
  useEffect(() => {
    if (!currentUser) return;
    refreshClock().then((clock) => {
      refreshMarketData(selectedSymbol, clock);
      refreshPortfolio();
    });
  }, [activeUserId, currentUser]);

  // When selected symbol changes
  useEffect(() => {
    refreshMarketData(selectedSymbol, clockStatus);
  }, [selectedSymbol]);

  // Tick clock action
  const handleTickClock = async (minutes) => {
    setIsLoadingClock(true);
    try {
      const newClock = await api.tickClock(minutes);
      setClockStatus(newClock);
      await Promise.all([
        refreshMarketData(selectedSymbol, newClock),
        refreshPortfolio(),
      ]);
    } catch (err) {
      alert(`Clock error: ${err.message}`);
    } finally {
      setIsLoadingClock(false);
    }
  };

  // Switch market clock mode (REPLAY vs LIVE)
  const handleSwitchMode = async (mode) => {
    setIsLoadingClock(true);
    try {
      const payload = { mode };
      if (mode === 'REPLAY') {
        payload.replay_date = clockStatus?.replay_date || '2022-03-10';
        payload.start_time = '09:15';
        payload.end_time = '15:30';
      }
      const newClock = await api.setClockMode(payload);
      setClockStatus(newClock);
      await Promise.all([
        refreshMarketData(selectedSymbol, newClock),
        refreshPortfolio(),
      ]);
    } catch (err) {
      alert(`Failed to switch mode: ${err.message}`);
    } finally {
      setIsLoadingClock(false);
    }
  };

  // Switch replay date action
  const handleSwitchDate = async (newDate) => {
    setIsLoadingClock(true);
    try {
      const newClock = await api.setClockMode({
        mode: 'REPLAY',
        replay_date: newDate,
        start_time: '09:15',
        end_time: '15:30',
      });
      setClockStatus(newClock);
      await Promise.all([
        refreshMarketData(selectedSymbol, newClock),
        refreshPortfolio(),
      ]);
    } catch (err) {
      alert(`Failed to set replay date: ${err.message}`);
    } finally {
      setIsLoadingClock(false);
    }
  };

  // Run AI Risk Scan with XGBoost
  const handleRunAiPrediction = async () => {
    setAiScanning(true);
    try {
      const result = await api.predictRisk(activeUserId);
      const score = result.risk_score ?? result.violation_risk ?? 0;
      const riskPct = (score * 100).toFixed(1);
      if (result.is_high_risk || result.alert) {
        // High risk alert created and streamed over WebSocket
      } else {
        alert(`AI Risk Evaluation: ${riskPct}% risk (Under alert threshold of 50%). Behavioral pattern is disciplined.`);
      }
    } catch (err) {
      alert(`AI Model scan error: ${err.message}`);
    } finally {
      setAiScanning(false);
    }
  };

  // When order is successfully placed
  const handleOrderPlaced = (orderResult) => {
    handleOrderResult(orderResult, activeUserId);
    refreshMarketData(selectedSymbol, clockStatus);
  };

  // Close an open option position (sell to close only)
  const handleCloseOptionPosition = async (pos) => {
    if (!pos) return;
    const qty = pos.qty ?? pos.quantity ?? 0;
    const lots = pos.lots ?? (pos.lot_size > 1 ? Math.floor(qty / pos.lot_size) : qty);
    try {
      const res = await api.placeOrder({
        user_id: activeUserId,
        instrument_key: pos.instrument_key,
        symbol: pos.display_name || pos.symbol,
        side: 'SELL',
        order_type: 'MARKET',
        lots,
        quantity: qty,
        product_type: pos.product_type || 'CNC',
        apply_slippage: true,
      });
      handleOrderPlaced(res);
    } catch (err) {
      alert(`Could not close position: ${err.message}`);
    }
  };

  const handleOpenOptionContract = (pos) => {
    if (!pos?.instrument_key) return;
    const underlyingSlug = (pos.underlying || 'RELIANCE').toLowerCase();
    const expParam = pos.expiry ? `?expiry=${encodeURIComponent(pos.expiry)}` : '';
    navigateTo(`/options/${encodeURIComponent(underlyingSlug)}/${encodeURIComponent(pos.instrument_key)}${expParam}`);
  };

  // Loading Splash Screen while verifying existing auth token
  if (isAuthChecking) {
    return (
      <div className="min-h-screen bg-[#0E1116] flex items-center justify-center font-sans">
        <div className="flex flex-col items-center gap-3">
          <div className="w-12 h-12 rounded-2xl bg-gradient-to-br from-[#1E3A5F] to-[#0E1116] border border-[#3B82F6]/40 flex items-center justify-center shadow-lg shadow-[#3B82F6]/20 animate-pulse">
            <span className="text-[#3B82F6] font-extrabold text-xl">TZ</span>
          </div>
          <span className="text-xs text-[#9CA3AF] tracking-wider uppercase font-semibold">Loading TradeZen Platform...</span>
        </div>
      </div>
    );
  }

  // If user is not authenticated, display the Dynamic Signup / Login page
  if (!currentUser) {
    return <DynamicAuthPage onAuthSuccess={handleAuthSuccess} />;
  }

  return (
    <div className={`${activeMainTab === 'options' ? 'lg:h-screen lg:overflow-hidden' : 'min-h-screen'} bg-[#0E1116] text-[#F9FAFB] flex flex-col font-sans`}>
      {/* Top Header */}
      <Header
        clockStatus={clockStatus}
        wsStatus={wsStatus}
        onTickClock={handleTickClock}
        onSwitchDate={handleSwitchDate}
        onSwitchMode={handleSwitchMode}
        onOpenRules={() => setIsRulesModalOpen(true)}
        onRunAiPrediction={handleRunAiPrediction}
        isLoadingClock={isLoadingClock || aiScanning}
        currentUser={currentUser}
        onOpenAuth={() => setIsAuthModalOpen(true)}
        onLogout={handleLogout}
        activeMainTab={activeMainTab}
        onSelectMainTab={setActiveMainTab}
      />

      {/* Main Container */}
      {activeMainTab === 'paper' ? (
        <main className="flex-1 p-4 lg:p-6 max-w-[1600px] w-full mx-auto grid grid-cols-1 xl:grid-cols-12 gap-6">
          {/* Left Column (8 cols): Trading Chart, Order Entry, and Portfolio */}
          <section className="xl:col-span-8 flex flex-col gap-6">
            {/* Trading View */}
            <TradingView
              symbols={symbols}
              selectedSymbol={selectedSymbol}
              onSelectSymbol={setSelectedSymbol}
              currentPrice={currentPrice}
              bars={bars}
              onOrderPlaced={handleOrderPlaced}
              userRules={userRules}
              userId={activeUserId}
              isLiveMode={clockStatus?.mode === 'LIVE'}
              livePrices={livePrices}
            />

            {/* Portfolio & Trades */}
            <PortfolioView
              account={account}
              totals={totals}
              positions={positions}
              trades={trades}
              isLoading={isPortfolioLoading}
              hasLoaded={hasPortfolioLoaded}
              error={portfolioError}
              onRefreshPortfolio={refreshPortfolio}
              onClosePosition={handleCloseOptionPosition}
              onOpenOptionContract={handleOpenOptionContract}
              lastOrderToast={lastOrderToast}
              onClearToast={clearToast}
            />
          </section>

          {/* Right Column (4 cols): Live Behavioral Alerts & Coaching Feed */}
          <aside className="xl:col-span-4 flex flex-col gap-4">
            <AlertsPanel
              alerts={alerts}
              onClearAlerts={clearAlerts}
              onDismissAlert={dismissAlert}
            />
          </aside>
        </main>
      ) : activeMainTab === 'options' ? (
        <main className="flex-1 min-h-0 p-3 sm:p-4 lg:p-5 max-w-[1600px] w-full mx-auto flex flex-col">
          <ErrorBoundary fallbackTitle="Options Unavailable">
            {!routeState.underlying ? (
              <OptionsUnderlyingsView
                isLiveMode={clockStatus?.mode === 'LIVE'}
                onSwitchToLive={() => handleSwitchMode('LIVE')}
                onSelectUnderlying={(slug) => navigateTo(`/options/${encodeURIComponent(slug)}`)}
              />
            ) : !routeState.contract ? (
              <OptionChainView
                underlying={routeState.underlying}
                isLiveMode={clockStatus?.mode === 'LIVE'}
                onSwitchToLive={() => handleSwitchMode('LIVE')}
                onBack={() => navigateTo('/options')}
                onSelectContract={(leg) => {
                  const expParam = leg.expiry ? `?expiry=${encodeURIComponent(leg.expiry)}` : '';
                  navigateTo(
                    `/options/${encodeURIComponent(routeState.underlying)}/${encodeURIComponent(leg.instrument_key)}${expParam}`
                  );
                }}
              />
            ) : (
              <OptionContractView
                underlying={routeState.underlying}
                contractKey={routeState.contract}
                expiryHint={routeState.expiry}
                isLiveMode={clockStatus?.mode === 'LIVE'}
                onSwitchToLive={() => handleSwitchMode('LIVE')}
                onBackToChain={() => navigateTo(`/options/${encodeURIComponent(routeState.underlying)}`)}
                userId={activeUserId}
                cashAvailable={account?.cash ?? 1000000}
                positions={positions}
                onOrderPlaced={handleOrderPlaced}
                onClosePosition={handleCloseOptionPosition}
              />
            )}
          </ErrorBoundary>
        </main>
      ) : (
        <main className="flex-1 p-4 lg:p-6 max-w-[1600px] w-full mx-auto">
          <ErrorBoundary fallbackTitle="Scenario Simulation Unavailable">
            <ScenarioPracticeView currentUser={currentUser} />
          </ErrorBoundary>
        </main>
      )}

      {/* Rules Setup Modal */}
      <RulesModal
        isOpen={isRulesModalOpen}
        onClose={() => setIsRulesModalOpen(false)}
        userRules={userRules}
        onRulesUpdated={(updated) => setUserRules(updated)}
      />

      {/* Authentication Modal */}
      <AuthModal
        isOpen={isAuthModalOpen}
        onClose={() => setIsAuthModalOpen(false)}
        onAuthSuccess={handleAuthSuccess}
      />

      {/* TradeZen Coach Floating Assistant */}
      <ChatFeature />
    </div>
  );
}
