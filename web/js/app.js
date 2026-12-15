import { fetchKlines, fetchIndicators, fetchDivergences, fetchStatus, fetchAnalysis } from './api.js';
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
  anState: document.getElementById('analysis-state'),
  anMeta: document.getElementById('analysis-meta'),
  anBadge: document.getElementById('analysis-badge'),
  anReason: document.getElementById('analysis-reason'),
  anSub: document.getElementById('analysis-sub'),
  anTrend: document.getElementById('analysis-trend'),
  anTrendDetail: document.getElementById('analysis-trend-detail'),
  anScoreDims: document.getElementById('analysis-score-dims'),
  anBullCount: document.getElementById('analysis-bull-count'),
  anBullList: document.getElementById('analysis-bull-list'),
  anBearCount: document.getElementById('analysis-bear-count'),
  anBearList: document.getElementById('analysis-bear-list'),
  anDivCount: document.getElementById('analysis-div-count'),
  anDivNote: document.getElementById('analysis-div-note'),
  anDivList: document.getElementById('analysis-div-list'),
  anSrRef: document.getElementById('analysis-sr-ref'),
  anResList: document.getElementById('analysis-resistance-list'),
  anSupList: document.getElementById('analysis-support-list'),
  anRiskList: document.getElementById('analysis-risk-list'),
  anObsList: document.getElementById('analysis-observation-list'),
  anInvList: document.getElementById('analysis-invalidation-list'),
  anMissingCard: document.getElementById('analysis-missing-card'),
  anMissingCount: document.getElementById('analysis-missing-count'),
  anMissingList: document.getElementById('analysis-missing-list'),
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
    loadAnalysis();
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

const AN_CONCLUSION_LABEL = {
  bullish: '偏多', bearish: '偏空', range: '震荡', insufficient: '信号不足',
};
const AN_DIM_LABEL = {
  trend: '趋势', momentum: '动量', volume: '量能', derivative: '衍生品', divergence: '背离',
};
const AN_KIND_LABEL = { objective: '客观', inference: '推断' };
const AN_DIR_LABEL = { bullish: '多', bearish: '空', neutral: '中' };

function anKindTag(kind) {
  if (!kind) return '';
  return '<span class="kind-tag ' + escHtml(kind) + '">' +
    escHtml(AN_KIND_LABEL[kind] || kind) + '</span>';
}

function anBasisText(basis) {
  if (!basis || typeof basis !== 'object') return '';
  const parts = [];
  for (const [k, v] of Object.entries(basis)) {
    if (v === null || v === undefined) continue;
    if (Array.isArray(v)) parts.push(k + '=' + v.join('/'));
    else if (typeof v === 'object') parts.push(k + '=' + JSON.stringify(v));
    else parts.push(k + '=' + v);
  }
  return parts.join(' · ');
}

function anEvidenceItem(e) {
  const basis = anBasisText(e.basis);
  return '<li>' +
    '<div class="ev-title">' + escHtml(e.title || '') + anKindTag(e.kind) +
    ' <span class="muted">[' + escHtml(AN_DIM_LABEL[e.dimension] || e.dimension || '') + ']</span></div>' +
    '<div class="ev-detail">' + escHtml(e.detail || '') + '</div>' +
    (basis ? '<div class="ev-basis">依据：' + escHtml(basis) + '</div>' : '') +
    '</li>';
}

function anSimpleItem(item) {
  const basis = anBasisText(item.basis);
  return '<li>' +
    '<div class="ev-title">' + escHtml(item.title || '') + anKindTag(item.kind) + '</div>' +
    '<div class="ev-detail">' + escHtml(item.detail || '') + '</div>' +
    (basis ? '<div class="ev-basis">依据：' + escHtml(basis) + '</div>' : '') +
    '</li>';
}

function anZoneItem(z, cls) {
  const ev = Array.isArray(z.evidence) ? z.evidence : [];
  const evText = ev.map((x) => x.note + '@' + fmtTime(x.open_time)).join(', ');
  return '<li><span class="sr-zone ' + cls + '">' + fmtPrice(z.low) + ' ~ ' + fmtPrice(z.high) + '</span>' +
    '<span class="muted">中心 ' + fmtPrice(z.center) + ' · 触及 ' + (z.touch_count || 0) + ' 次' +
    (evText ? ' · ' + escHtml(evText) : '') + '</span></li>';
}

function renderAnalysis(data) {
  const conclusion = data.conclusion || 'insufficient';
  const label = AN_CONCLUSION_LABEL[conclusion] || conclusion;

  el.anBadge.textContent = label;
  el.anBadge.className = 'conclusion-badge ' + conclusion;
  el.anReason.textContent = data.conclusion_reason || '—';
  const score = data.score || {};
  const conf = (typeof data.confidence === 'number') ? data.confidence.toFixed(2) : '—';
  el.anSub.textContent = '综合净分 ' + (score.net_score ?? '—') +
    ' · 置信度 ' + conf + ' · 有效维度 ' + (score.effective_dimensions ?? '—') +
    ' · 缺失 ' + (data.missing_count ?? 0) + ' 项';

  el.anMeta.textContent = (data.market === 'spot' ? '现货' : '永续') + ' · ' +
    data.interval + ' · 已收盘 ' + ((data.objective || {}).closed_kline_count ?? 0) + ' 根';

  const el8 = data.elements || {};

  // 趋势
  const trend = el8.trend || {};
  el.anTrend.textContent = trend.text || '—';
  el.anTrendDetail.textContent = (trend.detail || '') +
    (trend.kind ? '（规则推断）' : '');

  // 评分维度
  const dims = Array.isArray(score.dimensions) ? score.dimensions : [];
  if (!dims.length) {
    el.anScoreDims.innerHTML = '<div class="muted">无有效评分维度</div>';
  } else {
    el.anScoreDims.innerHTML = dims.map((d) => {
      const scoreVal = Number(d.score) || 0;
      const pct = Math.min(50, Math.abs(scoreVal) * 50);
      const pos = scoreVal >= 0;
      return '<div class="score-dim">' +
        '<span class="dim-label">' + escHtml(d.label || AN_DIM_LABEL[d.dimension] || d.dimension) + '</span>' +
        '<span class="dim-bar">' +
          '<span class="dim-fill ' + (pos ? 'pos' : 'neg') + '" style="width:' + pct.toFixed(1) + '%"></span>' +
        '</span>' +
        '<span class="dim-val">' + (scoreVal >= 0 ? '+' : '') + scoreVal.toFixed(2) +
          (d.conflict ? ' ?' : '') + '</span>' +
      '</div>';
    }).join('');
  }

  // 多头/空头证据
  const bulls = Array.isArray(el8.bullish_evidence) ? el8.bullish_evidence : [];
  const bears = Array.isArray(el8.bearish_evidence) ? el8.bearish_evidence : [];
  el.anBullCount.textContent = bulls.length;
  el.anBearCount.textContent = bears.length;
  el.anBullList.innerHTML = bulls.length ? bulls.map(anEvidenceItem).join('')
    : '<li class="muted">当前无多头证据</li>';
  el.anBearList.innerHTML = bears.length ? bears.map(anEvidenceItem).join('')
    : '<li class="muted">当前无空头证据</li>';

  // 潜在背离
  const pd = el8.potential_divergence || {};
  const divItems = Array.isArray(pd.items) ? pd.items : [];
  el.anDivCount.textContent = pd.count ?? divItems.length;
  el.anDivNote.textContent = pd.note || '—';
  el.anDivList.innerHTML = divItems.length ? divItems.map(anEvidenceItem).join('')
    : '<li class="muted">当前窗口内无背离信号</li>';

  // 支撑阻力
  const sr = el8.support_resistance || {};
  el.anSrRef.textContent = '参考现价 ' + (sr.ref_price ?? '—') +
    ' · 窗口 ' + (sr.window_bars ?? '—') + ' 根已收盘 K 线' +
    (sr.note ? ' · ' + sr.note : '');
  const sup = Array.isArray(sr.supports) ? sr.supports : [];
  const res = Array.isArray(sr.resistances) ? sr.resistances : [];
  el.anResList.innerHTML = res.length ? res.map((z) => anZoneItem(z, 'resistance')).join('')
    : '<li class="muted">当前无可聚合的压力区</li>';
  el.anSupList.innerHTML = sup.length ? sup.map((z) => anZoneItem(z, 'support')).join('')
    : '<li class="muted">当前无可聚合的支撑区</li>';

  // 风险 / 观察 / 失效
  const risks = Array.isArray(el8.risks) ? el8.risks : [];
  const obs = Array.isArray(el8.observations) ? el8.observations : [];
  const inv = Array.isArray(el8.invalidation) ? el8.invalidation : [];
  el.anRiskList.innerHTML = risks.length ? risks.map(anSimpleItem).join('')
    : '<li class="muted">当前无识别到的风险项</li>';
  el.anObsList.innerHTML = obs.length ? obs.map(anSimpleItem).join('')
    : '<li class="muted">当前无观察条件</li>';
  el.anInvList.innerHTML = inv.length ? inv.map(anSimpleItem).join('')
    : '<li class="muted">当前无失效条件</li>';

  // 缺失说明
  const missing = Array.isArray(data.missing) ? data.missing : [];
  if (missing.length) {
    el.anMissingCard.hidden = false;
    el.anMissingCount.textContent = missing.length;
    el.anMissingList.innerHTML = missing.map((m) =>
      '<li><div class="ev-title">' + escHtml(m.item || '') + '</div>' +
      '<div class="ev-detail">' + escHtml(m.reason || '') + '</div>' +
      (m.impact ? '<div class="ev-basis">影响：' + escHtml(m.impact) + '</div>' : '') +
      '</li>'
    ).join('');
  } else {
    el.anMissingCard.hidden = true;
    el.anMissingList.innerHTML = '';
  }
}

async function loadAnalysis() {
  el.anState.textContent = '加载中…';
  el.anState.className = 'indicator-state';
  try {
    const data = await fetchAnalysis(state.market, state.interval, 300);
    renderAnalysis(data);
    const ok = data.conclusion !== 'insufficient';
    el.anState.textContent = ok ? ('结论：' + (AN_CONCLUSION_LABEL[data.conclusion] || data.conclusion))
      : '信号不足';
    el.anState.className = 'indicator-state' + (ok ? ' ok' : ' warn');
  } catch (err) {
    el.anState.textContent = '分析不可用：' + err.message;
    el.anState.className = 'indicator-state warn';
    el.anBadge.textContent = '—';
    el.anBadge.className = 'conclusion-badge';
    el.anReason.textContent = '加载失败';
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
  loadAnalysis();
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
