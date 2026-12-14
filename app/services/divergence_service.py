"""背离检测服务（Phase 2C）。

设计约束：
- 纯计算，不访问网络/数据库；输入 klines + indicators，输出 DivergenceSignal 列表。
- 拐点必须是"已确认 pivot"（左右各 K 根），当前未收盘 K 线不参与拐点判定，避免重绘。
- 顶背离：价格高点抬高 + 指标高点降低；底背离：价格低点降低 + 指标低点抬高。
- 已确认(pending/confirmed)：第二个拐点右侧已确认；再根据其后价格是否按背离方向走出确认。
- 信号强度分级依据：价格与指标反向幅度差 + 两拐点间隔，仅作参考，不构成交易建议。
- 同一 (market, symbol, interval, indicator, p1, p2) 不重复产出。

已知限制：
- 背离是形态类信号，本身不保证方向；PRD 要求措辞为"潜在信号"。
- OBV/CVD 为累计量，不同起点数值不可比；本服务仅在单市场单周期序列内比较拐点值。
"""
from __future__ import annotations

from app.models.entities import (
    DIV_BEARISH,
    DIV_BULLISH,
    DIV_STATUS_CONFIRMED,
    DIV_STATUS_PENDING,
    DIV_STRENGTH_MEDIUM,
    DIV_STRENGTH_STRONG,
    DIV_STRENGTH_WEAK,
    DivergenceSignal,
    IndicatorPoint,
    Kline,
)

# pivot 确认所需左右 K 线数：右侧未走完不判定，避免重绘
PIVOT_LEFT = 3
PIVOT_RIGHT = 3

# 两个拐点之间最少 / 最多间隔（根数），避免过近噪音与过远失真
MIN_PIVOT_GAP = 5
MAX_PIVOT_GAP = 80

# 指标反向变化的最小幅度（相对值），过滤极微弱背离
MIN_INDICATOR_DELTA_RATIO = 0.03

# 价格变化的最小幅度（相对值），过滤横向微幅波动造成的假背离
MIN_PRICE_DELTA_RATIO = 0.0005

# 强度阈值：价格变化幅度与指标反向幅度差异
STRONG_RATIO = 0.5
MEDIUM_RATIO = 0.2

# 确认：第二拐点后多少根内价格突破背离方向的关键位视为确认
CONFIRM_LOOKAHEAD = 10


def _indicator_series(indicator: str, points: list[IndicatorPoint]) -> list[float | None]:
    if indicator == "rsi":
        return [p.rsi14 for p in points]
    if indicator == "macd":
        return [p.macd_hist for p in points]
    if indicator == "obv":
        return [p.obv for p in points]
    if indicator == "cvd":
        return [p.cvd for p in points]
    raise ValueError(f"未知指标 {indicator!r}")


def _find_pivots(klines: list[Kline], *, kind: str) -> list[int]:
    """返回已确认 pivot 的索引（kind: 'high' | 'low'）。

    仅使用已收盘 K 线；索引 i 需要 i+PIVOT_RIGHT < len 且窗口内该点为极值。
    平台极值（多个等值点）视为同一个 pivot，取平台中最靠右的一根作为确认点，
    避免同一平台被重复识别为多个 pivot。
    """
    n = len(klines)
    out: list[int] = []
    for i in range(PIVOT_LEFT, n - PIVOT_RIGHT):
        if not klines[i].is_closed:
            continue
        window = klines[i - PIVOT_LEFT: i + PIVOT_RIGHT + 1]
        if kind == "high":
            ref = klines[i].high
            if not all(k.high <= ref for k in window):
                continue
        else:
            ref = klines[i].low
            if not all(k.low >= ref for k in window):
                continue
        # 平台极值：只保留平台中最右的一根（其右侧必须已有非等值点）
        if kind == "high":
            if i + 1 < n and klines[i + 1].high == ref:
                continue
        else:
            if i + 1 < n and klines[i + 1].low == ref:
                continue
        out.append(i)
    return out


def _strength(price_delta_ratio: float, ind_delta_ratio: float, gap: int) -> str:
    """强度分级：价格幅度与指标反向幅度差异越大、间隔适中越强。"""
    diff = abs(price_delta_ratio) + abs(ind_delta_ratio)
    if diff >= STRONG_RATIO and gap <= 40:
        return DIV_STRENGTH_STRONG
    if diff >= MEDIUM_RATIO:
        return DIV_STRENGTH_MEDIUM
    return DIV_STRENGTH_WEAK


def _indicator_delta_ratio(indicator: str, series: list[float | None], i: int, j: int) -> float:
    """指标反向变化幅度（归一化），过滤极微弱背离。

    - RSI：有界指标（0–100），用相对变化 abs(ind2-ind1)/abs(ind1) 即可，
      数值有界，不受零点位置影响。
    - MACD 柱：围绕零轴波动，abs(ind2-ind1)/abs(ind1) 在第一个拐点接近零时
      会异常放大，导致错误过滤或强度失真。改用与累计型指标相同的区间极差
      归一化，局部且与零点位置无关。
    - 累计型指标（OBV、CVD）：数值依赖累计起点，绝对百分比会随起点漂移。
      改用两拐点区间内指标序列的极差做归一化：
          ratio = abs(ind2 - ind1) / (区间最大值 - 区间最小值)
      该比值只由区间内的相对形态决定，平移/改变历史起点不会改变判定。
      区间极差为 0（指标无波动）时返回 0，不构成背离。
    """
    ind1, ind2 = series[i], series[j]
    if ind1 is None or ind2 is None:
        return 0.0
    if indicator == "rsi":
        if ind1 == 0:
            return 0.0
        return abs(ind2 - ind1) / abs(ind1)
    # OBV / CVD：区间极差归一化
    window = [v for v in series[i:j + 1] if v is not None]
    if len(window) < 2:
        return 0.0
    span = max(window) - min(window)
    if span <= 0:
        return 0.0
    return abs(ind2 - ind1) / span


def _confirm_status(
    klines: list[Kline], p1_idx: int, p2_idx: int, div_type: str,
) -> tuple[str, int | None, float | None]:
    """判断第二拐点之后价格是否按背离方向突破结构位，返回 (status, confirmed_at, confirm_price)。

    确认条件使用结构性颈线，而非"略高于/略低于第二拐点"这种过松条件：
    - 顶背离：跌破两拐点之间区间的最低点（颈线支撑），才算确认转弱；
    - 底背离：突破两拐点之间区间的最高点（颈线压力），才算确认转强。
    且突破必须发生在第二拐点之后，避免用区间内既有极值误判。
    若区间内极值恰好就是第二拐点本身（顶背离最低点在 p2），则要求创新低。
    """
    window = klines[p1_idx:p2_idx + 1]
    if not window:
        return DIV_STATUS_PENDING, None, None
    neckline = min(k.low for k in window) if div_type == DIV_BEARISH \
        else max(k.high for k in window)
    end = min(len(klines), p2_idx + CONFIRM_LOOKAHEAD + 1)
    for j in range(p2_idx + 1, end):
        k = klines[j]
        if not k.is_closed:
            continue
        if div_type == DIV_BEARISH and k.low < neckline:
            return DIV_STATUS_CONFIRMED, k.open_time, k.close
        if div_type == DIV_BULLISH and k.high > neckline:
            return DIV_STATUS_CONFIRMED, k.open_time, k.close
    return DIV_STATUS_PENDING, None, None


def detect_divergences(
    klines: list[Kline],
    points: list[IndicatorPoint],
    *,
    market: str,
    symbol: str,
    interval: str,
) -> list[DivergenceSignal]:
    """检测 RSI / MACD / OBV / CVD 的顶底背离。返回按 p2_time 升序的信号列表。"""
    if len(klines) != len(points) or not klines:
        return []

    highs = _find_pivots(klines, kind="high")
    lows = _find_pivots(klines, kind="low")
    signals: list[DivergenceSignal] = []
    seen: set[tuple] = set()

    for indicator in ("rsi", "macd", "obv", "cvd"):
        series = _indicator_series(indicator, points)

        # 顶背离：只比较相邻两个已确认高点，价格抬高而指标降低
        for a in range(len(highs) - 1):
            i = highs[a]
            j = highs[a + 1]
            if series[i] is None or series[j] is None:
                continue
            if j - i < MIN_PIVOT_GAP or j - i > MAX_PIVOT_GAP:
                continue
            price1, price2 = klines[i].high, klines[j].high
            ind1, ind2 = series[i], series[j]
            if price2 <= price1:
                continue
            if ind1 == 0 or ind2 >= ind1:
                continue
            price_ratio = (price2 - price1) / abs(price1) if price1 else 0.0
            ind_ratio = _indicator_delta_ratio(indicator, series, i, j)
            if ind_ratio < MIN_INDICATOR_DELTA_RATIO or price_ratio < MIN_PRICE_DELTA_RATIO:
                continue
            key = (market, interval, indicator, i, j, DIV_BEARISH)
            if key in seen:
                continue
            seen.add(key)
            status, c_at, c_price = _confirm_status(klines, i, j, DIV_BEARISH)
            lo = min(k.low for k in klines[i:j + 1])
            hi = max(k.high for k in klines[i:j + 1])
            signals.append(DivergenceSignal(
                market=market, symbol=symbol, interval=interval,
                indicator=indicator, div_type=DIV_BEARISH,
                status=status,
                strength=_strength(price_ratio, ind_ratio, j - i),
                p1_time=klines[i].open_time, p1_price=price1, p1_indicator=float(ind1),
                p2_time=klines[j].open_time, p2_price=price2, p2_indicator=float(ind2),
                confirmed_at=c_at, confirm_price=c_price,
                price_low=lo, price_high=hi,
            ))

        # 底背离：只比较相邻两个已确认低点，价格降低而指标抬高
        for a in range(len(lows) - 1):
            i = lows[a]
            j = lows[a + 1]
            if series[i] is None or series[j] is None:
                continue
            if j - i < MIN_PIVOT_GAP or j - i > MAX_PIVOT_GAP:
                continue
            price1, price2 = klines[i].low, klines[j].low
            ind1, ind2 = series[i], series[j]
            if price2 >= price1:
                continue
            if ind1 == 0 or ind2 <= ind1:
                continue
            price_ratio = (price1 - price2) / abs(price1) if price1 else 0.0
            ind_ratio = _indicator_delta_ratio(indicator, series, i, j)
            if ind_ratio < MIN_INDICATOR_DELTA_RATIO or price_ratio < MIN_PRICE_DELTA_RATIO:
                continue
            key = (market, interval, indicator, i, j, DIV_BULLISH)
            if key in seen:
                continue
            seen.add(key)
            status, c_at, c_price = _confirm_status(klines, i, j, DIV_BULLISH)
            lo = min(k.low for k in klines[i:j + 1])
            hi = max(k.high for k in klines[i:j + 1])
            signals.append(DivergenceSignal(
                market=market, symbol=symbol, interval=interval,
                indicator=indicator, div_type=DIV_BULLISH,
                status=status,
                strength=_strength(price_ratio, ind_ratio, j - i),
                p1_time=klines[i].open_time, p1_price=price1, p1_indicator=float(ind1),
                p2_time=klines[j].open_time, p2_price=price2, p2_indicator=float(ind2),
                confirmed_at=c_at, confirm_price=c_price,
                price_low=lo, price_high=hi,
            ))

    signals.sort(key=lambda s: (s.p2_time, s.indicator, s.div_type))
    return signals