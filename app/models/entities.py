"""领域数据结构：跨层传递的纯 dataclass，不含 SQL、不含 IO。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 支持的周期 -> Binance 周期串（现货与合约一致）
INTERVALS: dict[str, str] = {
    "15m": "15m",
    "1h": "1h",
    "4h": "4h",
    "1d": "1d",
}

# 周期毫秒数，用于缺口检测与时间对齐
INTERVAL_MS: dict[str, int] = {
    "15m": 15 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}

# 支持的市场
MARKETS = ("spot", "futures")

SYMBOL = "BTCUSDT"


@dataclass(frozen=True)
class Kline:
    """一根 K 线。时间是毫秒 epoch（UTC）。"""

    market: str
    symbol: str
    interval: str
    open_time: int
    close_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float
    trade_count: int
    taker_buy_base: float
    taker_buy_quote: float
    is_closed: bool
    source: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "symbol": self.symbol,
            "interval": self.interval,
            "open_time": self.open_time,
            "close_time": self.close_time,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "quote_volume": self.quote_volume,
            "trade_count": self.trade_count,
            "taker_buy_base": self.taker_buy_base,
            "taker_buy_quote": self.taker_buy_quote,
            "is_closed": self.is_closed,
            "source": self.source,
        }


@dataclass
class MarketStatus:
    """一个 (market, interval) 通道的运行状态。前端据此显示缺失/来源/更新时间。"""

    market: str
    interval: str
    connected: bool = False
    last_ws_at: str | None = None
    last_rest_at: str | None = None
    last_kline_open_time: int | None = None
    last_error: str | None = None
    missing: bool = False
    source: str = ""
    reconnects: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "interval": self.interval,
            "connected": self.connected,
            "last_ws_at": self.last_ws_at,
            "last_rest_at": self.last_rest_at,
            "last_kline_open_time": self.last_kline_open_time,
            "last_error": self.last_error,
            "missing": self.missing,
            "source": self.source,
            "reconnects": self.reconnects,
        }


@dataclass(frozen=True)
class KlineQuery:
    market: str
    interval: str
    symbol: str = SYMBOL
    limit: int = 300
    end_time: int | None = None

    def normalized(self) -> "KlineQuery":
        if self.market not in MARKETS:
            raise ValueError(f"market 必须是 {MARKETS}，得到 {self.market!r}")
        if self.interval not in INTERVALS:
            raise ValueError(f"interval 必须是 {tuple(INTERVALS)}，得到 {self.interval!r}")
        limit = max(1, min(int(self.limit), 1000))
        return KlineQuery(
            market=self.market,
            interval=self.interval,
            symbol=self.symbol,
            limit=limit,
            end_time=self.end_time,
        )


# ---------------------------------------------------------------------------
# 衍生品（Phase 2A）：OI / Funding Rate / 多空比
# ---------------------------------------------------------------------------

# 严格区分的 metric_type。不同口径不得合并。
DERIV_METRIC_TYPES: tuple[str, ...] = (
    "open_interest",
    "funding_rate",
    "global_long_short_account_ratio",
    "top_long_short_account_ratio",
    "top_long_short_position_ratio",
)

# ratio_scope：账户数口径 / 持仓量口径。规则分析与报告必须显式注明。
DERIV_RATIO_SCOPE: dict[str, str] = {
    "global_long_short_account_ratio": "account",
    "top_long_short_account_ratio": "account",
    "top_long_short_position_ratio": "position",
}

# 需要 BINANCE_API_KEY 的 metric（可独立缺失，不影响其他采集）
DERIV_NEEDS_API_KEY: tuple[str, ...] = (
    "top_long_short_account_ratio",
    "top_long_short_position_ratio",
)

# 采集状态类型。区分"请求失败"与"周期无数据"。
DERIV_STATUS_OK = "ok"
DERIV_STATUS_EMPTY_CYCLE = "empty_cycle"
DERIV_STATUS_REQUEST_ERROR = "request_error"
DERIV_STATUS_NO_API_KEY = "no_api_key"


@dataclass
class DerivativeSnapshot:
    """一条衍生品快照。ts 语义按 metric_type 不同：

    - open_interest / *_long_short_*：ts = 接口返回的周期结束时间（毫秒 epoch）
    - funding_rate：ts = next_funding_time（本次费率适用结算时间，毫秒 epoch）
    """

    metric_type: str
    market: str
    symbol: str
    ts: int
    value: float
    extra: dict[str, Any] = field(default_factory=dict)
    source: str = ""
    missing: bool = False
    completeness: str = "full"

    def as_dict(self) -> dict[str, Any]:
        return {
            "metric_type": self.metric_type,
            "market": self.market,
            "symbol": self.symbol,
            "ts": self.ts,
            "value": self.value,
            "extra": dict(self.extra),
            "source": self.source,
            "missing": self.missing,
            "completeness": self.completeness,
        }


@dataclass
class DerivativeStatus:
    """一个衍生品 metric 的采集状态。

    status_kind 语义：
    - ok：最近一次请求成功且拿到数据。
    - empty_cycle：请求成功但该周期无数据（OI 常见，非错误），保留上一有效快照。
    - request_error：请求失败或不可用，missing=True，保留 last_success_at。
    - no_api_key：该指标需要 API Key 但未配置，missing=True，独立标记。

    last_success_at 语义：仅表示"最近一次采集成功的时间"，历史值会保留。
    当 status_kind 为 no_api_key / request_error 时，该字段不代表当前数据新鲜度，
    不得用它判断数据是否最新；当前是否可用只看 status_kind 与 missing。

    另注：本地 TokenBucket 是进程内节流，不等同于 Binance IP 级限频。
    """

    metric_type: str
    market: str = "futures"
    status_kind: str = DERIV_STATUS_OK
    connected: bool = False
    last_success_at: str | None = None
    last_error: str | None = None
    missing: bool = False
    source: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "metric_type": self.metric_type,
            "market": self.market,
            "status_kind": self.status_kind,
            "connected": self.connected,
            "missing": self.missing,
            "last_success_at": self.last_success_at,
            "last_error": self.last_error,
            "source": self.source,
        }
        scope = DERIV_RATIO_SCOPE.get(self.metric_type)
        if scope:
            out["ratio_scope"] = scope
        return out

# ---------------------------------------------------------------------------
# 技术指标（Phase 2B）：RSI / MACD / OBV / 量均 / CVD(kline 精度)
# 说明：衍生品类（OI 变化率 / Funding）不逐根计算，直接复用 DerivativeService 快照。
# ---------------------------------------------------------------------------

RSI_PERIODS: tuple[int, ...] = (6, 14, 24)
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
VOLUME_MA_PERIOD = 20

# 指标序列状态：ok / insufficient_history（数据不足，不伪造）
INDICATOR_STATUS_OK = "ok"
INDICATOR_STATUS_INSUFFICIENT = "insufficient_history"


@dataclass(frozen=True)
class IndicatorPoint:
    """一根 K 线对应的指标值。None 表示该点数据不足，禁止伪造。"""

    open_time: int
    close_time: int
    close: float
    is_closed: bool
    volume: float
    rsi6: float | None = None
    rsi14: float | None = None
    rsi24: float | None = None
    macd_dif: float | None = None
    macd_dea: float | None = None
    macd_hist: float | None = None
    volume_ma20: float | None = None
    obv: float | None = None
    delta: float | None = None
    cvd: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "open_time": self.open_time,
            "close_time": self.close_time,
            "close": self.close,
            "is_closed": self.is_closed,
            "volume": self.volume,
            "rsi6": self.rsi6,
            "rsi14": self.rsi14,
            "rsi24": self.rsi24,
            "macd_dif": self.macd_dif,
            "macd_dea": self.macd_dea,
            "macd_hist": self.macd_hist,
            "volume_ma20": self.volume_ma20,
            "obv": self.obv,
            "delta": self.delta,
            "cvd": self.cvd,
        }

# ---------------------------------------------------------------------------
# 背离识别（Phase 2C）
# ---------------------------------------------------------------------------

# 参与背离判定的指标
DIVERGENCE_INDICATORS: tuple[str, ...] = ("rsi", "macd", "obv", "cvd")

# 背离类型：顶背离（bearish）/ 底背离（bullish）
DIV_BEARISH = "bearish"
DIV_BULLISH = "bullish"

# 确认状态：confirmed = 第二个拐点之后价格已按背离方向走出来；
# pending = 第二个拐点刚确认，尚未得到后续价格确认（不得当作已确认）。
DIV_STATUS_PENDING = "pending"
DIV_STATUS_CONFIRMED = "confirmed"

# 信号强度：按价格与指标反向幅度差异的可靠分级，仅作参考，不构成交易建议。
DIV_STRENGTH_WEAK = "weak"
DIV_STRENGTH_MEDIUM = "medium"
DIV_STRENGTH_STRONG = "strong"


@dataclass(frozen=True)
class DivergenceSignal:
    """一条背离信号。两个拐点均取已确认（右侧已走出）的 pivot，避免重绘。"""

    market: str
    symbol: str
    interval: str
    indicator: str
    div_type: str
    status: str
    strength: str
    # 第一个（较早）拐点
    p1_time: int
    p1_price: float
    p1_indicator: float
    # 第二个（较晚）拐点
    p2_time: int
    p2_price: float
    p2_indicator: float
    # 确认信息
    confirmed_at: int | None = None
    confirm_price: float | None = None
    # 价格区间（两拐点之间的极值），用于前端展示"价格区间"
    price_low: float | None = None
    price_high: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "symbol": self.symbol,
            "interval": self.interval,
            "indicator": self.indicator,
            "div_type": self.div_type,
            "status": self.status,
            "strength": self.strength,
            "p1_time": self.p1_time,
            "p1_price": self.p1_price,
            "p1_indicator": self.p1_indicator,
            "p2_time": self.p2_time,
            "p2_price": self.p2_price,
            "p2_indicator": self.p2_indicator,
            "confirmed_at": self.confirmed_at,
            "confirm_price": self.confirm_price,
            "price_low": self.price_low,
            "price_high": self.price_high,
        }