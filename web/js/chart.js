// 轻量蜡烛图：原生 Canvas，无第三方依赖。
// 只负责绘制传入的 K 线数组；数据缺失由调用方处理。

const COLORS = {
  up: '#2ecc71',
  down: '#e74c3c',
  grid: '#262b36',
  axis: '#9aa3b2',
  text: '#e6e9ef',
  lastClosed: '#f0b90b',
};

export class CandlestickChart {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.klines = [];
    this._dpr = window.devicePixelRatio || 1;
    this._resizeHandler = () => this.resize();
    window.addEventListener('resize', this._resizeHandler);
    this.resize();
  }

  destroy() {
    window.removeEventListener('resize', this._resizeHandler);
  }

  resize() {
    const rect = this.canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    this._dpr = dpr;
    this.canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    this.canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    this.draw();
  }

  setData(klines) {
    this.klines = Array.isArray(klines) ? klines : [];
    this.draw();
  }

  draw() {
    const ctx = this.ctx;
    const W = this.canvas.width;
    const H = this.canvas.height;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, W, H);
    ctx.scale(this._dpr, this._dpr);

    const cssW = W / this._dpr;
    const cssH = H / this._dpr;
    const padL = 10, padR = 64, padT = 12, padB = 28;
    const plotW = Math.max(1, cssW - padL - padR);
    const plotH = Math.max(1, cssH - padT - padB);

    if (!this.klines.length) {
      ctx.fillStyle = COLORS.axis;
      ctx.font = '14px "Microsoft YaHei", sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('数据缺失', cssW / 2, cssH / 2);
      return;
    }

    const ks = this.klines;
    let min = Infinity, max = -Infinity;
    for (const k of ks) {
      if (k.low < min) min = k.low;
      if (k.high > max) max = k.high;
    }
    if (!isFinite(min) || !isFinite(max) || min === max) {
      min -= 1; max += 1;
    }
    const range = max - min;
    const yOf = (v) => padT + plotH - ((v - min) / range) * plotH;
    const n = ks.length;
    const slotW = plotW / n;
    const bodyW = Math.max(1, Math.min(slotW * 0.7, 14));

    // 网格与右侧价格
    ctx.strokeStyle = COLORS.grid;
    ctx.fillStyle = COLORS.axis;
    ctx.lineWidth = 1;
    ctx.font = '11px "Consolas", monospace';
    ctx.textAlign = 'left';
    const gridLines = 5;
    for (let i = 0; i <= gridLines; i++) {
      const v = min + (range * i) / gridLines;
      const y = yOf(v);
      ctx.beginPath();
      ctx.moveTo(padL, y + 0.5);
      ctx.lineTo(padL + plotW, y + 0.5);
      ctx.stroke();
      ctx.fillText(v.toFixed(2), padL + plotW + 6, y + 4);
    }

    // 蜡烛
    for (let i = 0; i < n; i++) {
      const k = ks[i];
      const cx = padL + slotW * (i + 0.5);
      const isUp = k.close >= k.open;
      const color = isUp ? COLORS.up : COLORS.down;
      ctx.strokeStyle = color;
      ctx.fillStyle = color;

      // 影线
      ctx.beginPath();
      ctx.moveTo(cx, yOf(k.high));
      ctx.lineTo(cx, yOf(k.low));
      ctx.stroke();

      // 实体
      const yOpen = yOf(k.open);
      const yClose = yOf(k.close);
      const top = Math.min(yOpen, yClose);
      const h = Math.max(1, Math.abs(yClose - yOpen));
      ctx.fillRect(cx - bodyW / 2, top, bodyW, h);

      // 未收盘：虚线边框标记
      if (!k.is_closed) {
        ctx.save();
        ctx.setLineDash([2, 2]);
        ctx.strokeStyle = COLORS.lastClosed;
        ctx.strokeRect(cx - bodyW / 2 - 1, top - 1, bodyW + 2, h + 2);
        ctx.restore();
      }
    }

    // 底部时间刻度（最多 5 个）
    ctx.fillStyle = COLORS.axis;
    ctx.textAlign = 'center';
    const ticks = Math.min(5, n);
    for (let i = 0; i < ticks; i++) {
      const idx = Math.floor((i * (n - 1)) / Math.max(1, ticks - 1));
      const k = ks[idx];
      const d = new Date(k.open_time);
      const label = formatTime(d);
      const x = padL + slotW * (idx + 0.5);
      ctx.fillText(label, x, padT + plotH + 16);
    }
  }
}

function formatTime(d) {
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mi = String(d.getMinutes()).padStart(2, '0');
  return `${mm}-${dd} ${hh}:${mi}`;
}