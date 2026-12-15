"""市场综合分析服务（M4，纯规则，不依赖 AI）。

设计约束（PRD M4 / ARCHITECTURE 阶段 3）：
- 纯计算，不访问网络、不写数据库、不依赖任何 AI；输入为已存储的行情/指标/背离/衍生品数据。
- 输出 8 要素：当前趋势、多头证据、空头证据、潜在背离、市场风险、关键支撑阻力、
  后续观察条件、观点失效条件；结论四选一：偏多 / 偏空 / 震荡 / 信号不足。
- 每条证据带 维度、方向、强度、权重、客观依据（数值）与来源；区分客观数据与推断。
- 缺失数据不计入、不当作 0/中性信号，保留缺失原因并下调置信度。
- 支撑阻力来自已收盘 K 线的 swing 极值与区间聚合，必须有价格区域与数据依据。
- 观点失效条件必须有数值依据；无法可靠判断时明确说明，不编造。
- 衍生品数据检查新鲜度；过期数据不参与当前结论，并记为缺失（保留原因）。
- 现货与永续数据严格隔离：本服务一次只分析一个 (market, interval)。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from app.models.entities import (
    DIV_BEARISH,
    DIV_BULLISH,
    DIV_STATUS_CONFIRMED,
    DIV_STATUS_PENDING,
    INTERVAL_MS,
    IndicatorPoint,
    Kline,
)

# ---------------------------------------------------------------------------
# 结论与方向常量
# ---------------------------------------------------------------------------

CONCLUSION_BULLISH = "bullish"
CONCLUSION_BEARISH = "bearish"
CONCLUSION_RANGE = "range"
CONCLUSION_INSUFFICIENT = "insufficient"

CONCLUSION_LABELS: dict[str, str] = {
    CONCLUSION_BULLISH: "偏多",
    CONCLUSION_BEARISH: "偏空",
    CONCLUSION_RANGE: "震荡",
    CONCLUSION_INSUFFICIENT: "信号不足",
}

DIR_BULLISH = "bullish"
DIR_BEARISH = "bearish"
DIR_NEUTRAL = "neutral"

# 证据维度。权重体现"相关性/可靠性"，不是简单投票：
# 趋势结构 > 量能 > 动量 > 衍生品；背离只做修正项，不独立决定结论。
DIM_TREND = "trend"
DIM_MOMENTUM = "momentum"
DIM_VOLUME = "volume"
DIM_DERIVATIVE = "derivative"
DIM_DIVERGENCE = "divergence"

DIMENSION_WEIGHTS: dict[str, float] = {
    DIM_TREND: 1.0,
    DIM_VOLUME: 0.9,
    DIM_MOMENTUM: 0.8,
    DIM_DERIVATIVE: 0.6,
    DIM_DIVERGENCE: 0.5,
}

DIMENSION_LABELS: dict[str, str] = {
    DIM_TREND: "趋势结构",
    DIM_MOMENTUM: "动量",
    DIM_VOLUME: "量能",
    DIM_DERIVATIVE: "衍生品",
    DIM_DIVERGENCE: "背离",
}

# 客观数据 vs 规则推断
KIND_OBJECTIVE = "objective"
KIND_INFERENCE = "inference"

# 判定阈值
TREND_SLOPE_LOOKBACK = 20          # 趋势斜率回看根数
TREND_EMA_FAST = 20
TREND_EMA_SLOW = 50
RSI_OVERBOUGHT = 70.0
RSI_OVERSOLD = 30.0
RSI_MID = 50.0
VOLUME_SPIKE_RATIO = 1.5
FUNDING_EXTREME_HIGH = 0.0005      # 0.05% / 期，偏热
FUNDING_EXTREME_LOW = -0.0005
OI_CHANGE_LOOKBACK = 6             # OI 用最近若干快照看变化（需库内多个点）

# 综合评分 -> 结论阈值
SCORE_BULLISH = 0.25
SCORE_BEARISH = -0.25
MIN_CONFIDENCE = 0.35              # 低于此置信度 => 信号不足
MIN_EVIDENCE_DIMENSIONS = 2        # 有效维度太少 => 信号不足

# 衍生品新鲜度阈值（毫秒）：超过则视为过期，不参与当前结论
FRESHNESS_MS: dict[str, int] = {
    "open_interest": 30 * 60 * 1000,
    "funding_rate": 12 * 60 * 60 * 1000,
    "global_long_short_account_ratio": 60 * 60 * 1000,
    "top_long_short_account_ratio": 60 * 60 * 1000,
    "top_long_short_position_ratio": 60 * 60 * 1000,
}

# 支撑阻力聚合参数
SR_SWING_LEFT = 3
SR_SWING_RIGHT = 3
SR_LOOKBACK = 120                  # 参与聚合的已收盘 K 线根数
SR_ZONE_TOLERANCE = 0.004          # 区域聚合容差（相对价格）
SR_MAX_LEVELS = 4                  # 每侧最多输出区域数


def _dir_label(direction: str) -> str:
    return {DIR_BULLISH: "多", DIR_BEARISH: "空", DIR_NEUTRAL: "中性"}.get(direction, direction)


def _fmt_price(v: float) -> float:
    return round(float(v), 2)


def _pct(v: float) -> float:
    return round(float(v) * 100.0, 2)


@dataclass
class Evidence:
    """一条证据。客观数值依据必须放在 basis 中，便于前端/报告展示。"""

    dimension: str
    direction: str
    strength: float          # 0..1，证据强度
    weight: float            # 维度权重 * 强度，用于聚合
    title: str
    detail: str
    basis: dict[str, Any] = field(default_factory=dict)
    kind: str = KIND_OBJECTIVE

    def as_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "dimension_label": DIMENSION_LABELS.get(self.dimension, self.dimension),
            "direction": self.direction,
            "strength": round(self.strength, 3),
            "weight": round(self.weight, 3),
            "title": self.title,
            "detail": self.detail,
            "basis": self.basis,
            "kind": self.kind,
        }


@dataclass
class MissingItem:
    """缺失数据说明：保留原因，不当作中性/0。"""

    item: str
    reason: str
    impact: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"item": self.item, "reason": self.reason, "impact": self.impact}

# ---------------------------------------------------------------------------
# 通用辅助
# ---------------------------------------------------------------------------

def _ema_series(values: list[float], span: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + alpha * (v - out[-1]))
    return out


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _safe_div(a: float, b: float) -> float | None:
    if b == 0:
        return None
    return a / b


def _closed_klines(klines: list[Kline]) -> list[Kline]:
    """只使用已收盘 K 线做结构与统计判定，避免未收盘数据导致结论抖动。"""
    return [k for k in klines if k.is_closed]


def _closed_points(points: list[IndicatorPoint]) -> list[IndicatorPoint]:
    return [p for p in points if p.is_closed]


def _align(klines: list[Kline], points: list[IndicatorPoint]) -> list[tuple[Kline, IndicatorPoint]]:
    """按 open_time 对齐 K 线与指标点（仅保留双方都有且已收盘的）。"""
    pmap = {p.open_time: p for p in points}
    out: list[tuple[Kline, IndicatorPoint]] = []
    for k in klines:
        p = pmap.get(k.open_time)
        if p is not None and k.is_closed and p.is_closed:
            out.append((k, p))
    return out


def _monotonicity_ratio(values: list[float]) -> float:
    """窗口内序列的单调性（0..1）：1 = 完全单调，0 = 反复反转。

    用相邻差分方向一致的比例衡量。震荡行情中 CVD/OBV 方向反复，
    该比值低，应下调斜率证据强度，避免把区间内漂移误判为强趋势。
    """
    if len(values) < 3:
        return 0.0
    ups = 0
    downs = 0
    for i in range(1, len(values)):
        d = values[i] - values[i - 1]
        if d > 0:
            ups += 1
        elif d < 0:
            downs += 1
    total = len(values) - 1
    if total <= 0:
        return 0.0
    return abs(ups - downs) / total

def _efficiency_ratio(values: list[float]) -> float:
    """方向效率比：|净位移| / 路径长度（累计绝对变化），范围 0..1。

    1 = 完全单边（每步同向）；0 = 完全往复（净位移被来回抵消）。
    用于区分"趋势性位移"与"区间内的往复漂移"：震荡行情中即使窗口首尾
    恰好是极值，路径长度远大于净位移，效率比会显著小于 1。
    与 _monotonicity_ratio 互补：后者看步数方向一致比例，前者看幅度占比。
    """
    if len(values) < 2:
        return 0.0
    path = 0.0
    for i in range(1, len(values)):
        path += abs(values[i] - values[i - 1])
    if path <= 0:
        return 0.0
    return abs(values[-1] - values[0]) / path

def _swing_indices(klines: list[Kline], *, kind: str,
                   left: int = SR_SWING_LEFT, right: int = SR_SWING_RIGHT) -> list[int]:
    """已确认 swing 极值索引。平台极值只保留最右一根，避免重复。"""
    n = len(klines)
    out: list[int] = []
    for i in range(left, n - right):
        window = klines[i - left: i + right + 1]
        if kind == "high":
            ref = klines[i].high
            if not all(k.high <= ref for k in window):
                continue
            if i + 1 < n and klines[i + 1].high == ref:
                continue
        else:
            ref = klines[i].low
            if not all(k.low >= ref for k in window):
                continue
            if i + 1 < n and klines[i + 1].low == ref:
                continue
        out.append(i)
    return out


def _cluster_levels(prices: list[tuple[float, int, str]], ref_price: float,
                    tolerance: float = SR_ZONE_TOLERANCE) -> list[dict[str, Any]]:
    """把相近价格聚合为区域。

    prices: [(price, open_time, note)]，返回按距现价从近到远排序的区域列表。
    区域中心取均值，上下界取组内极值；touch_count 为命中次数（数据依据）。
    """
    if not prices or ref_price <= 0:
        return []
    tol_abs = ref_price * tolerance
    items = sorted(prices, key=lambda x: x[0])
    groups: list[list[tuple[float, int, str]]] = []
    for it in items:
        if not groups:
            groups.append([it])
            continue
        grp = groups[-1]
        center = sum(x[0] for x in grp) / len(grp)
        if abs(it[0] - center) <= tol_abs:
            grp.append(it)
        else:
            groups.append([it])
    zones: list[dict[str, Any]] = []
    for grp in groups:
        vals = [x[0] for x in grp]
        lo, hi = min(vals), max(vals)
        zones.append({
            "low": _fmt_price(lo),
            "high": _fmt_price(hi),
            "center": _fmt_price(sum(vals) / len(vals)),
            "touch_count": len(grp),
            "evidence": [
                {"price": _fmt_price(p), "open_time": t, "note": n}
                for (p, t, n) in grp[:6]
            ],
        })
    return zones


def _freshness(ts_ms: int | None, metric: str, now_ms: int) -> tuple[bool, str]:
    """衍生品新鲜度检查。返回 (fresh, reason)。"""
    if ts_ms is None:
        return False, "无时间戳"
    limit = FRESHNESS_MS.get(metric, 60 * 60 * 1000)
    age = now_ms - int(ts_ms)
    if age < -limit:  # 明显来自未来，视为异常
        return False, f"时间戳异常（超前 {int(-age / 1000)}s）"
    if age > limit:
        return False, f"数据过期：距今 {int(age / 1000)}s，超过阈值 {int(limit / 1000)}s"
    return True, ""

# ---------------------------------------------------------------------------
# 维度一：趋势结构（价格）
# ---------------------------------------------------------------------------

def _trend_evidence(klines: list[Kline]) -> tuple[list[Evidence], list[MissingItem], dict[str, Any]]:
    """基于已收盘 K 线的 EMA 排列与斜率判定趋势。

    客观依据：EMA20/EMA50 相对位置、收盘价相对 EMA、近 N 根斜率（百分比）。
    """
    ev: list[Evidence] = []
    miss: list[MissingItem] = []
    meta: dict[str, Any] = {}
    closed = _closed_klines(klines)
    if len(closed) < TREND_EMA_SLOW + 5:
        miss.append(MissingItem(
            item="趋势结构",
            reason=f"已收盘 K 线不足（{len(closed)} 根，至少需 {TREND_EMA_SLOW + 5} 根）",
            impact="趋势维度不参与评分，置信度下调",
        ))
        return ev, miss, meta

    closes = [k.close for k in closed]
    ema_fast = _ema_series(closes, TREND_EMA_FAST)
    ema_slow = _ema_series(closes, TREND_EMA_SLOW)
    f_now, s_now = ema_fast[-1], ema_slow[-1]
    c_now = closes[-1]
    lookback = min(TREND_SLOPE_LOOKBACK, len(closes) - 1)
    c_prev = closes[-1 - lookback]
    slope = _safe_div(c_now - c_prev, c_prev) or 0.0
    spread = _safe_div(f_now - s_now, s_now) or 0.0
    above = c_now > f_now

    meta = {
        "ema20": _fmt_price(f_now),
        "ema50": _fmt_price(s_now),
        "close": _fmt_price(c_now),
        "slope_pct": _pct(slope),
        "ema_spread_pct": _pct(spread),
        "lookback_bars": lookback,
    }

    # EMA 排列（快>慢=多头结构）
    if f_now > s_now and c_now > f_now:
        ev.append(Evidence(
            dimension=DIM_TREND, direction=DIR_BULLISH,
            strength=_clamp(abs(spread) * 50 + 0.3, 0.3, 0.9),
            weight=0.0,
            title="均线多头排列",
            detail=f"收盘价 {_fmt_price(c_now)} 位于 EMA20({_fmt_price(f_now)}) 与 EMA50({_fmt_price(s_now)}) 之上，EMA20 高于 EMA50（价差 {_pct(spread)}%）",
            basis={"ema20": _fmt_price(f_now), "ema50": _fmt_price(s_now), "close": _fmt_price(c_now)},
        ))
    elif f_now < s_now and c_now < f_now:
        ev.append(Evidence(
            dimension=DIM_TREND, direction=DIR_BEARISH,
            strength=_clamp(abs(spread) * 50 + 0.3, 0.3, 0.9),
            weight=0.0,
            title="均线空头排列",
            detail=f"收盘价 {_fmt_price(c_now)} 位于 EMA20({_fmt_price(f_now)}) 与 EMA50({_fmt_price(s_now)}) 之下，EMA20 低于 EMA50（价差 {_pct(spread)}%）",
            basis={"ema20": _fmt_price(f_now), "ema50": _fmt_price(s_now), "close": _fmt_price(c_now)},
        ))
    else:
        ev.append(Evidence(
            dimension=DIM_TREND, direction=DIR_NEUTRAL,
            strength=0.3, weight=0.0,
            title="均线交织",
            detail=f"EMA20({_fmt_price(f_now)}) 与 EMA50({_fmt_price(s_now)}) 未形成明确排列，收盘价 {'高于' if above else '低于'} EMA20",
            basis={"ema20": _fmt_price(f_now), "ema50": _fmt_price(s_now), "close": _fmt_price(c_now)},
        ))

    # 斜率动量（近 N 根涨跌幅）
    if abs(slope) >= 0.005:
        direction = DIR_BULLISH if slope > 0 else DIR_BEARISH
        ev.append(Evidence(
            dimension=DIM_TREND, direction=direction,
            strength=_clamp(abs(slope) * 12, 0.2, 0.8),
            weight=0.0,
            title=f"近 {lookback} 根价格{'上行' if slope > 0 else '下行'}",
            detail=f"最近 {lookback} 根已收盘 K 线收盘价变化 {_pct(slope)}%（{_fmt_price(c_prev)} → {_fmt_price(c_now)}）",
            basis={"from": _fmt_price(c_prev), "to": _fmt_price(c_now), "change_pct": _pct(slope)},
        ))
    return ev, miss, meta


# ---------------------------------------------------------------------------
# 维度二：动量（RSI / MACD）
# ---------------------------------------------------------------------------

def _momentum_evidence(klines: list[Kline], points: list[IndicatorPoint]
                       ) -> tuple[list[Evidence], list[MissingItem], dict[str, Any]]:
    ev: list[Evidence] = []
    miss: list[MissingItem] = []
    meta: dict[str, Any] = {}
    pairs = _align(klines, points)
    if not pairs:
        miss.append(MissingItem(
            item="动量指标",
            reason="没有可用的已收盘指标点（RSI/MACD）",
            impact="动量维度不参与评分",
        ))
        return ev, miss, meta
    k_last, p_last = pairs[-1]
    meta["rsi14"] = None if p_last.rsi14 is None else round(float(p_last.rsi14), 2)
    meta["macd_hist"] = None if p_last.macd_hist is None else round(float(p_last.macd_hist), 3)
    meta["macd_dif"] = None if p_last.macd_dif is None else round(float(p_last.macd_dif), 3)
    meta["macd_dea"] = None if p_last.macd_dea is None else round(float(p_last.macd_dea), 3)

    # RSI
    if p_last.rsi14 is None:
        miss.append(MissingItem(
            item="RSI14",
            reason="历史不足，RSI14 尚无值",
            impact="RSI 不参与评分",
        ))
    else:
        rsi = float(p_last.rsi14)
        if rsi >= RSI_OVERBOUGHT:
            ev.append(Evidence(
                dimension=DIM_MOMENTUM, direction=DIR_BEARISH,
                strength=_clamp((rsi - RSI_OVERBOUGHT) / 20.0 + 0.35, 0.35, 0.75),
                weight=0.0,
                title="RSI 超买",
                detail=f"RSI14 = {rsi:.2f}，高于 {RSI_OVERBOUGHT:.0f}，短线动能过热，存在回落风险",
                basis={"rsi14": round(rsi, 2), "threshold": RSI_OVERBOUGHT},
            ))
        elif rsi <= RSI_OVERSOLD:
            ev.append(Evidence(
                dimension=DIM_MOMENTUM, direction=DIR_BULLISH,
                strength=_clamp((RSI_OVERSOLD - rsi) / 20.0 + 0.35, 0.35, 0.75),
                weight=0.0,
                title="RSI 超卖",
                detail=f"RSI14 = {rsi:.2f}，低于 {RSI_OVERSOLD:.0f}，短线动能偏冷，存在反弹可能",
                basis={"rsi14": round(rsi, 2), "threshold": RSI_OVERSOLD},
            ))
        else:
            direction = DIR_BULLISH if rsi >= RSI_MID else DIR_BEARISH
            ev.append(Evidence(
                dimension=DIM_MOMENTUM, direction=direction,
                strength=_clamp(abs(rsi - RSI_MID) / 40.0 + 0.15, 0.15, 0.5),
                weight=0.0,
                title="RSI 位于中轴" + ("上方" if rsi >= RSI_MID else "下方"),
                detail=f"RSI14 = {rsi:.2f}，位于 50 中轴{'上方' if rsi >= RSI_MID else '下方'}，动量偏{'多' if rsi >= RSI_MID else '空'}但不极端",
                basis={"rsi14": round(rsi, 2), "threshold": RSI_MID},
            ))

    # MACD 柱
    if p_last.macd_hist is None or p_last.macd_dif is None or p_last.macd_dea is None:
        miss.append(MissingItem(
            item="MACD",
            reason="历史不足，MACD(12,26,9) 尚无值",
            impact="MACD 不参与评分",
        ))
    else:
        hist = float(p_last.macd_hist)
        dif = float(p_last.macd_dif)
        dea = float(p_last.macd_dea)
        # 柱状体相对 DIF/DEA 位置
        if hist > 0 and dif >= dea:
            ev.append(Evidence(
                dimension=DIM_MOMENTUM, direction=DIR_BULLISH,
                strength=_clamp(0.35 + min(abs(hist) / max(abs(dea), 1.0), 0.4), 0.3, 0.75),
                weight=0.0,
                title="MACD 金叉区间",
                detail=f"DIF({dif:.3f}) ≥ DEA({dea:.3f})，柱状体 {hist:.3f} 为正，动量偏多",
                basis={"dif": round(dif, 3), "dea": round(dea, 3), "hist": round(hist, 3)},
            ))
        elif hist < 0 and dif <= dea:
            ev.append(Evidence(
                dimension=DIM_MOMENTUM, direction=DIR_BEARISH,
                strength=_clamp(0.35 + min(abs(hist) / max(abs(dea), 1.0), 0.4), 0.3, 0.75),
                weight=0.0,
                title="MACD 死叉区间",
                detail=f"DIF({dif:.3f}) ≤ DEA({dea:.3f})，柱状体 {hist:.3f} 为负，动量偏空",
                basis={"dif": round(dif, 3), "dea": round(dea, 3), "hist": round(hist, 3)},
            ))
        else:
            ev.append(Evidence(
                dimension=DIM_MOMENTUM, direction=DIR_NEUTRAL,
                strength=0.25, weight=0.0,
                title="MACD 动量不明显",
                detail=f"DIF({dif:.3f}) 与 DEA({dea:.3f}) 关系不明确，柱状体 {hist:.3f}",
                basis={"dif": round(dif, 3), "dea": round(dea, 3), "hist": round(hist, 3)},
            ))
    return ev, miss, meta


# ---------------------------------------------------------------------------
# 维度三：量能（OBV / CVD / 成交量）
# ---------------------------------------------------------------------------

def _volume_evidence(klines: list[Kline], points: list[IndicatorPoint]
                     ) -> tuple[list[Evidence], list[MissingItem], dict[str, Any]]:
    ev: list[Evidence] = []
    miss: list[MissingItem] = []
    meta: dict[str, Any] = {}
    pairs = _align(klines, points)
    if not pairs:
        miss.append(MissingItem(
            item="量能",
            reason="没有可用的已收盘指标点（OBV/CVD/量均）",
            impact="量能维度不参与评分",
        ))
        return ev, miss, meta

    # 量能斜率用 20 根窗口（更长，避免震荡行情中 10 根局部单边被误判为强信号）
    lookback = min(20, len(pairs) - 1)
    k_last, p_last = pairs[-1]
    meta["volume"] = round(float(k_last.volume), 2)
    meta["volume_ma20"] = None if p_last.volume_ma20 is None else round(float(p_last.volume_ma20), 2)

    # 成交量相对量均
    if p_last.volume_ma20 is None or p_last.volume_ma20 <= 0:
        miss.append(MissingItem(
            item="量均20",
            reason="历史不足，量均 20 尚无值",
            impact="成交量放大判断不参与评分",
        ))
    else:
        ratio = float(k_last.volume) / float(p_last.volume_ma20)
        meta["volume_ratio"] = round(ratio, 2)
        if ratio >= VOLUME_SPIKE_RATIO:
            # 放量方向取决于当根涨跌
            up = k_last.close >= k_last.open
            ev.append(Evidence(
                dimension=DIM_VOLUME, direction=DIR_BULLISH if up else DIR_BEARISH,
                strength=_clamp(0.35 + (ratio - VOLUME_SPIKE_RATIO) * 0.2, 0.35, 0.75),
                weight=0.0,
                title="成交量放大",
                detail=f"最新已收盘 K 线成交量 {ratio:.2f}× 量均20，配合价格{'上涨' if up else '下跌'}，{'多头' if up else '空头'}参与度提升",
                basis={"volume": round(float(k_last.volume), 2),
                       "volume_ma20": round(float(p_last.volume_ma20), 2), "ratio": round(ratio, 2)},
            ))

    # OBV 斜率（近 lookback 根变化）。
    # 归一化用区间极差（与背离模块一致）：累计型指标数值依赖起点，
    # 用绝对值做分母会在 OBV 接近 0 时放大微小变化，产生虚假强信号。
    obv_vals = [p.obv for _, p in pairs if p.obv is not None]
    if len(obv_vals) >= 2:
        start_idx = max(0, len(obv_vals) - 1 - lookback)
        window_obv = obv_vals[start_idx:]
        a = window_obv[0]
        b = window_obv[-1]
        delta = b - a
        span = max(window_obv) - min(window_obv)
        if span > 0:
            rel = delta / span
            meta["obv_change_rel"] = round(rel, 4)
            if abs(rel) >= 0.25:
                direction = DIR_BULLISH if delta > 0 else DIR_BEARISH
                ev.append(Evidence(
                    dimension=DIM_VOLUME, direction=direction,
                    strength=_clamp(abs(rel) * 0.7 * _efficiency_ratio(window_obv), 0.05, 0.7),
                    weight=0.0,
                    title=f"OBV 近 {lookback} 根{'上升' if delta > 0 else '下降'}",
                    detail=f"OBV 由 {a:.0f} 变为 {b:.0f}（区间极差 {span:.0f}，净变化占比 {rel * 100:.1f}%），量能{'积累' if delta > 0 else '流出'}",
                    basis={"from": round(a, 2), "to": round(b, 2),
                           "span": round(span, 2), "change_rel": round(rel, 4)},
                ))
    else:
        miss.append(MissingItem(
            item="OBV",
            reason="OBV 序列不足",
            impact="OBV 不参与评分",
        ))

    # CVD（K 线级，单市场独立序列）斜率
    cvd_vals = [p.cvd for _, p in pairs if p.cvd is not None]
    if len(cvd_vals) >= 2:
        start_idx = max(0, len(cvd_vals) - 1 - lookback)
        window_cvd = cvd_vals[start_idx:]
        a = window_cvd[0]
        b = window_cvd[-1]
        delta = b - a
        # 归一化：用区间极差（累计型指标依赖起点，极差与起点无关）
        span = max(window_cvd) - min(window_cvd)
        if span > 0:
            rel = delta / span
            meta["cvd_delta_rel"] = round(rel, 4)
            if abs(rel) >= 0.25:
                direction = DIR_BULLISH if delta > 0 else DIR_BEARISH
                ev.append(Evidence(
                    dimension=DIM_VOLUME, direction=direction,
                    strength=_clamp(abs(rel) * 0.7 * _efficiency_ratio(window_cvd), 0.05, 0.7),
                    weight=0.0,
                    title=f"主动买卖净额（CVD）近 {lookback} 根{'转强' if delta > 0 else '转弱'}",
                    detail=f"K 线级 CVD 变化 {delta:.2f}（区间极差 {span:.2f}，净变化占比 {rel * 100:.1f}%），主动{'买入' if delta > 0 else '卖出'}占优",
                    basis={"cvd_from": round(a, 2), "cvd_to": round(b, 2),
                           "delta": round(delta, 2), "span": round(span, 2),
                           "precision": "kline"},
                ))
    else:
        miss.append(MissingItem(
            item="CVD",
            reason="CVD 序列不足（K 线级，单市场独立累计）",
            impact="CVD 不参与评分",
        ))
    return ev, miss, meta

# ---------------------------------------------------------------------------
# 维度四：衍生品（OI / Funding / 多空比）—— 强制新鲜度检查
# ---------------------------------------------------------------------------

def _derivative_evidence(derivatives: dict[str, Any] | None, now_ms: int,
                         *, applicable: bool = True
                         ) -> tuple[list[Evidence], list[MissingItem], dict[str, Any]]:
    """衍生品数据来自 DerivativeService.snapshot()。

    严格约束：
    - 现货分析不传 derivatives（None）且 applicable=False => 该维度对现货"不适用"，
      不记为缺失、不影响置信度（现货本就没有衍生品数据，不是数据缺失）。
    - 永续市场 applicable=True：derivatives 为 None 或任一 metric missing=True /
      新鲜度不达标 => 记为缺失并写明原因，不当作中性。
    """
    ev: list[Evidence] = []
    miss: list[MissingItem] = []
    meta: dict[str, Any] = {}
    if not derivatives:
        if not applicable:
            # 现货：衍生品维度不适用，不是缺失，不降置信度
            return ev, miss, meta
        miss.append(MissingItem(
            item="衍生品数据",
            reason="当前分析未提供永续衍生品快照",
            impact="衍生品维度不参与评分，置信度下调",
        ))
        return ev, miss, meta

    metrics = derivatives.get("metrics") or {}

    def _get(metric: str) -> dict[str, Any] | None:
        m = metrics.get(metric)
        return m if isinstance(m, dict) else None

    # ---- OI ----
    oi = _get("open_interest")
    if oi is None:
        miss.append(MissingItem(item="Open Interest", reason="无 OI 记录", impact="OI 不参与评分"))
    elif oi.get("missing"):
        miss.append(MissingItem(
            item="Open Interest",
            reason=f"采集缺失：{oi.get('last_error') or oi.get('status_kind') or '未知原因'}",
            impact="OI 不参与评分",
        ))
    else:
        fresh, why = _freshness(oi.get("ts"), "open_interest", now_ms)
        if not fresh:
            miss.append(MissingItem(
                item="Open Interest",
                reason=f"数据不可用：{why}（ts={oi.get('ts')}）",
                impact="过期 OI 不参与当前结论",
            ))
        else:
            val = oi.get("value")
            usd = oi.get("value_usd")
            meta["open_interest"] = val
            meta["open_interest_usd"] = usd
            # 单点 OI 无法算变化率：只看有无，方向记为信息项（不投票）
            ev.append(Evidence(
                dimension=DIM_DERIVATIVE, direction=DIR_NEUTRAL,
                strength=0.2, weight=0.0,
                title="Open Interest 快照可用",
                detail=f"OI = {val:.2f}（名义价值约 {usd:.0f} USD），仅单点快照，未计算变化率方向",
                basis={"value": val, "value_usd": usd, "ts": oi.get("ts")},
            ))

    # ---- Funding Rate ----
    fr = _get("funding_rate")
    if fr is None:
        miss.append(MissingItem(item="Funding Rate", reason="无资金费率记录", impact="资金费率不参与评分"))
    elif fr.get("missing"):
        miss.append(MissingItem(
            item="Funding Rate",
            reason=f"采集缺失：{fr.get('last_error') or fr.get('status_kind') or '未知原因'}",
            impact="资金费率不参与评分",
        ))
    else:
        fresh, why = _freshness(fr.get("ts"), "funding_rate", now_ms)
        if not fresh:
            miss.append(MissingItem(
                item="Funding Rate",
                reason=f"数据不可用：{why}（ts={fr.get('ts')}）",
                impact="过期资金费率不参与当前结论",
            ))
        else:
            rate = fr.get("value")
            meta["funding_rate"] = rate
            if rate is None:
                miss.append(MissingItem(item="Funding Rate", reason="值为空", impact="不参与评分"))
            else:
                rate_f = float(rate)
                if rate_f >= FUNDING_EXTREME_HIGH:
                    ev.append(Evidence(
                        dimension=DIM_DERIVATIVE, direction=DIR_BEARISH,
                        strength=_clamp(0.3 + (rate_f - FUNDING_EXTREME_HIGH) * 400, 0.3, 0.7),
                        weight=0.0,
                        title="资金费率偏高（多头拥挤）",
                        detail=f"Funding Rate = {rate_f * 100:.4f}%/期，高于 {FUNDING_EXTREME_HIGH * 100:.2f}%，多头持仓成本偏高，存在回调风险",
                        basis={"funding_rate": rate_f, "threshold": FUNDING_EXTREME_HIGH},
                    ))
                elif rate_f <= FUNDING_EXTREME_LOW:
                    ev.append(Evidence(
                        dimension=DIM_DERIVATIVE, direction=DIR_BULLISH,
                        strength=_clamp(0.3 + (FUNDING_EXTREME_LOW - rate_f) * 400, 0.3, 0.7),
                        weight=0.0,
                        title="资金费率偏负（空头拥挤）",
                        detail=f"Funding Rate = {rate_f * 100:.4f}%/期，低于 {FUNDING_EXTREME_LOW * 100:.2f}%，空头持仓成本偏高，存在反弹可能",
                        basis={"funding_rate": rate_f, "threshold": FUNDING_EXTREME_LOW},
                    ))
                else:
                    ev.append(Evidence(
                        dimension=DIM_DERIVATIVE, direction=DIR_NEUTRAL,
                        strength=0.2, weight=0.0,
                        title="资金费率中性",
                        detail=f"Funding Rate = {rate_f * 100:.4f}%/期，处于中性区间",
                        basis={"funding_rate": rate_f},
                    ))

    # ---- 多空账户比（全局口径；top_* 需 API Key，可能缺失）----
    lsr = _get("global_long_short_account_ratio")
    if lsr is None:
        miss.append(MissingItem(item="多空账户比", reason="无全局多空比记录", impact="多空比不参与评分"))
    elif lsr.get("missing"):
        miss.append(MissingItem(
            item="多空账户比",
            reason=f"采集缺失：{lsr.get('last_error') or lsr.get('status_kind') or '未知原因'}",
            impact="多空比不参与评分",
        ))
    else:
        fresh, why = _freshness(lsr.get("ts"), "global_long_short_account_ratio", now_ms)
        if not fresh:
            miss.append(MissingItem(
                item="多空账户比",
                reason=f"数据不可用：{why}（ts={lsr.get('ts')}）",
                impact="过期多空比不参与当前结论",
            ))
        else:
            ratio = lsr.get("value")
            meta["global_long_short_account_ratio"] = ratio
            if ratio is not None:
                r = float(ratio)
                if r >= 1.5:
                    ev.append(Evidence(
                        dimension=DIM_DERIVATIVE, direction=DIR_BEARISH,
                        strength=_clamp(0.25 + (r - 1.5) * 0.4, 0.25, 0.6),
                        weight=0.0,
                        title="散户多头占优（反向指标）",
                        detail=f"全局多空账户比 = {r:.3f}（账户数口径），多头账户明显多于空头，情绪偏拥挤",
                        basis={"ratio": round(r, 3), "ratio_scope": "account"},
                    ))
                elif r <= 0.7:
                    ev.append(Evidence(
                        dimension=DIM_DERIVATIVE, direction=DIR_BULLISH,
                        strength=_clamp(0.25 + (0.7 - r) * 0.4, 0.25, 0.6),
                        weight=0.0,
                        title="散户空头占优（反向指标）",
                        detail=f"全局多空账户比 = {r:.3f}（账户数口径），空头账户明显多于多头，情绪偏悲观",
                        basis={"ratio": round(r, 3), "ratio_scope": "account"},
                    ))
                else:
                    ev.append(Evidence(
                        dimension=DIM_DERIVATIVE, direction=DIR_NEUTRAL,
                        strength=0.2, weight=0.0,
                        title="多空账户比中性",
                        detail=f"全局多空账户比 = {r:.3f}（账户数口径），情绪均衡",
                        basis={"ratio": round(r, 3), "ratio_scope": "account"},
                    ))

    # top_* 指标：仅记录缺失原因，不参与评分（多数环境无 API Key）
    for metric in ("top_long_short_account_ratio", "top_long_short_position_ratio"):
        m = _get(metric)
        if m is None or m.get("missing"):
            miss.append(MissingItem(
                item=metric,
                reason=f"不可用：{((m or {}).get('last_error') or (m or {}).get('status_kind') or '无记录')}",
                impact="不参与评分（该指标需 API Key）",
            ))
    return ev, miss, meta


# ---------------------------------------------------------------------------
# 维度五：背离（修正项，不独立决定结论）
# ---------------------------------------------------------------------------

def _divergence_evidence(signals: Iterable[Any]) -> tuple[list[Evidence], list[MissingItem], dict[str, Any]]:
    ev: list[Evidence] = []
    miss: list[MissingItem] = []
    meta: dict[str, Any] = {"total": 0, "bullish": 0, "bearish": 0, "confirmed": 0, "pending": 0}
    sig_list = [s for s in signals if s is not None]
    meta["total"] = len(sig_list)
    if not sig_list:
        meta["note"] = "当前窗口内无背离信号"
        return ev, miss, meta

    # 只看最近的若干条；越新的信号相关性越高
    recent = sorted(sig_list, key=lambda s: s.p2_time)[-5:]
    for s in recent:
        d = s.div_type
        if d == DIV_BULLISH:
            meta["bullish"] += 1
        elif d == DIV_BEARISH:
            meta["bearish"] += 1
        if s.status == DIV_STATUS_CONFIRMED:
            meta["confirmed"] += 1
        elif s.status == DIV_STATUS_PENDING:
            meta["pending"] += 1
        strength_base = {"weak": 0.25, "medium": 0.5, "strong": 0.75}.get(s.strength, 0.3)
        if s.status == DIV_STATUS_CONFIRMED:
            strength = _clamp(strength_base + 0.15, 0.2, 0.85)
        else:
            strength = _clamp(strength_base * 0.7, 0.1, 0.6)
        direction = DIR_BULLISH if d == DIV_BULLISH else DIR_BEARISH
        kind_label = "底背离" if d == DIV_BULLISH else "顶背离"
        status_label = "已确认" if s.status == DIV_STATUS_CONFIRMED else "待确认"
        ev.append(Evidence(
            dimension=DIM_DIVERGENCE, direction=direction,
            strength=strength, weight=0.0,
            title=f"{s.indicator.upper()} {kind_label}（{status_label}）",
            detail=(
                f"{s.indicator.upper()} {kind_label}，强度 {s.strength}，状态 {status_label}；"
                f"价格 {_fmt_price(s.p1_price)} → {_fmt_price(s.p2_price)}，"
                f"指标 {s.p1_indicator:.4g} → {s.p2_indicator:.4g}。"
                "背离为形态类潜在信号，仅作修正参考，不构成确定性结论。"
            ),
            basis={
                "indicator": s.indicator,
                "div_type": s.div_type,
                "status": s.status,
                "strength": s.strength,
                "p1_time": s.p1_time, "p1_price": _fmt_price(s.p1_price), "p1_indicator": s.p1_indicator,
                "p2_time": s.p2_time, "p2_price": _fmt_price(s.p2_price), "p2_indicator": s.p2_indicator,
                "confirmed_at": s.confirmed_at, "confirm_price": s.confirm_price,
            },
            kind=KIND_INFERENCE,
        ))
    return ev, miss, meta

# ---------------------------------------------------------------------------
# 关键支撑阻力（必须来自真实 K 线结构，不凭空生成）
# ---------------------------------------------------------------------------

def _support_resistance(klines: list[Kline], signals: Iterable[Any]
                        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """用已收盘 K 线的 swing 高/低点聚合价格区域。

    返回 (supports, resistances, meta)。ref_price 取最新已收盘 K 线收盘价。
    supports 为低于现价的区域（近→远），resistances 为高于现价的区域（近→远）。
    """
    closed = _closed_klines(klines)
    meta: dict[str, Any] = {}
    if len(closed) < SR_SWING_LEFT + SR_SWING_RIGHT + 2:
        meta["note"] = f"已收盘 K 线不足（{len(closed)} 根），无法可靠聚合支撑阻力"
        return [], [], meta

    window = closed[-SR_LOOKBACK:]
    ref = window[-1].close
    meta["ref_price"] = _fmt_price(ref)
    meta["window_bars"] = len(window)

    highs_idx = _swing_indices(window, kind="high")
    lows_idx = _swing_indices(window, kind="low")

    raw: list[tuple[float, int, str]] = []
    for i in highs_idx:
        raw.append((window[i].high, window[i].open_time, "swing_high"))
    for i in lows_idx:
        raw.append((window[i].low, window[i].open_time, "swing_low"))
    # 回退：单调走势下没有 swing 局部极值，但真实 K 线仍提供了结构性价位。
    # 取窗口内滚动极值（每 N 根的分段极值）作为候选，全部来自真实已收盘 K 线，
    # 不凭空生成。仅在 swing 过少时启用，避免与 swing 重复。
    if len(raw) < 4 and len(window) >= SR_SWING_LEFT + SR_SWING_RIGHT + 2:
        seg = max(5, len(window) // 8)
        for start in range(0, len(window), seg):
            chunk = window[start:start + seg]
            if not chunk:
                continue
            hi_k = max(chunk, key=lambda k: k.high)
            lo_k = min(chunk, key=lambda k: k.low)
            raw.append((hi_k.high, hi_k.open_time, "segment_high"))
            raw.append((lo_k.low, lo_k.open_time, "segment_low"))
    # 背离区间极值也作为结构依据（客观数据，来自已有信号）
    for s in signals:
        for attr in ("price_low", "price_high"):
            v = getattr(s, attr, None)
            if v is not None and ref > 0:
                raw.append((float(v), s.p2_time, f"divergence_{attr}"))

    zones = _cluster_levels(raw, ref)
    supports: list[dict[str, Any]] = []
    resistances: list[dict[str, Any]] = []
    for z in zones:
        if z["center"] < ref:
            supports.append(z)
        elif z["center"] > ref:
            resistances.append(z)
    # 距现价从近到远
    supports.sort(key=lambda z: ref - z["center"])
    resistances.sort(key=lambda z: z["center"] - ref)
    supports = supports[:SR_MAX_LEVELS]
    resistances = resistances[:SR_MAX_LEVELS]
    meta["support_count"] = len(supports)
    meta["resistance_count"] = len(resistances)
    return supports, resistances, meta


# ---------------------------------------------------------------------------
# 评分聚合（非简单投票）
# ---------------------------------------------------------------------------

def _aggregate(evidences: list[Evidence]) -> dict[str, Any]:
    """按维度先聚合，再跨维度加权。

    规则：
    1. 同维度内：净方向 = Σ(方向符号 * 强度)；维度强度 = |净方向| / Σ强度（一致性）。
       若同维度内多空证据相互抵消，则该维度贡献趋近 0（冲突被识别，不强行投票）。
    2. 跨维度：维度得分 = 净方向 * DIMENSION_WEIGHTS[dim] * 该维度置信度（数据完整性）。
    3. 背离维度仅作为修正项：权重固定 0.5，且其得分上限被限制（避免单靠背离下结论）。
    4. 最终净分 = Σ维度得分 / Σ有效维度权重，落到 [-1, 1]。
    """
    by_dim: dict[str, list[Evidence]] = {}
    for e in evidences:
        by_dim.setdefault(e.dimension, []).append(e)

    dim_results: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    effective_dims = 0

    for dim, items in by_dim.items():
        signed_total = 0.0
        abs_total = 0.0
        for e in items:
            sign = 1.0 if e.direction == DIR_BULLISH else (-1.0 if e.direction == DIR_BEARISH else 0.0)
            signed_total += sign * e.strength
            abs_total += e.strength
        if abs_total <= 0:
            continue
        net = signed_total / abs_total          # [-1, 1]，方向
        consistency = abs(signed_total) / abs_total  # [0, 1]，维度内一致性
        # 证据强度量级：同维度证据的平均强度（0..1）。
        # 若不乘该量级，单条弱证据（如 strength=0.1）会因 consistency=1
        # 而拿到满额权重，与强证据无异 —— 这是必须避免的"简单投票"。
        avg_strength = abs_total / len(items) if items else 0.0
        w = DIMENSION_WEIGHTS.get(dim, 0.5)
        dim_score = net * w * consistency * _clamp(avg_strength, 0.0, 1.0)
        # 背离作为修正项：限制其最大贡献
        if dim == DIM_DIVERGENCE:
            dim_score = _clamp(dim_score, -0.3, 0.3)
        dim_results[dim] = {
            "dimension": dim,
            "label": DIMENSION_LABELS.get(dim, dim),
            "net_direction": round(net, 3),
            "consistency": round(consistency, 3),
            "weight": w,
            "score": round(dim_score, 3),
            "evidence_count": len(items),
            "conflict": bool(any(e.direction == DIR_BULLISH for e in items)
                             and any(e.direction == DIR_BEARISH for e in items)),
        }
        # 只有同维度存在明确方向（net != 0）才计入有效维度权重
        if abs(net) > 0.05 and avg_strength > 0.0:
            weighted_sum += dim_score
            weight_total += w
            effective_dims += 1

    net_score = (weighted_sum / weight_total) if weight_total > 0 else 0.0
    net_score = _clamp(net_score, -1.0, 1.0)
    return {
        "net_score": round(net_score, 3),
        "effective_dimensions": effective_dims,
        "weight_total": round(weight_total, 3),
        "dimensions": list(dim_results.values()),
    }


def _conclude(net_score: float, confidence: float, effective_dims: int,
              missing_count: int, total_evidence: int) -> tuple[str, str]:
    """把净分与置信度映射为四类结论，并给出理由。"""
    if total_evidence == 0:
        return CONCLUSION_INSUFFICIENT, "没有任何可用的有效证据，无法给出方向判断"
    if effective_dims < MIN_EVIDENCE_DIMENSIONS:
        return CONCLUSION_INSUFFICIENT, (
            f"有效证据维度仅 {effective_dims} 个（至少需 {MIN_EVIDENCE_DIMENSIONS} 个），证据不足"
        )
    if confidence < MIN_CONFIDENCE:
        return CONCLUSION_INSUFFICIENT, (
            f"综合置信度 {confidence:.2f} 低于阈值 {MIN_CONFIDENCE:.2f}（缺失 {missing_count} 项数据），证据不足"
        )
    if net_score >= SCORE_BULLISH:
        return CONCLUSION_BULLISH, f"综合净分 {net_score:+.3f} ≥ {SCORE_BULLISH:+.2f}，多维证据偏多"
    if net_score <= SCORE_BEARISH:
        return CONCLUSION_BEARISH, f"综合净分 {net_score:+.3f} ≤ {SCORE_BEARISH:+.2f}，多维证据偏空"
    return CONCLUSION_RANGE, (
        f"综合净分 {net_score:+.3f} 位于 [{SCORE_BEARISH:+.2f}, {SCORE_BULLISH:+.2f}] 区间，多空证据交织"
    )

# ---------------------------------------------------------------------------
# 市场风险 / 后续观察条件 / 观点失效条件
# ---------------------------------------------------------------------------

def _risks(klines: list[Kline], points: list[IndicatorPoint],
           derivatives: dict[str, Any] | None, now_ms: int,
           missing: list[MissingItem], conclusion: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    closed = _closed_klines(klines)
    pairs = _align(klines, points)

    # 波动风险：近 20 根已收盘 K 线的高低振幅
    if len(closed) >= 20:
        win = closed[-20:]
        hi = max(k.high for k in win)
        lo = min(k.low for k in win)
        amp = _safe_div(hi - lo, lo)
        if amp is not None:
            out.append({
                "title": "近期波动幅度",
                "detail": f"最近 20 根已收盘 K 线区间 {_fmt_price(lo)} ~ {_fmt_price(hi)}，振幅 {_pct(amp):.2f}%",
                "basis": {"low": _fmt_price(lo), "high": _fmt_price(hi), "amplitude_pct": _pct(amp)},
                "kind": KIND_OBJECTIVE,
            })

    # 指标极端
    if pairs:
        _, p = pairs[-1]
        if p.rsi14 is not None:
            rsi = float(p.rsi14)
            if rsi >= RSI_OVERBOUGHT or rsi <= RSI_OVERSOLD:
                out.append({
                    "title": "RSI 处于极端区间",
                    "detail": f"RSI14 = {rsi:.2f}，{'超买' if rsi >= RSI_OVERBOUGHT else '超卖'}，存在均值回归风险",
                    "basis": {"rsi14": round(rsi, 2)},
                    "kind": KIND_OBJECTIVE,
                })

    # 衍生品风险（新鲜且可用时）
    if derivatives:
        metrics = derivatives.get("metrics") or {}
        fr = metrics.get("funding_rate")
        if isinstance(fr, dict) and not fr.get("missing") and fr.get("value") is not None:
            fresh, _ = _freshness(fr.get("ts"), "funding_rate", now_ms)
            if fresh:
                rate = float(fr["value"])
                if abs(rate) >= FUNDING_EXTREME_HIGH:
                    out.append({
                        "title": "资金费率极端",
                        "detail": f"Funding Rate = {rate * 100:.4f}%/期，{'多头' if rate > 0 else '空头'}拥挤，存在{'回调' if rate > 0 else '反弹'}风险",
                        "basis": {"funding_rate": rate},
                        "kind": KIND_OBJECTIVE,
                    })
        oi = metrics.get("open_interest")
        if isinstance(oi, dict) and oi.get("missing"):
            out.append({
                "title": "衍生品数据缺失",
                "detail": f"OI 采集失败（{oi.get('last_error') or oi.get('status_kind')}），无法评估杠杆变化风险",
                "basis": {"status_kind": oi.get("status_kind")},
                "kind": KIND_OBJECTIVE,
            })

    # 数据缺失导致的判断风险
    if missing:
        out.append({
            "title": "数据缺失影响判断",
            "detail": f"共 {len(missing)} 项数据缺失：" + "；".join(m.item for m in missing[:5]),
            "basis": {"missing_items": [m.item for m in missing]},
            "kind": KIND_OBJECTIVE,
        })

    if conclusion == CONCLUSION_INSUFFICIENT:
        out.append({
            "title": "结论可靠性不足",
            "detail": "当前有效证据维度或置信度不足，结论为信号不足，不应据此做方向判断",
            "basis": {},
            "kind": KIND_INFERENCE,
        })
    return out


def _observations(klines: list[Kline], supports: list[dict[str, Any]],
                  resistances: list[dict[str, Any]], conclusion: str,
                  net_score: float) -> list[dict[str, Any]]:
    """后续观察条件：基于关键价位与阈值，给出可验证的观察点。"""
    out: list[dict[str, Any]] = []
    closed = _closed_klines(klines)
    ref = closed[-1].close if closed else None

    if resistances and ref is not None:
        r = resistances[0]
        out.append({
            "title": "上方压力突破与否",
            "detail": f"若价格放量突破压力区 {r['low']} ~ {r['high']}（中心 {r['center']}），多头结构有望延续；受阻回落则维持区间判断",
            "basis": {"zone_low": r["low"], "zone_high": r["high"], "ref_price": _fmt_price(ref)},
            "kind": KIND_INFERENCE,
        })
    if supports and ref is not None:
        s = supports[0]
        out.append({
            "title": "下方支撑是否守住",
            "detail": f"若价格回落至支撑区 {s['low']} ~ {s['high']}（中心 {s['center']}）并获得承接，空头动能减弱；跌破则结构转弱",
            "basis": {"zone_low": s["low"], "zone_high": s["high"], "ref_price": _fmt_price(ref)},
            "kind": KIND_INFERENCE,
        })
    if not supports and not resistances:
        out.append({
            "title": "关键价位暂不可得",
            "detail": "已收盘 K 线不足以聚合出可靠的支撑阻力区域，建议等待更多数据后再判断",
            "basis": {},
            "kind": KIND_INFERENCE,
        })
    out.append({
        "title": "关注后续证据变化",
        "detail": (
            "观察 RSI/MACD 动量、成交量与 CVD 是否与当前方向一致；"
            "若新增证据与当前结论冲突，需重新评估"
        ),
        "basis": {"net_score": net_score, "conclusion": conclusion},
        "kind": KIND_INFERENCE,
    })
    return out


def _invalidation(klines: list[Kline], supports: list[dict[str, Any]],
                  resistances: list[dict[str, Any]], conclusion: str,
                  net_score: float) -> list[dict[str, Any]]:
    """观点失效条件：必须有数值依据；无法可靠判断时明确说明。"""
    out: list[dict[str, Any]] = []
    closed = _closed_klines(klines)
    if not closed:
        out.append({
            "title": "无法给出失效条件",
            "detail": "没有已收盘 K 线数据，无法确定数值化的失效条件",
            "basis": {},
            "kind": KIND_INFERENCE,
        })
        return out
    ref = closed[-1].close

    if conclusion == CONCLUSION_BULLISH:
        if supports:
            s = supports[0]
            out.append({
                "title": "偏多观点失效条件",
                "detail": f"若已收盘价格跌破支撑区下沿 {s['low']}（该区域由 {s['touch_count']} 次结构触及聚合），偏多结构失效",
                "basis": {"invalidate_below": s["low"], "zone": [s["low"], s["high"]]},
                "kind": KIND_INFERENCE,
            })
        else:
            out.append({
                "title": "偏多观点失效条件",
                "detail": f"当前无可靠支撑区；若已收盘价格跌破近期低点 {_fmt_price(min(k.low for k in closed[-20:]))}，偏多结构失效",
                "basis": {"invalidate_below": _fmt_price(min(k.low for k in closed[-20:]))},
                "kind": KIND_INFERENCE,
            })
    elif conclusion == CONCLUSION_BEARISH:
        if resistances:
            r = resistances[0]
            out.append({
                "title": "偏空观点失效条件",
                "detail": f"若已收盘价格突破压力区上沿 {r['high']}（该区域由 {r['touch_count']} 次结构触及聚合），偏空结构失效",
                "basis": {"invalidate_above": r["high"], "zone": [r["low"], r["high"]]},
                "kind": KIND_INFERENCE,
            })
        else:
            out.append({
                "title": "偏空观点失效条件",
                "detail": f"当前无可靠压力区；若已收盘价格突破近期高点 {_fmt_price(max(k.high for k in closed[-20:]))}，偏空结构失效",
                "basis": {"invalidate_above": _fmt_price(max(k.high for k in closed[-20:]))},
                "kind": KIND_INFERENCE,
            })
    elif conclusion == CONCLUSION_RANGE:
        parts = []
        basis: dict[str, Any] = {}
        if supports:
            parts.append(f"跌破支撑下沿 {supports[0]['low']}")
            basis["break_down_below"] = supports[0]["low"]
        if resistances:
            parts.append(f"突破压力上沿 {resistances[0]['high']}")
            basis["break_up_above"] = resistances[0]["high"]
        if parts:
            out.append({
                "title": "震荡观点失效条件",
                "detail": "若已收盘价格" + " 或 ".join(parts) + "，区间震荡判断失效",
                "basis": basis,
                "kind": KIND_INFERENCE,
            })
        else:
            out.append({
                "title": "震荡观点失效条件",
                "detail": "缺少可靠支撑阻力，无法给出数值化失效条件",
                "basis": {"ref_price": _fmt_price(ref)},
                "kind": KIND_INFERENCE,
            })
    else:
        out.append({
            "title": "信号不足，无观点失效条件",
            "detail": "当前结论为信号不足，未形成方向性观点，因此不存在失效条件",
            "basis": {"net_score": net_score},
            "kind": KIND_INFERENCE,
        })
    return out


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def analyze(
    *,
    market: str,
    symbol: str,
    interval: str,
    klines: list[Kline],
    points: list[IndicatorPoint],
    divergences: Iterable[Any] = (),
    derivatives: dict[str, Any] | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """纯规则综合分析。返回完整 8 要素 + 结论的字典结构。

    - derivatives: 仅永续市场传入 DerivativeService.snapshot()；现货必须为 None。
    - 所有结论都可追溯到具体数值依据；缺失数据保留原因，不当作中性。
    """
    now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
    missing: list[MissingItem] = []
    evidences: list[Evidence] = []
    meta: dict[str, Any] = {}

    # 数据可用性
    closed = _closed_klines(klines)
    if not closed:
        missing.append(MissingItem(
            item="已收盘 K 线",
            reason="当前 (market, interval) 没有已收盘 K 线",
            impact="无法进行结构与趋势判断",
        ))

    # 各维度证据
    t_ev, t_miss, t_meta = _trend_evidence(klines)
    m_ev, m_miss, m_meta = _momentum_evidence(klines, points)
    v_ev, v_miss, v_meta = _volume_evidence(klines, points)
    d_ev, d_miss, d_meta = _derivative_evidence(derivatives, now, applicable=(market == "futures"))
    g_ev, g_miss, g_meta = _divergence_evidence(divergences)

    evidences.extend(t_ev + m_ev + v_ev + d_ev + g_ev)
    missing.extend(t_miss + m_miss + v_miss + d_miss + g_miss)
    meta.update({
        "trend": t_meta, "momentum": m_meta, "volume": v_meta,
        "derivative": d_meta, "divergence": g_meta,
    })

    # 支撑阻力与评分
    supports, resistances, sr_meta = _support_resistance(klines, divergences)
    meta["support_resistance"] = sr_meta

    agg = _aggregate(evidences)
    # 置信度：有效维度占比 × 数据完整度（缺失越多越低）
    total_dims = len(DIMENSION_WEIGHTS)
    dim_coverage = agg["effective_dimensions"] / total_dims if total_dims else 0.0
    data_completeness = 1.0 - min(0.6, len(missing) * 0.08)
    confidence = _clamp(dim_coverage * data_completeness, 0.0, 1.0)

    conclusion, conclusion_reason = _conclude(
        agg["net_score"], confidence, agg["effective_dimensions"],
        len(missing), len(evidences),
    )

    risks = _risks(klines, points, derivatives, now, missing, conclusion)
    observations = _observations(klines, supports, resistances, conclusion, agg["net_score"])
    invalidation = _invalidation(klines, supports, resistances, conclusion, agg["net_score"])

    # 当前趋势摘要：综合均线结构与价格斜率，而非只取第一条证据。
    # 两者方向矛盾时明确标注「趋势分歧」并展示各自依据。
    trend_ev = [e for e in evidences if e.dimension == DIM_TREND]
    ma_ev = next((e for e in trend_ev if "均线" in e.title), None)
    slope_ev = next((e for e in trend_ev if "价格" in e.title and ("上行" in e.title or "下行" in e.title)), None)
    if not trend_ev:
        trend_summary = {
            "text": "趋势未知",
            "detail": "缺少足够的已收盘 K 线判定趋势结构",
            "direction": DIR_NEUTRAL,
            "basis": {},
            "kind": KIND_INFERENCE,
            "components": [],
        }
    else:
        parts = []
        components = []
        for e in (ma_ev, slope_ev):
            if e is None:
                continue
            components.append({
                "title": e.title,
                "direction": e.direction,
                "detail": e.detail,
                "basis": e.basis,
            })
        ma_dir = ma_ev.direction if ma_ev is not None else DIR_NEUTRAL
        slope_dir = slope_ev.direction if slope_ev is not None else DIR_NEUTRAL
        directional = {ma_dir, slope_dir} - {DIR_NEUTRAL}
        conflict = len(directional) > 1
        if conflict:
            text = "趋势分歧"
            detail = (f"均线结构（{ma_ev.title}）偏{_dir_label(ma_dir)}，"
                      f"价格斜率（{slope_ev.title}）偏{_dir_label(slope_dir)}，方向不一致")
            direction = DIR_NEUTRAL
            basis = {"ma": ma_ev.basis, "slope": slope_ev.basis}
        elif ma_ev is not None and slope_ev is not None:
            text = f"{ma_ev.title}，{slope_ev.title}"
            detail = f"{ma_ev.detail}；{slope_ev.detail}"
            direction = ma_dir if ma_dir != DIR_NEUTRAL else slope_dir
            basis = {"ma": ma_ev.basis, "slope": slope_ev.basis}
        else:
            t0 = ma_ev or slope_ev or trend_ev[0]
            text = t0.title
            detail = t0.detail
            direction = t0.direction
            basis = t0.basis
        trend_summary = {
            "text": text,
            "detail": detail,
            "direction": direction,
            "basis": basis,
            "kind": KIND_INFERENCE,
            "conflict": conflict,
            "components": components,
        }

    # 多空证据分列
    bull_ev = [e for e in evidences if e.direction == DIR_BULLISH]
    bear_ev = [e for e in evidences if e.direction == DIR_BEARISH]

    # 潜在背离（来自背离维度的信号）
    div_ev = [e for e in evidences if e.dimension == DIM_DIVERGENCE]

    result: dict[str, Any] = {
        "market": market,
        "symbol": symbol,
        "interval": interval,
        "as_of": now,
        "conclusion": conclusion,
        "conclusion_label": CONCLUSION_LABELS.get(conclusion, conclusion),
        "conclusion_reason": conclusion_reason,
        "confidence": round(confidence, 3),
        "score": {
            "net_score": agg["net_score"],
            "effective_dimensions": agg["effective_dimensions"],
            "weight_total": agg["weight_total"],
            "dimensions": agg["dimensions"],
            "thresholds": {
                "bullish": SCORE_BULLISH,
                "bearish": SCORE_BEARISH,
                "min_confidence": MIN_CONFIDENCE,
                "min_dimensions": MIN_EVIDENCE_DIMENSIONS,
            },
        },
        "objective": {
            "closed_kline_count": len(closed),
            "latest_close": _fmt_price(closed[-1].close) if closed else None,
            "latest_closed_open_time": closed[-1].open_time if closed else None,
            "meta": meta,
        },
        "inference": {
            "note": "以下内容为规则推断，不构成交易建议；证据明细见 evidence。",
            "confidence": round(confidence, 3),
        },
        # 八要素
        "elements": {
            "trend": trend_summary,
            "bullish_evidence": [e.as_dict() for e in bull_ev],
            "bearish_evidence": [e.as_dict() for e in bear_ev],
            "potential_divergence": {
                "count": len(div_ev),
                "note": "背离为形态类潜在信号，仅作修正参考，不构成确定性多空结论。",
                "items": [e.as_dict() for e in div_ev],
                "summary": g_meta,
            },
            "risks": risks,
            "support_resistance": {
                "ref_price": sr_meta.get("ref_price"),
                "window_bars": sr_meta.get("window_bars"),
                "supports": supports,
                "resistances": resistances,
                "note": sr_meta.get("note", "价格区域由已收盘 K 线的 swing 极值与背离区间聚合，附触及次数与来源"),
            },
            "observations": observations,
            "invalidation": invalidation,
        },
        "evidence": [e.as_dict() for e in evidences],
        "missing": [m.as_dict() for m in missing],
        "missing_count": len(missing),
    }
    return result