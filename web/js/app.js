import { fetchKlines, fetchStatus } from './api.js';
import { CandlestickChart } from './chart.js';

const state = {
  market: 'spot',
  interval: '4h',
  loading: false,
  chart: null,
  socket: null,
  socketGeneration: 0,
  reconnectTimer: null,
  reconnectDelay: 1000,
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
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' +
    pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
}

function fmtIso(iso) {
  if (!iso) return '—';
  try {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    const pad = (n) => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' +
      pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' +
      pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  } catch {
    return iso;
  }
}

function setConnectionStatus(text, kind) {
  el.conn.textContent = text;
  el.conn.style.color = kind === 'ok'
    ? 'var(--ok)'
    : kind === 'bad'
      ? 'var(--bad)'
      : kind === 'warn'
        ? 'var(--accent)'
        : '';
}

function bindSeg(container, dataKey, attr) {
  container.addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-' + attr + ']');
    if (!btn) return;
    const value = btn.getAttribute('data-' + attr);
    if (!value || state[dataKey] === value) return;
    state[dataKey] = value;
    for (const b of container.querySelectorAll('button')) {
      b.classList.toggle('active', b === btn);
    }
    loadKlines().finally(restartMarketSocket);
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
  el.banner.className = ('chart-banner ' + (kind || '')).trim();
}

function updateLatestInfo(kline, publishedAt) {
  el.last.textContent = fmtTime(kline.open_time) + '  O:' + kline.open +
    ' H:' + kline.high + ' L:' + kline.low + ' C:' + kline.close;
  el.closed.textContent = kline.is_closed ? '已收盘' : '未收盘（实时更新）';
  el.closed.style.color = kline.is_closed ? 'var(--ok)' : 'var(--accent)';
  if (publishedAt) el.updated.textContent = fmtIso(publishedAt);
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
    if (last) {
      updateLatestInfo(last, null);
    } else {
      el.last.textContent = '—';
      el.closed.textContent = '—';
      el.closed.style.color = '';
    }

    el.meta.textContent = (state.market === 'spot' ? '现货' : '永续') +
      ' · ' + state.interval + ' · ' + klines.length + ' 根';

    if (data.missing) {
      const reason = data.last_error ? '（' + data.last_error + '）' : '';
      setBanner('数据缺失' + reason, 'warn');
      el.badge.textContent = '数据缺失';
      el.badge.className = 'status bad';
    } else {
      setBanner('');
      el.badge.textContent = '运行正常';
      el.badge.className = 'status ok';
    }
  } catch (err) {
    state.chart.setData([]);
    setBanner('数据缺失：' + err.message, 'warn');
    el.source.textContent = '—';
    el.updated.textContent = '—';
    el.last.textContent = '—';
    el.closed.textContent = '—';
    el.closed.style.color = '';
    el.badge.textContent = '连接失败';
    el.badge.className = 'status bad';
  } finally {
    state.loading = false;
    el.btnReload.disabled = false;
  }
}

function handleMarketMessage(event) {
  let message;
  try {
    message = JSON.parse(event.data);
  } catch {
    return;
  }
  if (message.type === 'heartbeat') return;
  if (message.type === 'connected') {
    setConnectionStatus(
      message.upstream_connected ? 'WebSocket 已连接' : '推送已连接，数据源未就绪',
      message.upstream_connected ? 'ok' : 'warn'
    );
    return;
  }
  if (message.type !== 'kline' ||
      message.market !== state.market ||
      message.interval !== state.interval ||
      !message.kline) {
    return;
  }

  state.reconnectDelay = 1000;
  state.chart.update(message.kline);
  el.source.textContent = message.kline.source || el.source.textContent;
  updateLatestInfo(message.kline, message.published_at);
  setConnectionStatus('实时推送正常', 'ok');
}

function connectMarketSocket(generation) {
  if (generation !== state.socketGeneration) return;
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = scheme + '//' + window.location.host +
    '/api/ws/market?market=' + encodeURIComponent(state.market) +
    '&interval=' + encodeURIComponent(state.interval);
  let socket;
  try {
    socket = new WebSocket(url);
  } catch {
    scheduleReconnect(generation);
    return;
  }
  state.socket = socket;

  socket.onopen = () => {
    if (generation !== state.socketGeneration) return;
    setConnectionStatus('推送通道已连接，等待行情', 'warn');
  };
  socket.onmessage = handleMarketMessage;
  socket.onerror = () => socket.close();
  socket.onclose = () => {
    if (generation !== state.socketGeneration) return;
    state.socket = null;
    setConnectionStatus('实时连接断开，正在重连…', 'warn');
    scheduleReconnect(generation);
  };
}

function scheduleReconnect(generation) {
  if (generation !== state.socketGeneration || state.reconnectTimer !== null) return;
  const delay = state.reconnectDelay;
  state.reconnectTimer = window.setTimeout(() => {
    state.reconnectTimer = null;
    connectMarketSocket(generation);
  }, delay);
  state.reconnectDelay = Math.min(30000, state.reconnectDelay * 2);
}

function restartMarketSocket() {
  state.socketGeneration += 1;
  if (state.reconnectTimer !== null) {
    window.clearTimeout(state.reconnectTimer);
    state.reconnectTimer = null;
  }
  if (state.socket) {
    const oldSocket = state.socket;
    state.socket = null;
    oldSocket.onclose = null;
    oldSocket.onerror = null;
    oldSocket.close();
  }
  state.reconnectDelay = 1000;
  setConnectionStatus('正在连接实时行情…', 'warn');
  connectMarketSocket(state.socketGeneration);
}

async function refreshStatusLight() {
  try {
    const status = await fetchStatus();
    if (status.ok) {
      // 状态恢复后及时恢复徽章，避免长期停留在"缺失"。
      el.badge.textContent = '运行正常';
      el.badge.className = 'status ok';
    } else {
      el.badge.textContent = '部分数据缺失';
      el.badge.className = 'status bad';
    }
  } catch {
    /* 主状态由 REST 请求和实时行情事件更新 */
  }
}

function init() {
  state.chart = new CandlestickChart(document.getElementById('kline-chart'));
  bindSeg(el.marketSeg, 'market', 'market');
  bindSeg(el.intervalSeg, 'interval', 'interval');
  el.btnReload.addEventListener('click', loadKlines);

  loadKlines().finally(restartMarketSocket);
  // 状态信息低频轮询；K 线实时更新完全由 WebSocket 推送。
  window.setInterval(refreshStatusLight, 30000);
}

init();
