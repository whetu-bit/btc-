"""USDT 永续行情：fapi.binance.com（公开只读，无需 Key）。"""
from __future__ import annotations

import logging
import time

import httpx

from app.models.entities import INTERVALS, SYMBOL, Kline
from app.providers.market.base import MarketProvider, MarketProviderError
from app.utils.rate_limiter import TokenBucket, futures_bucket
from app.utils.retry import RetryableError, with_retry

logger = logging.getLogger(__name__)

BASE_URL = "https://fapi.binance.com"
WS_BASE = "wss://fstream.binance.com/ws"


class BinanceFuturesProvider(MarketProvider):
    name = "fapi.binance.com"
    market = "futures"

    def __init__(self, *, timeout: float = 15.0, bucket: TokenBucket | None = None) -> None:
        self._client = httpx.AsyncClient(base_url=BASE_URL, timeout=timeout)
        self._bucket = bucket or futures_bucket()

    @property
    def ws_url(self) -> str:
        return WS_BASE

    def ws_stream(self, interval: str, symbol: str = SYMBOL) -> str:
        return f"{symbol.lower()}@kline_{INTERVALS[interval]}"

    async def fetch_klines(
        self,
        interval: str,
        *,
        limit: int = 300,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        if interval not in INTERVALS:
            raise MarketProviderError(f"不支持的周期 {interval!r}")
        params: dict[str, object] = {
            "symbol": SYMBOL,
            "interval": INTERVALS[interval],
            "limit": max(1, min(int(limit), 1500)),
        }
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)

        async def _do() -> list[dict]:
            await self._bucket.acquire(weight=2)  # klines weight=2
            try:
                resp = await self._client.get("/fapi/v1/klines", params=params)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise RetryableError(f"合约 K 线请求失败: {exc}") from exc
            if resp.status_code in (418, 429):
                raise RetryableError(f"合约限频 HTTP {resp.status_code}")
            if resp.status_code >= 500:
                raise RetryableError(f"合约服务端错误 HTTP {resp.status_code}")
            if resp.status_code != 200:
                raise MarketProviderError(
                    f"合约 K 线 HTTP {resp.status_code}: {resp.text[:200]}"
                )
            data = resp.json()
            if not isinstance(data, list):
                raise MarketProviderError("合约 K 线响应格式异常")
            return data

        try:
            rows = await with_retry(_do, attempts=3, label=f"futures:{interval}")
        except RetryableError as exc:
            raise MarketProviderError(str(exc)) from exc
        return [self._parse(interval, r) for r in rows]

    def _parse(self, interval: str, row: list) -> Kline:
        # close_time 尚未到达即为未收盘，避免把实时 K 线误标为已收盘。
        now_ms = int(time.time() * 1000)
        is_closed = int(row[6]) < now_ms
        return Kline(
            market=self.market,
            symbol=SYMBOL,
            interval=interval,
            open_time=int(row[0]),
            open=float(row[1]),
            high=float(row[2]),
            low=float(row[3]),
            close=float(row[4]),
            volume=float(row[5]),
            close_time=int(row[6]),
            quote_volume=float(row[7]),
            trade_count=int(row[8]),
            taker_buy_base=float(row[9]),
            taker_buy_quote=float(row[10]),
            is_closed=is_closed,
            source=self.name,
        )

    async def aclose(self) -> None:
        await self._client.aclose()
