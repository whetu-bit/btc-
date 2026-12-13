"""行情 Provider 接口：现货与合约同接口，可互换/可降级。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.models.entities import Kline


class MarketProviderError(RuntimeError):
    """数据源不可用。调用方必须据此标记缺失，禁止伪造数据。"""


class MarketProvider(ABC):
    """所有行情数据源实现同一接口。"""

    name: str = "base"
    market: str = ""

    @abstractmethod
    async def fetch_klines(
        self,
        interval: str,
        *,
        limit: int = 300,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[Kline]:
        """拉取历史 K 线，按 open_time 升序返回。失败抛 MarketProviderError。"""

    @abstractmethod
    async def aclose(self) -> None:
        """释放连接资源。"""

    @property
    def ws_url(self) -> str:
        raise NotImplementedError