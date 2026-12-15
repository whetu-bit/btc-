// 行情 API 封装：只做 fetch 与错误归一化。
export async function fetchKlines(market, interval, limit = 300) {
  const url = `/api/market/klines?market=${encodeURIComponent(market)}&interval=${encodeURIComponent(interval)}&limit=${limit}`;
  const resp = await fetch(url, { cache: 'no-store' });
  if (!resp.ok) {
    let detail = '';
    try { detail = (await resp.json()).detail || ''; } catch { /* ignore */ }
    throw new Error(`HTTP ${resp.status}${detail ? ' - ' + detail : ''}`);
  }
  return resp.json();
}

export async function fetchStatus() {
  const resp = await fetch('/api/market/status', { cache: 'no-store' });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return resp.json();
}
export async function fetchIndicators(market, interval, limit = 300) {
  const url = `/api/market/indicators?market=${encodeURIComponent(market)}&interval=${encodeURIComponent(interval)}&limit=${limit}`;
  const resp = await fetch(url, { cache: 'no-store' });
  if (!resp.ok) {
    let detail = '';
    try { detail = (await resp.json()).detail || ''; } catch { /* ignore */ }
    throw new Error(`HTTP ${resp.status}${detail ? ' - ' + detail : ''}`);
  }
  return resp.json();
}
export async function fetchDivergences(market, interval, limit = 300) {
  const url = `/api/market/divergences?market=${encodeURIComponent(market)}&interval=${encodeURIComponent(interval)}&limit=${limit}`;
  const resp = await fetch(url, { cache: 'no-store' });
  if (!resp.ok) {
    let detail = '';
    try { detail = (await resp.json()).detail || ''; } catch { /* ignore */ }
    throw new Error(`HTTP ${resp.status}${detail ? ' - ' + detail : ''}`);
  }
  return resp.json();
}
export async function fetchAnalysis(market, interval, limit = 300) {
  const url = `/api/market/analysis?market=${encodeURIComponent(market)}&interval=${encodeURIComponent(interval)}&limit=${limit}`;
  const resp = await fetch(url, { cache: 'no-store' });
  if (!resp.ok) {
    let detail = '';
    try { detail = (await resp.json()).detail || ''; } catch { /* ignore */ }
    throw new Error(`HTTP ${resp.status}${detail ? ' - ' + detail : ''}`);
  }
  return resp.json();
}