"""统一重试：仅对可重试错误做指数退避，绝不无限重试。"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class RetryableError(RuntimeError):
    """标记为可重试的临时错误（网络抖动、429/5xx）。"""


async def with_retry(
    fn: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    label: str = "request",
) -> T:
    """执行 fn，可重试错误按 1s、2s、4s… 退避，最多 attempts 次。

    非 RetryableError 直接抛出，不做重试。
    """
    if attempts < 1:
        raise ValueError("attempts 必须 >= 1")
    last_exc: BaseException | None = None
    for i in range(1, attempts + 1):
        try:
            return await fn()
        except RetryableError as exc:
            last_exc = exc
            if i >= attempts:
                break
            delay = min(max_delay, base_delay * (2 ** (i - 1)))
            logger.warning("%s 第 %d 次失败（%s），%.1fs 后重试", label, i, exc, delay)
            await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc