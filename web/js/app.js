import { fetchKlines, fetchIndicators, fetchDivergences, fetchStatus } from './api.js';
import { INDICATOR_HELP } from './indicator-help.js';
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
  indState: document.getElementById('indicator-state'),
  indPrecision: document.getElementById('indicator-precision'),
  indRsiMain: document.getElementById('ind-rsi-main'),
  indRsiSub: document.getElementById('ind-rsi-sub'),
  indMacdMain: document.getElementById('ind-macd-main'),
  indMacdSub: document.getElementById('ind-macd-sub'),
  indObvMain: document.getElementById('ind-obv-main'),
  indObvSub: document.getElementById('ind-obv-sub'),
  indVolMain: document.getElementById('ind-vol-main'),
  indVolSub: document.getElementById('ind-vol-sub'),
  indCvdMain: document.getElementById('ind-cvd-main'),
  indCvdSub: document.getElementById('ind-cvd-sub'),
  helpModal: document.getElementById('help-modal'),
  helpTitle: document.getElementById('help-title'),
  helpBody: document.getElementById('help-body'),
  helpClose: document.getElementById('help-close'),
  divState: document.getElementById('div-state'),
  divPending: document.getElementById('div-pending'),
  divConfirmed: document.getElementById('div-confirmed'),
  divTotal: document.getElementById('div-total'),
  divTbody: document.getElementById('div-tbody'),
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
    loadIndicators();
    loadDivergences();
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

function fmtNum(v, digits = 2) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return Number(v).toFixed(digits);
}

function setIndState(text, kind) {
  el.indState.textContent = text;
  el.indState.className = 'indicator-state' + (kind ? ' ' + kind : '');
}

function renderIndicators(data) {
  const latest = data.latest || null;
  const insufficient = data.status !== 'ok';
  el.indPrecision.textContent = 'CVD 精度：' + (data.precision === 'tick' ? '逐笔级' : 'K 线级');

  if (!latest) {
    for (const node of [el.indRsiMain, el.indMacdMain, el.indObvMain, el.indVolMain, el.indCvdMain]) {
      node.textContent = '—';
    }
    for (const node of [el.indRsiSub, el.indMacdSub, el.indObvSub, el.indVolSub, el.indCvdSub]) {
      node.textContent = '数据不足';
    }
    setIndState('数据不足（需至少 ' + (data.warmup_bars || 34) + ' 根）', 'warn');
    return;
  }

  el.indRsiMain.textContent = 'RSI14 ' + fmtNum(latest.rsi14);
  el.indRsiSub.textContent = '6: ' + fmtNum(latest.rsi6) + ' · 24: ' + fmtNum(latest.rsi24);

  el.indMacdMain.textContent = 'DIF ' + fmtNum(latest.macd_dif, 3);
  const hist = Number(latest.macd_hist);
  const histCls = Number.isFinite(hist) ? (hist >= 0 ? 'pos' : 'neg') : '';
  el.indMacdSub.innerHTML = 'DEA ' + fmtNum(latest.macd_dea, 3) +
    ' · 柱 <span class="' + histCls + '">' + fmtNum(latest.macd_hist, 3) + '</span>';

  el.indObvMain.textContent = fmtNum(latest.obv, 0);
  el.indObvSub.textContent = latest.is_closed ? '已收盘' : '未收盘（实时）';

  el.indVolMain.textContent = fmtNum(latest.volume_ma20, 2);
  const ratio = (latest.volume_ma20 && Number(latest.volume_ma20) > 0)
    ? (Number(latest.volume) / Number(latest.volume_ma20)) : null;
  el.indVolSub.textContent = ratio === null ? '量均 20 根' : '当前量 ' + ratio.toFixed(2) + '× 量均';

  el.indCvdMain.textContent = fmtNum(latest.cvd, 2);
  el.indCvdSub.textContent = 'Delta ' + fmtNum(latest.delta, 2);

  setIndState(insufficient ? '部分指标数据不足' : '指标就绪', insufficient ? 'warn' : 'ok');
}

async function loadIndicators() {
  setIndState('加载中…', '');
  try {
    const data = await fetchIndicators(state.market, state.interval, 300);
    renderIndicators(data);
  } catch (err) {
    setIndState('指标不可用：' + err.message, 'warn');
  }
}

function openHelp(key) {
  const info = INDICATOR_HELP[key];
  if (!info) return;
  el.helpTitle.textContent = info.title;
  const parts = [];
  for (const [label, text] of info.sections) {
    parts.push('<h4>' + label + '</h4>');
    parts.push('<p>' + text + '</p>');
  }
  el.helpBody.innerHTML = parts.join('');
  el.helpModal.hidden = false;
}

function closeHelp() {
  el.helpModal.hidden = true;
  el.helpBody.innerHTML = '';
}

const DIV_INDICATOR_LABEL = { rsi: 'RSI', macd: 'MACD', obv: 'OBV', cvd: 'CVD' };
const DIV_TYPE_LABEL = { bearish: '顶背离', bullish: '底背离' };
const DIV_STATUS_LABEL = { pending: '待确认', confirmed: '已确认' };
const DIV_STRENGTH_LABEL = { weak: '弱', medium: '中', strong: '强' };

function escHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function fmtPrice(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return Number(v).toFixed(2);
}

function fmtIndicatorValue(indicator, v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  const n = Number(v);
  if (indicator === 'rsi') return n.toFixed(2);
  if (indicator === 'macd') return n.toFixed(3);
  return n.toFixed(0);
}

function renderDivergences(data) {
  const signals = Array.isArray(data.signals) ? data.signals : [];
  const counts = data.status_counts || { pending: 0, confirmed: 0 };
  el.divPending.textContent = counts.pending || 0;
  el.divConfirmed.textContent = counts.confirmed || 0;
  el.divTotal.textContent = signals.length;

  if (data.missing) {
    el.divState.textContent = '无 K 线数据';
    el.divState.className = 'indicator-state warn';
  } else if (!signals.length) {
    el.divState.textContent = '无背离信号';
    el.divState.className = 'indicator-state';
  } else {
    el.divState.textContent = '检测到 ' + signals.length + ' 条信号';
    el.divState.className = 'indicator-state ok';
  }

  if (!signals.length) {
    el.divTbody.innerHTML = '<tr><td colspan="8" class="muted div-empty">' +
      (data.missing ? '暂无数据' : '当前窗口内未检测到背离') + '</td></tr>';
    return;
  }

  const rows = signals.map((s) => {
    const dir = escHtml(DIV_TYPE_LABEL[s.div_type] || s.div_type);
    const ind = escHtml(DIV_INDICATOR_LABEL[s.indicator] || s.indicator);
    const st = escHtml(DIV_STATUS_LABEL[s.status] || s.status);
    const strength = escHtml(DIV_STRENGTH_LABEL[s.strength] || s.strength);
    const t2 = fmtTime(s.p2_time);
    const range = fmtPrice(s.price_low) + ' ~ ' + fmtPrice(s.price_high);
    const pivots = fmtPrice(s.p1_price) + ' → ' + fmtPrice(s.p2_price);
    const inds = fmtIndicatorValue(s.indicator, s.p1_indicator) + ' → ' +
      fmtIndicatorValue(s.indicator, s.p2_indicator);
    return '<tr>' +
      '<td><span class="div-tag ' + escHtml(s.div_type) + '">' + dir + '</span></td>' +
      '<td>' + ind + '</td>' +
      '<td><span class="div-tag ' + escHtml(s.status) + '">' + st + '</span></td>' +
      '<td><span class="div-tag ' + escHtml(s.strength) + '">' + strength + '</span></td>' +
      '<td>' + escHtml(t2) + '</td>' +
      '<td>' + escHtml(range) + '</td>' +
      '<td>' + escHtml(pivots) + '</td>' +
      '<td>' + escHtml(inds) + '</td>' +
      '</tr>';
  });
  el.divTbody.innerHTML = rows.join('');
}

async function loadDivergences() {
  el.divState.textContent = '加载中…';
  el.divState.className = 'indicator-state';
  try {
    const data = await fetchDivergences(state.market, state.interval, 300);
    renderDivergences(data);
  } catch (err) {
    el.divState.textContent = '背离不可用：' + err.message;
    el.divState.className = 'indicator-state warn';
    el.divTbody.innerHTML = '<tr><td colspan="8" class="muted div-empty">加载失败</td></tr>';
  }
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
  loadIndicators();
  loadDivergences();
  // 状态信息低频轮询；K 线实时更新完全由 WebSocket 推送。
  window.setInterval(refreshStatusLight, 30000);

  // 指标说明弹窗
  document.querySelectorAll('button.help[data-help]').forEach((btn) => {
    btn.addEventListener('click', () => openHelp(btn.getAttribute('data-help')));
  });
  el.helpClose.addEventListener('click', closeHelp);
  el.helpModal.addEventListener('click', (ev) => {
    if (ev.target.closest('[data-close]')) closeHelp();
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !el.helpModal.hidden) closeHelp();
  });
}

init();
