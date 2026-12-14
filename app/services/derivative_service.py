"""衍生品采集服务（Phase 2A）。

职责：OI / Funding Rate / 三种多空比的周期采集、去重落库、状态维护。
设计约束：
- 与 K 线采集完全独立：任一衍生品接口失败不影响 MarketService。
- 区分「请求失败(request_error)」与「周期无数据(empty_cycle)」，不混为 missing。
- 缺 BINANCE_API_KEY 时仅 top_* 两个指标标 no_api_key，其余照常。
- 本地 TokenBucket 只做进程内节流，不等同 Binance IP 级限频保护。
- API Key 只在内存，不写日志/数据库。
- last_success_at 保留历史成功时间；no_api_key / request_error 状态下不可用它判断
  当前数据新鲜度，是否可用只看 status_kind 与 missing。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Iterable

from app.dao.derivative_dao import DerivativeDao
from app.dao.db import Database
from app.models.entities import (
    DERIV_NEEDS_API_KEY,
    DERIV_RATIO_SCOPE,
    DERIV_STATUS_EMPTY_CYCLE,
    DERIV_STATUS_NO_API_KEY,
    DERIV_STATUS_OK,
    DERIV_STATUS_REQUEST_ERROR,
    SYMBOL,
    DerivativeSnapshot,
    DerivativeStatus,
)
from app.providers.market.derivatives import (
    BinanceDerivativeProvider,
    DerivativeProvider,
    DerivativeRequestError,
)

logger = logging.getLogger(__name__)

MARKET = "futures"

STATS_METRICS = (
    "open_interest",
    "global_long_short_account_ratio",
    "top_long_short_account_ratio",
    "top_long_short_position_ratio",
)

ALL_METRICS = STATS_METRICS + ("funding_rate",)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DerivativeService:
    def __init__(
        self,
        database: Database,
        *,
        provider: DerivativeProvider | None = None,
        api_key: str = "",
        poll_stats_sec: int = 300,
        poll_funding_sec: int = 60,
        period: str = "5m",
    ) -> None:
        self._db = database
        self.dao = DerivativeDao(database)
        self._provider = provider or BinanceDerivativeProvider(api_key=api_key)
        self._api_key_present = self._provider.has_api_key()
        self._poll_stats_sec = max(30, int(poll_stats_sec))
        self._poll_funding_sec = max(15, int(poll_funding_sec))
        self._period = period or "5m"
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._last_funding: dict[str, Any] = {}
        self._started = False

    # --------------------------------------------------------- lifecycle

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop.clear()
        self._tasks.append(asyncio.create_task(self._stats_loop(), name="deriv-stats"))
        self._tasks.append(asyncio.create_task(self._funding_loop(), name="deriv-funding"))
        logger.info(
            "DerivativeService 启动：stats=%ss funding=%ss period=%s api_key=%s",
            self._poll_stats_sec, self._poll_funding_sec, self._period,
            "present" if self._api_key_present else "absent",
        )

    async def stop(self) -> None:
        if not self._started:
            return
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
        try:
            await self._provider.aclose()
        except Exception:
            pass
        self._started = False
        logger.info("DerivativeService 已停止")

    # ------------------------------------------------------------- loops

    async def _stats_loop(self) -> None:
        # 启动先立刻跑一轮，避免等一个周期
        while not self._stop.is_set():
            try:
                await self._poll_stats_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning("衍生品统计轮询异常: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_stats_sec)
                return
            except asyncio.TimeoutError:
                continue

    async def _funding_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._poll_funding_once()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Funding Rate 轮询异常: %s", exc)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_funding_sec)
                return
            except asyncio.TimeoutError:
                continue

    # ------------------------------------------------------------- polls

    async def _poll_stats_once(self) -> None:
        await self._poll_oi()
        for metric in (
            "global_long_short_account_ratio",
            "top_long_short_account_ratio",
            "top_long_short_position_ratio",
        ):
            await self._poll_long_short(metric)

    async def _poll_oi(self) -> None:
        metric = "open_interest"
        try:
            rows = await self._provider.fetch_open_interest(period=self._period, limit=2)
        except DerivativeRequestError as exc:
            self._mark_error(metric, str(exc))
            return
        if not rows:
            self._mark_empty(metric)
            return
        snaps = [
            DerivativeSnapshot(
                metric_type=metric,
                market=MARKET,
                symbol=SYMBOL,
                ts=int(r["ts"]),
                value=float(r["value"]),
                extra={"value_usd": float(r["value_usd"])},
                source=self._provider.name,
            )
            for r in rows
        ]
        self._persist_snapshots(metric, snaps)

    async def _poll_long_short(self, metric: str) -> None:
        if metric in DERIV_NEEDS_API_KEY and not self._api_key_present:
            self._mark_no_key(metric)
            return
        try:
            rows = await self._provider.fetch_long_short_ratio(
                metric, period=self._period, limit=2
            )
        except DerivativeRequestError as exc:
            self._mark_error(metric, str(exc))
            return
        if not rows:
            self._mark_empty(metric)
            return
        snaps = [
            DerivativeSnapshot(
                metric_type=metric,
                market=MARKET,
                symbol=SYMBOL,
                ts=int(r["ts"]),
                value=float(r["value"]),
                extra={
                    "long_account": float(r["long_account"]),
                    "short_account": float(r["short_account"]),
                    "ratio_scope": DERIV_RATIO_SCOPE.get(metric, "account"),
                },
                source=self._provider.name,
            )
            for r in rows
        ]
        self._persist_snapshots(metric, snaps)

    async def _poll_funding_once(self) -> None:
        metric = "funding_rate"
        try:
            data = await self._provider.fetch_funding_rate()
        except DerivativeRequestError as exc:
            self._mark_error(metric, str(exc))
            return
        if not data:
            self._mark_empty(metric)
            return
        ts = int(data["ts"])
        value = float(data["value"])
        prev = self._last_funding
        unchanged = (
            prev.get("ts") == ts
            and prev.get("value") == value
            and prev.get("next_funding_time") == data.get("next_funding_time")
        )
        self._last_funding = dict(data)
        if unchanged:
            self._mark_ok(metric, wrote=False)
            return
        snap = DerivativeSnapshot(
            metric_type=metric,
            market=MARKET,
            symbol=SYMBOL,
            ts=ts,
            value=value,
            extra={
                "next_funding_time": int(data.get("next_funding_time", ts)),
                "mark_price": float(data.get("mark_price", 0.0)),
                "index_price": float(data.get("index_price", 0.0)),
                "quote_time": int(data.get("quote_time", 0)),
            },
            source=self._provider.name,
        )
        self._persist_snapshots(metric, [snap])

    # ------------------------------------------------------------ status

    def _persist_snapshots(self, metric: str, snaps: Iterable[DerivativeSnapshot]) -> None:
        try:
            n = self.dao.upsert_many(snaps)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s] 落库失败: %s", metric, exc)
            self._mark_error(metric, f"db: {exc}")
            return
        self._mark_ok(metric, wrote=n > 0)

    def _mark_ok(self, metric: str, *, wrote: bool) -> None:
        self._upsert_status(DerivativeStatus(
            metric_type=metric,
            market=MARKET,
            status_kind=DERIV_STATUS_OK,
            connected=True,
            last_success_at=_now_iso(),
            last_error=None,
            missing=False,
            source=self._provider.name,
        ))
        if wrote:
            logger.debug("[%s] 已写入新快照", metric)

    def _mark_empty(self, metric: str) -> None:
        self._upsert_status(DerivativeStatus(
            metric_type=metric,
            market=MARKET,
            status_kind=DERIV_STATUS_EMPTY_CYCLE,
            connected=True,
            last_success_at=_now_iso(),
            last_error=None,
            missing=False,
            source=self._provider.name,
        ))
        logger.info("[%s] 本周期无数据（非错误），保留上一有效快照", metric)

    def _mark_error(self, metric: str, error: str) -> None:
        self._upsert_status(DerivativeStatus(
            metric_type=metric,
            market=MARKET,
            status_kind=DERIV_STATUS_REQUEST_ERROR,
            connected=False,
            last_success_at=None,
            last_error=error[:300],
            missing=True,
            source=self._provider.name,
        ))
        logger.warning("[%s] 采集失败：%s", metric, error[:200])

    def _mark_no_key(self, metric: str) -> None:
        self._upsert_status(DerivativeStatus(
            metric_type=metric,
            market=MARKET,
            status_kind=DERIV_STATUS_NO_API_KEY,
            connected=False,
            last_success_at=None,
            last_error="缺少 BINANCE_API_KEY",
            missing=True,
            source=self._provider.name,
        ))

    def _upsert_status(self, status: DerivativeStatus) -> None:
        try:
            self.dao.upsert_status(status)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[%s] 状态落库失败: %s", status.metric_type, exc)

    # ---------------------------------------------------------- queries

    def snapshot(self) -> dict[str, Any]:
        """供 API 使用：每个 metric 的最新快照 + 状态合并。"""
        latest = self.dao.latest_all(market=MARKET, symbol=SYMBOL)
        statuses = {s.metric_type: s for s in self.dao.status_all(market=MARKET)}
        out: dict[str, Any] = {}
        missing_any = False
        for metric in ALL_METRICS:
            snap = latest.get(metric)
            status = statuses.get(metric)
            entry: dict[str, Any] = {
                "metric_type": metric,
                "source": (status.source if status else ""),
                "status_kind": (status.status_kind if status else "unknown"),
                "missing": bool(status.missing) if status else True,
                "last_success_at": status.last_success_at if status else None,
                "last_error": status.last_error if status else None,
            }
            scope = DERIV_RATIO_SCOPE.get(metric)
            if scope:
                entry["ratio_scope"] = scope
            if snap is not None:
                entry["ts"] = snap.ts
                entry["value"] = snap.value
                extra = dict(snap.extra or {})
                if metric == "open_interest":
                    entry["value_usd"] = extra.get("value_usd")
                elif metric == "funding_rate":
                    entry["next_funding_time"] = extra.get("next_funding_time")
                    entry["mark_price"] = extra.get("mark_price")
                    entry["index_price"] = extra.get("index_price")
                else:
                    entry["long_account"] = extra.get("long_account")
                    entry["short_account"] = extra.get("short_account")
            if entry["missing"]:
                missing_any = True
            out[metric] = entry
        return {"market": MARKET, "symbol": SYMBOL, "missing_any": missing_any, "metrics": out}
