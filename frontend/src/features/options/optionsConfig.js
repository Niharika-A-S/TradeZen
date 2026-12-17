export const SUPPORTED_UNDERLYINGS = [
  {
    symbol: 'RELIANCE',
    instrument_key: 'NSE_EQ|INE002A01018',
    display_name: 'Reliance Industries Ltd',
  },
  {
    symbol: 'INFY',
    instrument_key: 'NSE_EQ|INE009A01021',
    display_name: 'Infosys Ltd',
  },
];

export function resolveUnderlyingConfig(slug) {
  const q = (slug || '').trim().toUpperCase();
  return (
    SUPPORTED_UNDERLYINGS.find(
      (u) => u.symbol.toUpperCase() === q || u.instrument_key.toUpperCase() === q
    ) || null
  );
}

export function formatTimeIST(raw) {
  if (!raw) return '--:--:-- IST';
  try {
    const d = new Date(raw);
    if (!isNaN(d.getTime())) {
      return d.toLocaleTimeString('en-IN', { hour12: false, timeZone: 'Asia/Kolkata' }) + ' IST';
    }
    return String(raw);
  } catch {
    return String(raw);
  }
}

export function fmtNum(v, decimals = 2) {
  if (v === null || v === undefined || isNaN(v)) return '-';
  return Number(v).toFixed(decimals);
}

export function fmtCompactOI(v) {
  if (v === null || v === undefined || isNaN(v)) return '-';
  const n = Number(v);
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(Math.round(n));
}

export function fmtSignedINR(v) {
  if (v === null || v === undefined || isNaN(v)) return '-';
  const n = Number(v);
  const sign = n > 0 ? '+Rs ' : n < 0 ? '-Rs ' : 'Rs ';
  return `${sign}${Math.abs(n).toFixed(2)}`;
}

export function computeDaysToExpiry(expiryStr) {
  if (!expiryStr) return null;
  try {
    const nowIstStr = new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
    const d1 = new Date(`${nowIstStr}T00:00:00Z`);
    const d2 = new Date(`${String(expiryStr).slice(0, 10)}T00:00:00Z`);
    const diffDays = Math.round((d2 - d1) / (1000 * 60 * 60 * 24));
    return Math.max(0, diffDays);
  } catch {
    return null;
  }
}
