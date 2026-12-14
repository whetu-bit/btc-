"""技术指标计算服务（Phase 2B）。

设计约束：
- 纯计算，不访问网络、不写数据库；输入 list[Kline]，输出 list[IndicatorPoint]。
- 数据不足时该点为 None，绝不伪造（PRD M2 验收 #4）。
- CVD 使用 K 线自带 taker_buy_base 计算，属 kline 精度；现货/永续分别独立累计。
- 口径与主流软件一致：RSI 用 Wilder 平滑；MACD 柱 = 2*(DIF-DEA)；OBV 初值 0。
"""
from __future__ import annotations

from app.models.entities import (
    INDICATOR_STATUS_INSUFFICIENT,
    INDICATOR_STATUS_OK,
    MACD_FAST,
    MACD_SIGNAL,
    MACD_SLOW,
    RSI_PERIODS,
    VOLUME_MA_PERIOD,
    IndicatorPoint,
    Kline,
)

# 计算所需的预热根数：取各指标最大需求
WARMUP_BARS = max(
    max(RSI_PERIODS) + 1,
    MACD_SLOW + MACD_SIGNAL - 1,
    VOLUME_MA_PERIOD,
)


def _ema(values: list[float], span: int) -> list[float]:
    """标准 EMA（adjust=False，首值作为种子），返回与输入等长序列。"""
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + alpha * (v - out[-1]))
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    """RSI 边界：无涨无跌=50（中性）；只涨=100；只跌=0。"""
    if avg_loss == 0 and avg_gain == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    if avg_gain == 0:
        return 0.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)

def _rsi(closes: list[float], period: int) -> list[float | None]:
    """Wilder 平滑 RSI。前 period 根无值，返回 None。"""
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < period + 1:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        ch = closes[i] - closes[i - 1]
        if ch >= 0:
            gains += ch
        else:
            losses -= ch
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for i in range(period + 1, n):
        ch = closes[i] - closes[i - 1]
        gain = ch if ch > 0 else 0.0
        loss = -ch if ch < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _macd(closes: list[float]) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """MACD(12,26,9)。柱 = 2*(DIF-DEA)，与国内软件一致。"""
    n = len(closes)
    dif: list[float | None] = [None] * n
    dea: list[float | None] = [None] * n
    hist: list[float | None] = [None] * n
    if n == 0:
        return dif, dea, hist
    ema_fast = _ema(closes, MACD_FAST)
    ema_slow = _ema(closes, MACD_SLOW)
    raw_dif = [ema_fast[i] - ema_slow[i] for i in range(n)]
    raw_dea = _ema(raw_dif, MACD_SIGNAL)
    for i in range(n):
        if i >= MACD_SLOW - 1:
            dif[i] = raw_dif[i]
        if i >= MACD_SLOW + MACD_SIGNAL - 2:
            dea[i] = raw_dea[i]
            hist[i] = (raw_dif[i] - raw_dea[i]) * 2.0
    return dif, dea, hist


def _obv(klines: list[Kline]) -> list[float]:
    """OBV：收盘涨加量、跌减量、平不变，初值 0。"""
    out = [0.0] * len(klines)
    for i in range(1, len(klines)):
        prev = klines[i - 1].close
        cur = klines[i].close
        vol = klines[i].volume
        if cur > prev:
            out[i] = out[i - 1] + vol
        elif cur < prev:
            out[i] = out[i - 1] - vol
        else:
            out[i] = out[i - 1]
    return out


def _volume_ma(volumes: list[float], period: int) -> list[float | None]:
    n = len(volumes)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    window = sum(volumes[:period])
    out[period - 1] = window / period
    for i in range(period, n):
        window += volumes[i] - volumes[i - period]
        out[i] = window / period
    return out


def _cvd(klines: list[Kline]) -> tuple[list[float], list[float]]:
    """K 线级 CVD：delta = 2*taker_buy_base - volume（= 主动买 - 主动卖），逐根累计。"""
    deltas: list[float] = []
    for k in klines:
        deltas.append(2.0 * k.taker_buy_base - k.volume)
    cvd: list[float] = []
    acc = 0.0
    for d in deltas:
        acc += d
        cvd.append(acc)
    return deltas, cvd


def compute_indicators(klines: list[Kline]) -> list[IndicatorPoint]:
    """按 open_time 升序的 K 线序列，返回等长指标点序列。"""
    if not klines:
        return []
    closes = [k.close for k in klines]
    volumes = [k.volume for k in klines]

    rsi_series = {p: _rsi(closes, p) for p in RSI_PERIODS}
    dif, dea, hist = _macd(closes)
    vma = _volume_ma(volumes, VOLUME_MA_PERIOD)
    obv = _obv(klines)
    deltas, cvd = _cvd(klines)

    out: list[IndicatorPoint] = []
    for i, k in enumerate(klines):
        out.append(IndicatorPoint(
            open_time=k.open_time,
            close_time=k.close_time,
            close=k.close,
            is_closed=k.is_closed,
            volume=k.volume,
            rsi6=rsi_series[6][i],
            rsi14=rsi_series[14][i],
            rsi24=rsi_series[24][i],
            macd_dif=dif[i],
            macd_dea=dea[i],
            macd_hist=hist[i],
            volume_ma20=vma[i],
            obv=obv[i],
            delta=deltas[i],
            cvd=cvd[i],
        ))
    return out


def compute_summary(points: list[IndicatorPoint]) -> dict:
    """最新一根的指标摘要 + 历史是否充足标记。"""
    if not points:
        return {
            "status": INDICATOR_STATUS_INSUFFICIENT,
            "points": 0,
            "warmup_bars": WARMUP_BARS,
            "latest": None,
        }
    last = points[-1]
    latest = last.as_dict()
    # 若最新点关键指标仍为 None，说明历史不足
    ready = (
        last.rsi14 is not None
        and last.macd_dif is not None
        and last.macd_dea is not None
        and last.volume_ma20 is not None
    )
    return {
        "status": INDICATOR_STATUS_OK if ready else INDICATOR_STATUS_INSUFFICIENT,
        "points": len(points),
        "warmup_bars": WARMUP_BARS,
        "latest": latest,
    }