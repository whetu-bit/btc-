import { fetchKlines, fetchStatus } from './api.js';
import { CandlestickChart } from './chart.js';

const state = {
  market: 'spot',
  interval: '4h',
  loading: false,
  chart: null,
};

const el = {
  badge: document.getElementById('status-badge'),
  marketSeg: document.getElementById('market-seg'),
  intervalSeg: document.getElementById('interval-seg'),
  meta: document.getElementById('chart-meta'),
  banner: document.getElementById('chart-banner'),
  btnReload: document.getElementById('btn-reload'),
  source: document.getElementById('kv-source'),
  updated: document.getElementById('kv-updated'),
  last: document.getElementById('kv-last'),
  closed: document.getElementById('kv-closed'),
  conn: document.getElementById('kv-conn'),
};

function fmtTime(ms) {
  if (typeof ms !== 'number') return '—';
  const d = new Date(ms);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtIso(iso) {
  if (!iso) return '—';
  try {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  } catch {
    return iso;
  }
}

function bindSeg(container, dataKey, attr) {
  container.addEventListener('click', (ev) => {
    const btn = ev.target.closest(`button[data-${attr}]`);
    if (!btn) return;
    const value = btn.getAttribute(`data-${attr}`);
    if (!value || state[dataKey] === value) return;
    state[dataKey] = value;
    for (const b of container.querySelectorAll('button')) {
      b.classList.toggle('active', b === btn);
    }
    loadKlines();
  });
}

function setBanner(text, kind) {
  if (!text) {
    el.banner.hidden = true;
    el.banner.textContent = '';
    el.banner.className = 'chart-banner';
    return;
  }
  el.banner.hidden = false;
  el.banner.textContent = text;
  el.banner.className = `chart-banner ${kind || ''}`.trim();
}

async function loadKlines() {
  if (state.loading) return;
  state.loading = true;
  el.btnReload.disabled = true;
  setBanner('加载中…', 'info');
  try {
    const data = await fetchKlines(state.market, state.interval, 300);
    const klines = Array.isArray(data.klines) ? data.klines : [];
    state.chart.setData(klines);

    const last = klines.length ? klines[klines.length - 1] : null;
    el.source.textContent = data.source || '—';
    el.updated.textContent = fmtIso(data.last_ws_at || data.last_rest_at);
    el.last.textContent = last ? `${fmtTime(last.open_time)}  O:${last.open} H:${last.high} L:${last.low} C:${last.close}` : '—';
    if (last) {
      el.closed.textContent = last.is_closed ? '已收盘' : '未收盘（实时更新）';
      el.closed.style.color = last.is_closed ? 'var(--ok)' : 'var(--accent)';
    } else {
      el.closed.textContent = '—';
      el.closed.style.color = '';
    }

    el.meta.textContent = `${state.market === 'spot' ? '现货' : '永续'} · ${state.interval} · ${klines.length} 根`;

    if (data.missing) {
      const reason = data.last_error ? `（${data.last_error}）` : '';
      setBanner(`数据缺失${reason}`, 'warn');
      el.conn.textContent = '缺失';
      el.conn.style.color = 'var(--bad)';
      el.badge.textContent = '数据缺失';
      el.badge.className = 'status bad';
    } else {
      setBanner('');
      el.conn.textContent = '正常';
      el.conn.style.color = 'var(--ok)';
      el.badge.textContent = '运行正常';
      el.badge.className = 'status ok';
    }
  } catch (err) {
    state.chart.setData([]);
    setBanner(`数据缺失：${err.message}`, 'warn');
    el.source.textContent = '—';
    el.updated.textContent = '—';
    el.last.textContent = '—';
    el.closed.textContent = '—';
    el.conn.textContent = '异常';
    el.conn.style.color = 'var(--bad)';
    el.badge.textContent = '连接失败';
    el.badge.className = 'status bad';
  } finally {
    state.loading = false;
    el.btnReload.disabled = false;
  }
}

async function refreshStatusLight() {
  try {
    const s = await fetchStatus();
    const anyMissing = !s.ok;
    if (anyMissing) {
      el.badge.textContent = '部分缺失';
      el.badge.className = 'status bad';
    }
  } catch {
    /* 由 loadKlines 负责主状态显示 */
  }
}

function init() {
  state.chart = new CandlestickChart(document.getElementById('kline-canvas'));
  bindSeg(el.marketSeg, 'market', 'market');
  bindSeg(el.intervalSeg, 'interval', 'interval');
  el.btnReload.addEventListener('click', loadKlines);

  loadKlines();
  // 15 秒刷新一次；WS 由后端维护，前端只做展示刷新
  setInterval(loadKlines, 15000);
  setInterval(refreshStatusLight, 30000);
}

init();