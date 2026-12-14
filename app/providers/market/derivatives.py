"""衍生品数据 Provider（Phase 2A）：OI / Funding Rate / 多空比。

接口依据（Binance USD?-M 公开文档）：
- OI:              GET /futures/data/openInterestHist        period=5m，权重 0
- Funding Rate:    GET /fapi/v1/premiumIndex                  权重 1（带 symbol）
- 全市场账户多空比: GET /futures/data/globalLongShortAccountRatio  period=5m，权重 0
- 顶级交易员账户比: GET /futures/data/topLongShortAccountRatio      period=5m，需 X-MBX-APIKEY
- 顶级交易员持仓比: GET /futures/data/topLongShortPositionRatio     period=5m，需 X-MBX-APIKEY

安全约束：
- API Key 只放请求头，不写日志、不写数据库、不落盘。
- 缺 Key 时仅 top_* 两个指标不可用，其余指标照常采集。

语义区分：
- 请求失败 / HTTP 非 200 -> DerivativeRequestError（status=request_error）
- 请求成功但该周期无记录（OI 常见）-> 返回空列表（status=empty_cycle）
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.models.entities import SYMBOL
from app.utils.rate_limiter import TokenBucket, derivatives_bucket
from app.utils.retry import RetryableError, with_retry

logger = logging.getLogger(__name__)

BASE_URL = "https://fapi.binance.com"
SOURCE = "fapi.binance.com"


class DerivativeRequestError(RuntimeError):
    """衍生品接口不可用。调用方必须标 missing，禁止伪造数据。"""


class DerivativeProvider(ABC):
    """衍生品数据源接口。所有方法失败抛 DerivativeRequestError。"""

    name: str = "base"
    market: str = "futures"

    @abstractmethod
    async def fetch_open_interest(self, *, period: str, limit: int = 2) -> list[dict[str, Any]]:
        """返回 [{ts, value, value_usd}]，ts 为周期结束时间(ms)。无记录返回 []。"""

    @abstractmethod
    async def fetch_funding_rate(self) -> dict[str, Any]:
        """返回 {ts, value, next_funding_time, mark_price, index_price}。"""

    @abstractmethod
    async def fetch_long_short_ratio(self, metric_type: str, *, period: str, limit: int = 2) -> list[dict[str, Any]]:
        """按 metric_type 返回 [{ts, value, long_account, short_account}]。无记录返回 []。"""

    @abstractmethod
    def has_api_key(self) -> bool:
        """该 provider 是否配置了 API Key（用于需要 Key 的指标）。"""

    @abstractmethod
    async def aclose(self) -> None:
        pass


_LS_ENDPOINTS = {
    "global_long_short_account_ratio": "/futures/data/globalLongShortAccountRatio",
    "top_long_short_account_ratio": "/futures/data/topLongShortAccountRatio",
    "top_long_short_position_ratio": "/futures/data/topLongShortPositionRatio",
}

_LS_NEEDS_KEY = ("top_long_short_account_ratio", "top_long_short_position_ratio")


class BinanceDerivativeProvider(DerivativeProvider):
    name = SOURCE
    market = "futures"

    def __init__(
        self,
        *,
        api_key: str = "",
        timeout: float = 15.0,
        bucket: TokenBucket | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._bucket = bucket or derivatives_bucket()
        self._own_client = client is None
        self._client = client or httpx.AsyncClient(base_url=BASE_URL, timeout=timeout)

    def has_api_key(self) -> bool:
        return bool(self._api_key)

    def _headers(self, need_key: bool) -> dict[str, str]:
        if need_key and self._api_key:
            return {"X-MBX-APIKEY": self._api_key}
        return {}

    async def _get_json(
        self,
        path: str,
        params: dict[str, Any],
        *,
        weight: int,
        need_key: bool = False,
        label: str,
    ) -> Any:
        async def _do() -> Any:
            await self._bucket.acquire(weight=weight)
            try:
                resp = await self._client.get(path, params=params, headers=self._headers(need_key))
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise RetryableError(f"{label} 请求失败: {type(exc).__name__}") from exc
            if resp.status_code in (418, 429):
                raise RetryableError(f"{label} 限频 HTTP {resp.status_code}")
            if resp.status_code >= 500:
                raise RetryableError(f"{label} 服务端错误 HTTP {resp.status_code}")
            if resp.status_code != 200:
                raise DerivativeRequestError(f"{label} HTTP {resp.status_code}: {resp.text[:200]}")
            try:
                return resp.json()
            except ValueError as exc:
                raise DerivativeRequestError(f"{label} 响应非 JSON") from exc

        try:
            return await with_retry(_do, attempts=3, label=label)
        except RetryableError as exc:
            raise DerivativeRequestError(str(exc)) from exc

    async def fetch_open_interest(self, *, period: str, limit: int = 2) -> list[dict[str, Any]]:
        data = await self._get_json(
            "/futures/data/openInterestHist",
            {"symbol": SYMBOL, "period": period, "limit": max(1, min(int(limit), 500))},
            weight=1,
            label=f"OI({period})",
        )
        if not isinstance(data, list):
            raise DerivativeRequestError("OI 响应格式异常")
        out: list[dict[str, Any]] = []
        for row in data:
            try:
                out.append({
                    "ts": int(row["timestamp"]),
                    "value": float(row["sumOpenInterest"]),
                    "value_usd": float(row["sumOpenInterestValue"]),
                })
            except (KeyError, TypeError, ValueError) as exc:
                raise DerivativeRequestError(f"OI 字段解析失败: {exc}") from exc
        return out

    async def fetch_funding_rate(self) -> dict[str, Any]:
        data = await self._get_json(
            "/fapi/v1/premiumIndex",
            {"symbol": SYMBOL},
            weight=1,
            label="FundingRate",
        )
        if not isinstance(data, dict):
            raise DerivativeRequestError("Funding Rate 响应格式异常")
        try:
            return {
                "ts": int(data["nextFundingTime"]),
                "value": float(data["lastFundingRate"]),
                "next_funding_time": int(data["nextFundingTime"]),
                "mark_price": float(data.get("markPrice", 0.0) or 0.0),
                "index_price": float(data.get("indexPrice", 0.0) or 0.0),
                "quote_time": int(data.get("time", 0) or 0),
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise DerivativeRequestError(f"Funding Rate 字段解析失败: {exc}") from exc

    async def fetch_long_short_ratio(self, metric_type: str, *, period: str, limit: int = 2) -> list[dict[str, Any]]:
        path = _LS_ENDPOINTS.get(metric_type)
        if path is None:
            raise DerivativeRequestError(f"未知多空比类型 {metric_type!r}")
        need_key = metric_type in _LS_NEEDS_KEY
        if need_key and not self._api_key:
            raise DerivativeRequestError("缺少 BINANCE_API_KEY")
        data = await self._get_json(
            path,
            {"symbol": SYMBOL, "period": period, "limit": max(1, min(int(limit), 500))},
            weight=1,
            need_key=need_key,
            label=f"{metric_type}({period})",
        )
        if not isinstance(data, list):
            raise DerivativeRequestError(f"{metric_type} 响应格式异常")
        out: list[dict[str, Any]] = []
        for row in data:
            try:
                long_acc = float(row["longAccount"])
                short_acc = float(row["shortAccount"])
                out.append({
                    "ts": int(row["timestamp"]),
                    "value": float(row["longShortRatio"]),
                    "long_account": long_acc,
                    "short_account": short_acc,
                })
            except (KeyError, TypeError, ValueError) as exc:
                raise DerivativeRequestError(f"{metric_type} 字段解析失败: {exc}") from exc
        return out

    async def aclose(self) -> None:
        if self._own_client:
            await self._client.aclose()
