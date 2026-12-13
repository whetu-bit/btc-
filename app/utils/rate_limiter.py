"""轻量异步令牌桶：按接口 weight 预算做限频，预留安全余量。

Binance 现货与合约各有独立的 weight 预算（现货 6000/min，合约 2400/min）。
本实现只用 70% 额度，且请求串行，不做突发。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field


@dataclass
class TokenBucket:
    capacity: int
    refill_per_second: float
    _tokens: float = field(init=False)
    _last: float = field(init=False)
    _lock: asyncio.Lock = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._tokens = float(self.capacity)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(
                float(self.capacity), self._tokens + elapsed * self.refill_per_second
            )
            self._last = now

    async def acquire(self, weight: int = 1) -> None:
        """消费 weight 个令牌；不足则等待。weight 必须为正。"""
        if weight <= 0:
            return
        weight = min(weight, self.capacity)
        async with self._lock:
            while True:
                self._refill()
                if self._tokens >= weight:
                    self._tokens -= weight
                    return
                need = weight - self._tokens
                await asyncio.sleep(need / self.refill_per_second)

    @property
    def tokens(self) -> float:
        self._refill()
        return self._tokens


def spot_bucket() -> TokenBucket:
    # 6000/min -> 100/s；用 70% 余量 -> 70/s，桶 600
    return TokenBucket(capacity=600, refill_per_second=70.0)


def futures_bucket() -> TokenBucket:
    # 2400/min -> 40/s；用 70% 余量 -> 28/s，桶 240
    return TokenBucket(capacity=240, refill_per_second=28.0)