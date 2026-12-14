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