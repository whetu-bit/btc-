// TradingView Lightweight Charts 5.4.0 wrapper.
const LightweightCharts = window.LightweightCharts;

export class CandlestickChart {
  constructor(container) {
    if (!LightweightCharts) {
      throw new Error('TradingView Lightweight Charts 本地文件未加载');
    }
    this.chart = LightweightCharts.createChart(container, {
      autoSize: true,
      layout: {
        background: { type: LightweightCharts.ColorType.Solid, color: '#171a21' },
        textColor: '#e6e9ef',
        attributionLogo: true,
      },
      grid: {
        vertLines: { color: '#262b36' },
        horzLines: { color: '#262b36' },
      },
      rightPriceScale: { borderColor: '#262b36' },
      timeScale: {
        borderColor: '#262b36',
        timeVisible: true,
        secondsVisible: false,
      },
      crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
      localization: { locale: 'zh-CN' },
    });
    this.series = this.chart.addSeries(LightweightCharts.CandlestickSeries, {
      upColor: '#2ecc71',
      downColor: '#e74c3c',
      borderVisible: false,
      wickUpColor: '#2ecc71',
      wickDownColor: '#e74c3c',
    });
    this.lastTime = null;
  }

  destroy() {
    this.chart.remove();
  }

  _toBar(kline) {
    const time = Math.floor(Number(kline.open_time) / 1000);
    if (!Number.isFinite(time) ||
        !Number.isFinite(Number(kline.open)) ||
        !Number.isFinite(Number(kline.high)) ||
        !Number.isFinite(Number(kline.low)) ||
        !Number.isFinite(Number(kline.close))) {
      return null;
    }
    return {
      time: time,
      open: Number(kline.open),
      high: Number(kline.high),
      low: Number(kline.low),
      close: Number(kline.close),
    };
  }

  setData(klines) {
    const bars = (Array.isArray(klines) ? klines : [])
      .map((kline) => this._toBar(kline))
      .filter(Boolean);
    this.series.setData(bars);
    this.lastTime = bars.length ? bars[bars.length - 1].time : null;
    if (bars.length) this.chart.timeScale().fitContent();
  }

  update(kline) {
    const bar = this._toBar(kline);
    if (!bar) return;
    // Ignore stale events; update() handles both the current candle and the next candle.
    if (this.lastTime !== null && bar.time < this.lastTime) return;
    this.series.update(bar);
    this.lastTime = bar.time;
  }
}
